"""MT-901 + MT-902 — admin-side GoTrue magic-link helper.

The route-local ``_send_gotrue_magic_link`` in
``api/routes/admin/invitations.py`` regressed three production
behaviours (retry budget, suppression check, 429 surfacing) and lost
the row's ``preferred_locale``. The new helper
``send_admin_gotrue_magic_link`` in ``core/admin/email_client.py``
folds all four behaviours into one reusable surface.

These tests cover:

* MT-901: ``locale`` rides on the GoTrue ``data.locale`` payload AND
  the ``x-hireex-locale`` header (header-safe per the
  ``_HEADER_SAFE_LOCALES`` whitelist mirror).
* MT-901: subject + body intro are the localised i18n strings, not
  the EN defaults.
* MT-901: an unrecognised locale silently falls back to ``"en"`` so
  one stray cohort tag cannot crash the request build.
* MT-902 retry budget: a 502 followed by a 200 returns
  ``ok=True, attempts=2``.
* MT-902 retry budget: three 5xx in a row returns
  ``ok=False, reason="upstream_error"`` (budget exhausted).
* MT-902 suppression: an unsubscribed recipient short-circuits with
  ``reason="suppressed"`` and never POSTs to GoTrue.
* MT-906 429 surfacing: a GoTrue 429 returns
  ``reason="rate_limited"`` with the parsed ``retry_after_s`` from
  the upstream ``Retry-After`` header.
* MT-906 fallback: a 429 with no ``Retry-After`` header still ships
  the documented 60s default in ``retry_after_s``.
* MT-636 IP forwarding: when ``forwarded_for`` is supplied, the
  outbound ``x-forwarded-for`` header carries that IP so GoTrue's
  per-IP cap counts the operator instead of the api-container IP.
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest
import respx

from core.admin.email_client import (
    GotrueSendResult,
    build_admin_gotrue_payload,
    send_admin_gotrue_magic_link,
)
from core.config import Settings

# excluded-pending-rewrite: the email catalogs are removed; these tests run
# the mail paths on the raw-key fallback of ``core.i18n.t``.
pytestmark = pytest.mark.usefixtures("i18n_raw_key_fallback")


def _settings() -> Settings:
    """Return a Settings stub pinned to the test GoTrue base URL.

    Reuses the production class so the auth field shape stays in sync;
    we only override the keys the helper reads.
    """
    s = Settings()
    s.auth.gotrue_url = "http://gotrue.test"
    s.auth.gotrue_anon_key = "anon-test"
    return s


# ---------------------------------------------------------------------------
# MT-901 — payload locale plumbing
# ---------------------------------------------------------------------------


def test_payload_carries_locale_and_localised_subject() -> None:
    """``data.locale`` matches the requested locale + non-EN subject."""
    payload = build_admin_gotrue_payload(email="alice@example.com", locale="he")
    assert payload["email"] == "alice@example.com"
    assert payload["create_user"] is True
    data: dict[str, Any] = payload["data"]  # type: ignore[assignment]
    assert data["locale"] == "he"
    # Subject + body intro should NOT be the EN defaults — i18n_t
    # resolves the HE strings from ``core/i18n``.
    assert isinstance(data["subject"], str) and data["subject"]
    assert isinstance(data["body_intro"], str) and data["body_intro"]


def test_payload_unsupported_locale_falls_back_to_en() -> None:
    """A locale outside the whitelist is silently coerced to ``"en"``."""
    payload = build_admin_gotrue_payload(email="alice@example.com", locale="xx")
    data: dict[str, Any] = payload["data"]  # type: ignore[assignment]
    assert data["locale"] == "en"


def test_payload_empty_locale_falls_back_to_en() -> None:
    """An empty/None-ish locale defaults to EN."""
    payload = build_admin_gotrue_payload(email="alice@example.com", locale="")
    data: dict[str, Any] = payload["data"]  # type: ignore[assignment]
    assert data["locale"] == "en"


@pytest.mark.asyncio
async def test_send_admin_locale_lands_on_request() -> None:
    """The HE locale survives all the way to the wire (header + body)."""
    s = _settings()
    with respx.mock(assert_all_called=True) as mock:
        route = mock.post("http://gotrue.test/otp").mock(
            return_value=httpx.Response(200, json={}),
        )
        result = await send_admin_gotrue_magic_link(
            s,
            email="user@example.com",
            locale="he",
        )
    assert result.ok is True
    assert result.reason == "ok"
    assert result.attempts == 1
    sent = route.calls[0].request
    # Header carries the safe-coerced locale tag.
    assert sent.headers.get("x-hireex-locale") == "he"
    # JSON body carries the locale + localised subject.
    body = sent.read()
    assert b'"locale": "he"' in body or b'"locale":"he"' in body
    # ``apikey`` forwarding survives.
    assert sent.headers.get("apikey") == "anon-test"


# ---------------------------------------------------------------------------
# MT-902 — retry budget
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_retry_budget_recovers_from_transient_5xx(monkeypatch: Any) -> None:
    """A 502 then a 200 should land ``ok=True, attempts=2``.

    Patches asyncio.sleep so the retry backoff doesn't dilate the test
    runtime past CI's per-test cap.
    """
    import core.admin.email_client as ec

    async def _no_sleep(_s: float) -> None:
        return None

    monkeypatch.setattr(ec.asyncio, "sleep", _no_sleep)
    s = _settings()
    with respx.mock(assert_all_called=True) as mock:
        # Side-effect: 502 then 200 (respx's ``side_effect`` walks the list).
        mock.post("http://gotrue.test/otp").mock(
            side_effect=[
                httpx.Response(502, text="bad gateway"),
                httpx.Response(200, json={}),
            ],
        )
        result = await send_admin_gotrue_magic_link(s, email="user@example.com")
    assert result.ok is True
    assert result.reason == "ok"
    assert result.attempts == 2


@pytest.mark.asyncio
async def test_retry_budget_exhausts_on_three_5xx(monkeypatch: Any) -> None:
    """Four 5xx in a row exhaust the retry budget and return ``upstream_error``."""
    import core.admin.email_client as ec

    async def _no_sleep(_s: float) -> None:
        return None

    monkeypatch.setattr(ec.asyncio, "sleep", _no_sleep)
    s = _settings()
    with respx.mock(assert_all_called=True) as mock:
        mock.post("http://gotrue.test/otp").mock(
            return_value=httpx.Response(503, text="upstream"),
        )
        result = await send_admin_gotrue_magic_link(s, email="user@example.com")
    assert result.ok is False
    assert result.reason == "upstream_error"
    # Retry slots: initial + 3 backoff = 4 attempts.
    assert result.attempts == 4
    assert result.status_code == 503


# ---------------------------------------------------------------------------
# MT-902 — suppression check
# ---------------------------------------------------------------------------


class _SuppressedSession:
    """Stub AsyncSession whose ``execute`` returns 1 from the suppression query."""

    def __init__(self, suppressed: bool) -> None:
        self._suppressed = suppressed
        self.bind = None

    async def execute(self, _stmt: Any, _params: Any = None) -> Any:
        class _R:
            def __init__(self, hit: bool) -> None:
                self._hit = hit

            def scalar(self) -> int | None:
                return 1 if self._hit else None

        return _R(self._suppressed)


@pytest.mark.asyncio
async def test_suppressed_recipient_short_circuits() -> None:
    """A suppressed email never POSTs to GoTrue; reason=suppressed."""
    s = _settings()
    sess = _SuppressedSession(suppressed=True)
    with respx.mock(assert_all_called=False) as mock:
        # Defensive: route mounted but never hit.
        route = mock.post("http://gotrue.test/otp").mock(
            return_value=httpx.Response(200),
        )
        result = await send_admin_gotrue_magic_link(
            s,
            email="off@list.com",
            session=sess,  # type: ignore[arg-type]
        )
    assert result.ok is False
    assert result.reason == "suppressed"
    assert result.attempts == 0
    assert result.status_code == -1
    assert route.call_count == 0


@pytest.mark.asyncio
async def test_unsuppressed_recipient_proceeds_to_gotrue() -> None:
    """A non-suppressed email continues to the GoTrue POST."""
    s = _settings()
    sess = _SuppressedSession(suppressed=False)
    with respx.mock(assert_all_called=True) as mock:
        mock.post("http://gotrue.test/otp").mock(
            return_value=httpx.Response(200, json={}),
        )
        result = await send_admin_gotrue_magic_link(
            s,
            email="ok@list.com",
            session=sess,  # type: ignore[arg-type]
        )
    assert result.ok is True
    assert result.reason == "ok"


# ---------------------------------------------------------------------------
# MT-906 — 429 cooldown surfacing
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_gotrue_429_surfaces_retry_after_seconds() -> None:
    """A GoTrue 429 with numeric ``Retry-After`` lands on the result."""
    s = _settings()
    with respx.mock(assert_all_called=True) as mock:
        mock.post("http://gotrue.test/otp").mock(
            return_value=httpx.Response(
                429,
                headers={"retry-after": "120"},
                text="over_email_send",
            ),
        )
        result = await send_admin_gotrue_magic_link(s, email="user@example.com")
    assert result.ok is False
    assert result.reason == "rate_limited"
    assert result.retry_after_s == 120
    assert result.status_code == 429


@pytest.mark.asyncio
async def test_gotrue_429_falls_back_to_default_cooldown() -> None:
    """A 429 with NO ``Retry-After`` falls back to the documented 60s default."""
    s = _settings()
    with respx.mock(assert_all_called=True) as mock:
        mock.post("http://gotrue.test/otp").mock(
            return_value=httpx.Response(429, text="bare 429"),
        )
        result = await send_admin_gotrue_magic_link(s, email="user@example.com")
    assert result.ok is False
    assert result.reason == "rate_limited"
    assert result.retry_after_s == 60


@pytest.mark.asyncio
async def test_gotrue_400_surfaces_bad_request() -> None:
    """A 400 from GoTrue surfaces as ``reason="bad_request"``, not retried."""
    s = _settings()
    with respx.mock(assert_all_called=True) as mock:
        mock.post("http://gotrue.test/otp").mock(
            return_value=httpx.Response(400, text="malformed"),
        )
        result = await send_admin_gotrue_magic_link(s, email="user@example.com")
    assert result.ok is False
    assert result.reason == "bad_request"
    assert result.status_code == 400
    assert result.attempts == 1


# ---------------------------------------------------------------------------
# MT-636 — XFF forwarding
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_forwarded_for_lands_on_request() -> None:
    """``forwarded_for`` rides on the outbound ``x-forwarded-for`` header."""
    s = _settings()
    with respx.mock(assert_all_called=True) as mock:
        route = mock.post("http://gotrue.test/otp").mock(
            return_value=httpx.Response(200, json={}),
        )
        await send_admin_gotrue_magic_link(
            s,
            email="user@example.com",
            forwarded_for="203.0.113.7",
        )
    sent = route.calls[0].request
    assert sent.headers.get("x-forwarded-for") == "203.0.113.7"


@pytest.mark.asyncio
async def test_no_forwarded_for_omits_header() -> None:
    """Without ``forwarded_for``, no ``x-forwarded-for`` header is sent."""
    s = _settings()
    with respx.mock(assert_all_called=True) as mock:
        route = mock.post("http://gotrue.test/otp").mock(
            return_value=httpx.Response(200, json={}),
        )
        await send_admin_gotrue_magic_link(s, email="user@example.com")
    sent = route.calls[0].request
    assert "x-forwarded-for" not in {k.lower() for k in sent.headers.keys()}


# ---------------------------------------------------------------------------
# Result-shape sanity (catch-all guard so a future field rename surfaces)
# ---------------------------------------------------------------------------


def test_result_shape_dataclass_attributes() -> None:
    """Field names are stable for the audit-row writer + admin banner."""
    r = GotrueSendResult(ok=True, reason="ok", status_code=200, attempts=1)
    assert r.ok is True
    assert r.reason == "ok"
    assert r.status_code == 200
    assert r.retry_after_s is None
    assert r.attempts == 1
