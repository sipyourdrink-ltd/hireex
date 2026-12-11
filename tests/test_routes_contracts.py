"""Offline regression contracts for authentication, redirects, and route logging."""

from __future__ import annotations

import logging
import secrets
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import httpx
import jwt
import pytest
from api.deps.auth import get_current_user
from api.middleware import rate_limiter
from api.routes import auth, onboarding, settings, triage, unsubscribe, webhooks_resend
from api.routes.admin import maintenance
from core.config import Settings
from core.llm.safe_log import hash_email
from fastapi import HTTPException, Request


def _messages(caplog: pytest.LogCaptureFixture, name: str) -> list[str]:
    records = [record for record in caplog.records if record.name == name]
    assert records
    assert all(record.exc_info is None for record in records)
    return [record.getMessage() for record in records]


def _request() -> Request:
    return Request(
        {
            "type": "http",
            "scheme": "http",
            "path": "/auth/callback",
            "headers": [],
            "server": ("test", 80),
        }
    )


async def _assert_invalid_session(
    config: Settings, sample: str, cause: type[jwt.PyJWTError]
) -> None:
    session = AsyncMock()
    with pytest.raises(HTTPException) as caught:
        await get_current_user(
            request=_request(),
            session=session,
            settings=config,
            authorization=f"Bearer {sample}",
        )

    error = caught.value
    assert error.status_code == 401
    assert error.detail == "Invalid session."
    assert error.headers and error.headers.get("x-auth-result") == "invalid"
    # A later rejection for missing identity would give a misleading 401.
    assert isinstance(error.__cause__, cause)
    session.execute.assert_not_awaited()


@pytest.mark.asyncio
async def test_expired_token_returns_401_before_user_lookup() -> None:
    config = Settings()
    config.auth.jwt_secret = secrets.token_hex(32)
    # A fixed date in the past keeps the test well outside the clock-skew allowance.
    sample = jwt.encode({"exp": 1}, config.auth.jwt_secret, algorithm="HS256")
    await _assert_invalid_session(config, sample, jwt.ExpiredSignatureError)


@pytest.mark.asyncio
async def test_unsigned_token_returns_401_before_user_lookup() -> None:
    config = Settings()
    config.auth.jwt_secret = secrets.token_hex(32)
    sample = jwt.encode({}, key=None, algorithm="none")
    await _assert_invalid_session(config, sample, jwt.InvalidAlgorithmError)


@pytest.mark.parametrize(
    "path",
    ["/onboarding", "/jobs/42?tab=details#summary", "/settings?q=hello%20world"],
)
def test_safe_next_preserves_local_deep_links(path: str) -> None:
    assert auth._safe_next(path) == path


@pytest.mark.parametrize("character", ["\t", "\n", "\r", "\\", "\x7f"])
def test_safe_next_rejects_non_uri_path_characters(character: str) -> None:
    assert auth._safe_next(f"/settings/{character}profile") is None


@pytest.mark.parametrize("path", [None, "", "/", "jobs/42", "https://example.invalid"])
def test_safe_next_keeps_existing_fallbacks(path: str | None) -> None:
    assert auth._safe_next(path) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("state", "intk", "vja", "layer", "reason"),
    [
        (None, None, None, "L1", "fragment_missing_ua_match"),
        ("state-marker", None, "1", "L2", "no_pointer"),
        ("state-marker", "state-marker", "1", "L3", "timing"),
        ("state-marker", None, None, "L5", "timing"),
    ],
)
async def test_callback_gate_logs_keep_diagnostics_without_headers(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    state: str | None,
    intk: str | None,
    vja: str | None,
    layer: str,
    reason: str,
) -> None:
    user_agent = "proofpoint route-contract-private-header"
    monkeypatch.setattr(auth, "_split_state_cookie", lambda _: ("state-marker", 1000000))
    monkeypatch.setattr(auth.time, "time", lambda: 1000.0)
    with (
        caplog.at_level(logging.INFO, logger=auth.logger.name),
        pytest.raises(HTTPException) as raised,
    ):
        await auth.callback_post(
            request=_request(),
            settings=SimpleNamespace(),
            token="unit-test-token",
            type="magiclink",
            redirect_to=None,
            state=state,
            intk=intk,
            vja=vja,
            state_cookie="unit-test-state-cookie",
            user_agent=user_agent,
        )
    assert raised.value.status_code == 403
    assert "Max-Age=0" in raised.value.headers["set-cookie"]
    messages = _messages(caplog, auth.logger.name)
    assert any(f"layer_failed name={layer}" in message for message in messages)
    assert any(f"reason={reason}" in message for message in messages)
    assert all(user_agent not in message for message in messages)
    assert any("ua_match=True" in message for message in messages)
    if reason == "timing":
        assert any("dwell_ms=0 threshold_ms=" in message for message in messages)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("destination", "expected"),
    [
        ("/jobs/42?tab=details#summary", "/jobs/42?tab=details#summary"),
        ("https://example.invalid", "/onboarding"),
        ("/settings?q=hello%20world#profile", "/settings?q=hello%20world#profile"),
        ("/ru/jobs/42?tab=team&lang=ru", "/ru/jobs/42?tab=team&lang=ru"),
        ("/jobs/שפה", "/jobs/%D7%A9%D7%A4%D7%94"),
        ("/", "/onboarding"),
    ],
)
async def test_callback_redirect_and_session_cookie_contract(
    monkeypatch: pytest.MonkeyPatch,
    destination: str,
    expected: str,
) -> None:
    cfg = Settings(
        _env_file=None,
        auth={
            "jwt_secret": "route-test-signing-secret-not-for-production",
            "gotrue_url": "http://gotrue.test",
            "gotrue_anon_key": "",
            "cookie_secure": False,
            "cookie_domain": None,
            "cookie_name": "hireex-session",
        },
    )
    client = AsyncMock()
    client.__aenter__.return_value = client
    client.post.return_value = httpx.Response(200, json={"access_token": "unit-test-access-token"})
    monkeypatch.setattr(auth.httpx, "AsyncClient", Mock(return_value=client))
    monkeypatch.setattr(auth, "_split_state_cookie", lambda _: ("state-marker", 1000000))
    monkeypatch.setattr(auth.jwt, "decode", lambda *_a, **_kw: {})
    response = await auth.callback_post(
        request=_request(),
        settings=cfg,
        token="unit-test-token",
        type="magiclink",
        redirect_to=destination,
        state="state-marker",
        intk=None,
        vja=None,
        state_cookie="unit-test-state-cookie",
        user_agent="route-test-browser",
    )
    assert response.status_code == 303
    assert response.headers["location"] == expected
    cookies = response.headers.getlist("set-cookie")
    assert any("__hx_state=" in cookie and "Max-Age=0" in cookie for cookie in cookies)
    assert any("hireex-session=unit-test-access-token" in cookie for cookie in cookies)
    client.post.assert_awaited_once()


def test_invalid_proxy_config_is_omitted_from_warning(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    import core.config

    private_value = "route-contract-private-config"
    monkeypatch.setattr(
        core.config,
        "AuthSettings",
        lambda: SimpleNamespace(trusted_proxy_cidrs=["192.0.2.0/24", private_value]),
    )
    with caplog.at_level(logging.WARNING, logger=rate_limiter.logger.name):
        networks = rate_limiter._trusted_proxy_cidrs()
    assert [str(network) for network in networks] == ["192.0.2.0/24"]
    messages = _messages(caplog, rate_limiter.logger.name)
    assert any("auth.trust.bad_cidr" in message for message in messages)
    assert all(private_value not in message for message in messages)


def test_unknown_timezone_keeps_utc_fallback_without_input_logging(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING, logger=triage.logger.name):
        zone = triage._resolve_tz("RouteContract/UnknownZone")
    assert zone.key == "UTC"
    messages = _messages(caplog, triage.logger.name)
    assert any("triage.unknown_tz" in message for message in messages)
    assert all("RouteContract/UnknownZone" not in message for message in messages)


@pytest.mark.asyncio
async def test_unsubscribe_failure_logs_keep_hash_without_exception_details(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    address = "route-contract-recipient@example.com"
    private_error = "route-contract-private-db-detail"
    monkeypatch.setattr(unsubscribe, "_verify_or_400", lambda *_: address)
    store = AsyncMock(side_effect=RuntimeError(private_error))
    monkeypatch.setattr(unsubscribe, "_store_suppression", store)
    session = object()
    with caplog.at_level(logging.INFO, logger=unsubscribe.logger.name):
        returned = await unsubscribe._do_unsubscribe(
            token="unit-test-token", session=session, settings=SimpleNamespace()
        )
    assert returned == address
    store.assert_awaited_once_with(session, email=address, token="unit-test-token")
    messages = _messages(caplog, unsubscribe.logger.name)
    assert any("unsubscribe.store_failed" in message for message in messages)
    assert any(f"email_h={hash_email(address)}" in message for message in messages)
    assert all(address not in message and private_error not in message for message in messages)


@pytest.mark.asyncio
@pytest.mark.parametrize("has_email", [False, True])
async def test_webhook_unknown_events_do_not_log_event_payload_fields(
    caplog: pytest.LogCaptureFixture, has_email: bool
) -> None:
    data = {"to": "route-contract-recipient@example.com"} if has_email else {}
    session = SimpleNamespace(execute=AsyncMock())
    with caplog.at_level(logging.INFO, logger=webhooks_resend.logger.name):
        await webhooks_resend._handle_event(
            session,
            event_type="route-contract-unknown-event",
            data=data,
            event_id="route-contract-private-event-id",
        )
    session.execute.assert_not_awaited()
    messages = _messages(caplog, webhooks_resend.logger.name)
    event = "ignored" if has_email else "no_email"
    assert any(f"resend.webhook.{event}" in message for message in messages)
    assert all("route-contract" not in message for message in messages)


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["success", "exhausted", "guard"])
async def test_settings_generation_logs_keep_outcomes_without_model_content(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    tmp_path: Path,
    outcome: str,
) -> None:
    template = tmp_path / "generator.md"
    template.write_text("<profile_toml>", encoding="utf-8")
    private_model = "route-contract-private-model"
    private_draft = "route-contract-private-draft"
    backend = SimpleNamespace(
        complete_text_chain=AsyncMock(return_value=(private_draft, private_model, 17)),
        aclose=AsyncMock(),
    )
    monkeypatch.setattr(settings, "get_settings_for_user", lambda _: object())
    monkeypatch.setattr(settings, "OpenRouterBackend", lambda *_a, **_kw: backend)
    if outcome == "exhausted":
        backend.complete_text_chain.side_effect = settings.AllTiersExhausted([])
    if outcome == "guard":
        monkeypatch.setattr(
            settings, "assert_no_instruction_echo", Mock(side_effect=ValueError("guard"))
        )
    with caplog.at_level(logging.INFO, logger=settings.log.name):
        if outcome == "success":
            response = await settings._llm_generate(
                "search_queries", "profile-data", template, uuid4(), "unit@example.invalid"
            )
            assert response.draft_content == private_draft
            assert response.model_used == private_model
            assert response.tokens_spent == 17
        else:
            with pytest.raises(HTTPException) as raised:
                await settings._llm_generate(
                    "search_queries", "profile-data", template, uuid4(), "unit@example.invalid"
                )
            assert raised.value.status_code == (502 if outcome == "exhausted" else 422)
    backend.aclose.assert_awaited_once()
    messages = _messages(caplog, settings.log.name)
    expected = {
        "success": "settings_generate_llm_ok",
        "exhausted": "settings_generate_tiers_exhausted",
        "guard": "settings_generate.injection_echo",
    }[outcome]
    assert any(expected in message for message in messages)
    assert all(
        private_model not in message and private_draft not in message and "key=" not in message
        for message in messages
    )


@pytest.mark.asyncio
async def test_test_send_preserves_delivery_and_audit_but_hashes_log_recipient(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    address = "route-contract-recipient@example.com"
    actor = SimpleNamespace(id=uuid4(), email="actor@example.invalid")
    delivery = AsyncMock(return_value=SimpleNamespace(ok=True, status_code=202, error=None))
    audit = AsyncMock()
    monkeypatch.setattr(maintenance, "post_resend", delivery)
    monkeypatch.setattr(maintenance, "write_audit", audit)
    monkeypatch.setattr(maintenance, "_TEST_SEND_LAST_TS", {})
    session = SimpleNamespace(commit=AsyncMock())
    with caplog.at_level(logging.INFO, logger=maintenance.logger.name):
        response = await maintenance.test_send(
            maintenance._TestSendIn(to=address),
            session=session,
            settings=SimpleNamespace(resend=SimpleNamespace(api_key="unit-test-key")),
            actor=actor,
        )
    assert response == {"ok": True, "status_code": 202, "error": None}
    assert delivery.await_args.kwargs["to"] == address
    assert audit.await_args.kwargs["target"] == address
    assert str(actor.id) in maintenance._TEST_SEND_LAST_TS
    session.commit.assert_awaited_once()
    messages = _messages(caplog, maintenance.logger.name)
    assert any(f"to_h={hash_email(address)}" in message for message in messages)
    assert any("status=202 ok=True" in message for message in messages)
    assert all(address not in message for message in messages)


@pytest.mark.asyncio
async def test_finalize_preserves_settings_without_logging_profile_metadata(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    tmp_path: Path,
) -> None:
    body = SimpleNamespace(
        profile=object(),
        location_scope="country",
        location_targets=["US"],
        work_mode="remote",
        _validate_targets=Mock(),
    )
    user = SimpleNamespace(id=uuid4())
    request = SimpleNamespace(
        cookies={}, app=SimpleNamespace(state=SimpleNamespace(bg_tasks=set()))
    )
    monkeypatch.setattr(onboarding, "locale_from_request", lambda *_: "en")
    monkeypatch.setattr(onboarding, "i18n_t", lambda *_: "route-contract-private-subject")
    monkeypatch.setattr(onboarding, "_commit_profile_to_disk", Mock(return_value=0))
    monkeypatch.setattr(onboarding, "user_files_root", lambda *_: tmp_path)
    monkeypatch.setattr(onboarding, "load_user_settings", lambda *_: {})
    saved = Mock()
    monkeypatch.setattr(onboarding, "save_user_settings", saved)
    monkeypatch.setattr(settings, "_PERSONALIZATION_CACHE", SimpleNamespace(delete=Mock()))

    def create_task(coroutine: object, **_kwargs: object) -> Mock:
        coroutine.close()
        return Mock()

    monkeypatch.setattr(onboarding.asyncio, "create_task", create_task)
    with caplog.at_level(logging.INFO, logger=onboarding.log.name):
        response = await onboarding.finalize(
            body, current_user=user, session=object(), request=request
        )
    stored = saved.call_args.args[1]
    assert stored["onboarding_location_scope"] == "country"
    assert stored["onboarding_work_mode"] == "remote"
    assert stored["onboarding_locale"] == "en"
    assert stored["onboarding_first_run_id"] == response.first_run_id
    messages = _messages(caplog, onboarding.log.name)
    assert any(f"first_run_id={response.first_run_id}" in message for message in messages)
    assert all(
        "scope=" not in message
        and "mode=" not in message
        and "locale=" not in message
        and "route-contract-private-subject" not in message
        for message in messages
    )
