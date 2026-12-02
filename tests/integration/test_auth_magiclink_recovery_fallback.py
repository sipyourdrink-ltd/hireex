"""MT-700 — ``callback_post`` falls back to ``recovery`` token-type.

Background (commit 4fd457a):
    GoTrue v2.188 stores magic-link tokens for EXISTING users as
    ``recovery_token`` in ``auth.one_time_tokens`` (not
    ``magiclink_token``). Our ``/verify`` call sent
    ``type=magiclink``; GoTrue's lookup is type-keyed and returned
    403 ``otp_expired`` ("One-time token not found").

    User-visible symptom: tap Continue → land on
    ``/login?next=/onboarding`` (the 303 went out, but the session
    cookie was never set because verify failed silently behind the
    friendly copy).

    Fix: when the email-link type is ``magiclink``, try
    ``type=magiclink`` first, fall through to ``type=recovery`` on
    the not-found shape. Exactly one matches.

This test exercises the fallback against a stub GoTrue (``respx``):

* primary 403 ``otp_expired`` → fallback succeeds → 303 + session
  cookie set;
* primary 404 + body ``"not found"`` → fallback succeeds — same shape;
* primary 4xx with a non-fallback-eligible body (e.g. 401 ``invalid
  signature``) is terminal — no second call;
* primary 200 → no fallback call (single round-trip).

Mirrors the fixture pattern from ``test_auth_routes.py`` so the
existing per-email rate-limiter setup keeps the tests independent.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx
import pytest
import respx

from api.dependencies import get_db
from api.main import _register_auth_error_handlers
from api.middleware.rate_limiter import _reset_email_limiter
from api.routes.auth import router as auth_router
from core.config import Settings, get_settings


# ---------------------------------------------------------------------- #
# Fixture plumbing — copy of the test_auth_routes setup.                 #
# ---------------------------------------------------------------------- #
class _LiveModeSession:
    """Stub session — mode='live' so login goes straight to GoTrue."""

    async def execute(self, stmt: Any, *_a: Any, **_kw: Any) -> Any:
        sql = str(stmt)

        class _R:
            def __init__(self, v: Any = None) -> None:
                self._v = v

            def scalar_one_or_none(self) -> Any:
                return self._v

        if "FROM app_settings" in sql:
            return _R('"live"')
        if "FROM approved_invitations" in sql:
            return _R(None)
        return _R(None)

    async def commit(self) -> None:
        pass

    async def close(self) -> None:
        pass


@pytest.fixture
def app() -> FastAPI:
    """Mount the auth router + error-handler bag on a clean FastAPI."""
    test_app = FastAPI()
    _register_auth_error_handlers(test_app)
    test_app.include_router(auth_router)

    def _settings_override() -> Settings:
        s = Settings()
        s.auth.gotrue_url = "http://gotrue.test"
        s.auth.gotrue_anon_key = "anon-test-key"
        s.auth.cookie_secure = False
        s.auth.cookie_domain = None
        s.auth.cookie_name = "hireex-session"
        s.web.public_origin = "https://app.example.com"
        s.admin.mode = "live"
        return s

    async def _db_override() -> AsyncIterator[_LiveModeSession]:
        yield _LiveModeSession()

    test_app.dependency_overrides[get_settings] = _settings_override
    test_app.dependency_overrides[get_db] = _db_override
    return test_app


@pytest.fixture(autouse=True)
def _reset_limiter() -> Iterator[None]:
    """Drop the limiter state so neighbouring tests don't bleed quota."""
    _reset_email_limiter()
    yield
    _reset_email_limiter()


def _state_pair(client: TestClient, params: dict[str, str]) -> tuple[str, str]:
    """Round-trip the GET so the POST has a valid (cookie, form) pair.

    Mirrors the helper in ``test_auth_routes.py``. The state cookie is
    packed as ``"<state>.<issued_ms>"``; the cookie's pre-dot half
    must equal the form's ``state`` field for the MT-66 double-submit
    check.
    """
    import re as _re

    get_resp = client.get("/auth/callback", params=params)
    assert get_resp.status_code == 200, get_resp.text
    cookie = client.cookies.get("__hx_state") or ""
    assert cookie, "GET must set __hx_state cookie"
    match = _re.search(r'name="state" value="([^"]+)"', get_resp.text)
    assert match is not None, "GET must embed hidden state form field"
    form_value = match.group(1)
    return cookie, form_value


# ---------------------------------------------------------------------- #
# Tests.                                                                 #
# ---------------------------------------------------------------------- #
def test_callback_falls_back_to_recovery_on_otp_expired(
    app: FastAPI,
) -> None:
    """Primary ``magiclink`` 403 → fallback to ``recovery`` succeeds.

    This is the EXACT shape the prod fix (commit 4fd457a) repairs:
    GoTrue v2.188 stores magic-link tokens for EXISTING users under
    ``recovery_token``, so the magiclink-typed verify always 403s on
    a returning visitor.
    """
    call_log: list[dict[str, Any]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        import json

        body = json.loads(request.content.decode())
        call_log.append(body)
        if body["type"] == "magiclink":
            return httpx.Response(
                403,
                text='{"error":"otp_expired","msg":"Token has expired or is invalid"}',
            )
        # Fallback path: ``recovery`` succeeds.
        assert body["type"] == "recovery"
        return httpx.Response(
            200,
            json={"access_token": "the.jwt.token", "expires_in": 3600},
        )

    with respx.mock(assert_all_called=True) as mock:
        mock.post("http://gotrue.test/verify").mock(side_effect=_handler)
        with TestClient(app) as client:
            params = {"token": "magic-token-x", "type": "magiclink"}
            _, form_state = _state_pair(client, params)
            r = client.post(
                "/auth/callback",
                params=params,
                data={"state": form_state},
                follow_redirects=False,
            )

    assert r.status_code == 303, r.text
    assert r.headers["location"] == "/onboarding"
    set_cookie = r.headers.get("set-cookie", "")
    assert "hireex-session=the.jwt.token" in set_cookie, set_cookie
    # Both calls fired in order — primary, then fallback.
    assert [c["type"] for c in call_log] == ["magiclink", "recovery"]
    # Both calls used the same token_hash — we can't change identity
    # mid-flight.
    assert call_log[0]["token_hash"] == "magic-token-x"
    assert call_log[1]["token_hash"] == "magic-token-x"


def test_callback_falls_back_on_404_not_found_body(
    app: FastAPI,
) -> None:
    """The fallback also engages on ``404 'not found'`` bodies.

    GoTrue's "token doesn't exist for this type" response varies between
    v2.151 (403 ``otp_expired``) and v2.188 (404 ``not found`` on some
    paths); the fix must cover both shapes.
    """
    call_log: list[dict[str, Any]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        import json

        body = json.loads(request.content.decode())
        call_log.append(body)
        if body["type"] == "magiclink":
            return httpx.Response(
                404,
                text='{"error":"not_found","msg":"One-time token not found"}',
            )
        return httpx.Response(
            200,
            json={"access_token": "fallback.jwt", "expires_in": 3600},
        )

    with respx.mock(assert_all_called=True) as mock:
        mock.post("http://gotrue.test/verify").mock(side_effect=_handler)
        with TestClient(app) as client:
            params = {"token": "tok-404", "type": "magiclink"}
            _, form_state = _state_pair(client, params)
            r = client.post(
                "/auth/callback",
                params=params,
                data={"state": form_state},
                follow_redirects=False,
            )

    assert r.status_code == 303
    assert "hireex-session=fallback.jwt" in r.headers.get("set-cookie", "")
    assert [c["type"] for c in call_log] == ["magiclink", "recovery"]


def test_callback_does_not_fallback_on_terminal_4xx(
    app: FastAPI,
) -> None:
    """Non-fallback-eligible 4xx is terminal — no second GoTrue call.

    A 401 with an ``invalid signature`` body is a real "the token is
    bad" failure, not a "GoTrue stored it under a different type"
    miss. We must NOT spend a second round-trip on it.
    """
    call_log: list[dict[str, Any]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        import json

        body = json.loads(request.content.decode())
        call_log.append(body)
        return httpx.Response(
            401,
            text='{"error":"invalid_token","msg":"signature mismatch"}',
        )

    with respx.mock() as mock:
        mock.post("http://gotrue.test/verify").mock(side_effect=_handler)
        with TestClient(app) as client:
            params = {"token": "tok-bad-sig", "type": "magiclink"}
            _, form_state = _state_pair(client, params)
            r = client.post(
                "/auth/callback",
                params=params,
                data={"state": form_state},
                follow_redirects=False,
            )

    assert r.status_code == 401, r.text
    # Single call only — terminal 401, no fallback.
    assert [c["type"] for c in call_log] == ["magiclink"]


def test_callback_no_fallback_when_primary_succeeds(
    app: FastAPI,
) -> None:
    """Happy-path primary success → no fallback, single round-trip."""
    call_log: list[dict[str, Any]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        import json

        body = json.loads(request.content.decode())
        call_log.append(body)
        return httpx.Response(
            200,
            json={"access_token": "primary.jwt", "expires_in": 3600},
        )

    with respx.mock(assert_all_called=True) as mock:
        mock.post("http://gotrue.test/verify").mock(side_effect=_handler)
        with TestClient(app) as client:
            params = {"token": "tok-fresh", "type": "magiclink"}
            _, form_state = _state_pair(client, params)
            r = client.post(
                "/auth/callback",
                params=params,
                data={"state": form_state},
                follow_redirects=False,
            )

    assert r.status_code == 303
    assert "hireex-session=primary.jwt" in r.headers.get("set-cookie", "")
    # Exactly one call — no extra fallback round-trip.
    assert call_log == [{"type": "magiclink", "token_hash": "tok-fresh"}]


def test_callback_signup_falls_back_to_magiclink(
    app: FastAPI,
) -> None:
    """``type=signup`` → fallback to ``magiclink`` (the symmetric path).

    Pre-fix the resolver only had a one-way arrow. Commit 4fd457a
    documents both directions: a fresh-signup token might land under
    ``magiclink_token`` if the user was created in a side flow,
    so the signup → magiclink fallback covers the inverse.
    """
    call_log: list[dict[str, Any]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        import json

        body = json.loads(request.content.decode())
        call_log.append(body)
        if body["type"] == "signup":
            return httpx.Response(
                403,
                text='{"error":"otp_expired","msg":"Token not found for type signup"}',
            )
        assert body["type"] == "magiclink"
        return httpx.Response(
            200,
            json={"access_token": "alt.jwt", "expires_in": 3600},
        )

    with respx.mock(assert_all_called=True) as mock:
        mock.post("http://gotrue.test/verify").mock(side_effect=_handler)
        with TestClient(app) as client:
            params = {"token": "signup-tok", "type": "signup"}
            _, form_state = _state_pair(client, params)
            r = client.post(
                "/auth/callback",
                params=params,
                data={"state": form_state},
                follow_redirects=False,
            )

    assert r.status_code == 303
    assert "hireex-session=alt.jwt" in r.headers.get("set-cookie", "")
    assert [c["type"] for c in call_log] == ["signup", "magiclink"]
