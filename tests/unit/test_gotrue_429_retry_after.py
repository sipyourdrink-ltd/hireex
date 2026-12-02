"""MT-906 — GoTrue 429 cooldown carries ``retry_after_s`` in the body.

The login form has two distinct rate-limit copy variants depending on
whether the backend body carries an integer ``retry_after_s``:

* ``error_rate_limited_minutes`` ("try again in N minutes") — present
  when the body field is set.
* ``error_rate_limited`` ("try again later") — fallback when no field.

Pre-fix: the GoTrue 429 path raised a bare ``HTTPException(429, …,
headers=…)`` so only the header survived. The local rate-limiter
already raised ``AuthRateLimitedError`` — that path's body shape is
the contract; this test suite asserts the GoTrue path now matches.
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
from api.routes.auth import (
    _GOTRUE_DEFAULT_COOLDOWN_S,
    _parse_gotrue_retry_after,
    router as auth_router,
)
from core.config import Settings, get_settings

# excluded-pending-rewrite: the email catalogs are removed; these tests run
# the mail paths on the raw-key fallback of ``core.i18n.t``.
pytestmark = pytest.mark.usefixtures("i18n_raw_key_fallback")


# ---------------------------------------------------------------------------
# Pure-function: ``Retry-After`` parser
# ---------------------------------------------------------------------------


def test_parse_retry_after_integer_seconds() -> None:
    """Numeric seconds round-trip verbatim."""
    assert _parse_gotrue_retry_after("90") == 90
    assert _parse_gotrue_retry_after("1") == 1


def test_parse_retry_after_falls_back_when_empty() -> None:
    """An empty / whitespace value falls back to the documented default."""
    assert _parse_gotrue_retry_after(None) == _GOTRUE_DEFAULT_COOLDOWN_S
    assert _parse_gotrue_retry_after("") == _GOTRUE_DEFAULT_COOLDOWN_S
    assert _parse_gotrue_retry_after("   ") == _GOTRUE_DEFAULT_COOLDOWN_S


def test_parse_retry_after_handles_garbage() -> None:
    """Garbage values fall back to the default; never raise."""
    assert _parse_gotrue_retry_after("not a number") == _GOTRUE_DEFAULT_COOLDOWN_S


def test_parse_retry_after_handles_http_date() -> None:
    """RFC 7231 §7.1.3 HTTP-date form parses to a positive seconds delta.

    We only assert the result is a positive int because the value is
    "now + ε" (the helper computes a delta against ``datetime.now``).
    Past dates fall back to the documented default.
    """
    from email.utils import format_datetime
    from datetime import UTC, datetime, timedelta

    future = datetime.now(UTC) + timedelta(seconds=180)
    rendered = format_datetime(future)
    parsed = _parse_gotrue_retry_after(rendered)
    # Floor the assertion to handle scheduling jitter — anything between
    # 1 and 180 seconds is acceptable.
    assert 1 <= parsed <= 180


def test_parse_retry_after_past_date_falls_back() -> None:
    """A date in the past falls back to the documented default."""
    from email.utils import format_datetime
    from datetime import UTC, datetime, timedelta

    past = datetime.now(UTC) - timedelta(seconds=600)
    rendered = format_datetime(past)
    assert _parse_gotrue_retry_after(rendered) == _GOTRUE_DEFAULT_COOLDOWN_S


# ---------------------------------------------------------------------------
# Integration — ``/auth/login`` carries ``retry_after_s`` on a GoTrue 429
# ---------------------------------------------------------------------------


class _LiveModeSession:
    """Minimal AsyncSession stub.

    Returns the JSONB-quoted ``"live"`` for the ``app_settings`` mode
    read so the auth route's branch 2 fires (straight GoTrue OTP send)
    instead of branch 3 (preflight upsert + Resend ack). The 429 from
    GoTrue is the failure mode under test.
    """

    def __init__(self) -> None:
        self.bind = None
        self.committed = 0
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def execute(self, stmt: Any, *_a: Any, **_kw: Any) -> Any:
        sql = str(stmt)
        params = stmt.compile().params if hasattr(stmt, "compile") else {}
        self.calls.append((sql, dict(params)))

        class _R:
            def __init__(self, scalar_value: Any = None) -> None:
                self._scalar = scalar_value

            def scalar_one_or_none(self) -> Any:
                return self._scalar

            def mappings(self) -> "_R":
                return self

            def all(self) -> list[Any]:
                return []

            def scalars(self) -> "_R":
                return self

            def scalar(self) -> Any:
                return self._scalar

        # Mode read → return JSONB-quoted ``"live"`` so branch 2 fires.
        if "FROM app_settings" in sql:
            return _R('"live"')
        # Approved-invitations probe → ``None`` (irrelevant; live-mode
        # branch short-circuits the OR before this is read).
        return _R(None)

    async def commit(self) -> None:
        self.committed += 1

    async def close(self) -> None:
        pass


def _build_app(session: _LiveModeSession) -> FastAPI:
    """Spin a FastAPI app with the auth router + the unified 429 handler."""
    app = FastAPI()
    _register_auth_error_handlers(app)
    app.include_router(auth_router)

    def _settings_override() -> Settings:
        s = Settings()
        s.auth.gotrue_url = "http://gotrue.test"
        s.auth.gotrue_anon_key = "anon-test"
        s.auth.cookie_secure = False
        s.auth.cookie_domain = None
        s.web.public_origin = "https://app.example.com"
        s.admin.ultra_admins = []
        s.resend.api_key = ""
        return s

    async def _db_override() -> AsyncIterator[_LiveModeSession]:
        yield session

    app.dependency_overrides[get_settings] = _settings_override
    app.dependency_overrides[get_db] = _db_override
    return app


@pytest.fixture(autouse=True)
def _reset_limiter(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Reset the per-email limiter so a previous test cannot bleed.

    The per-email limiter probes Redis first; CI / dev hosts may have
    Redis up, so prior runs' window state can survive across pytest
    invocations. Patch the Redis probe to immediately return the
    "unavailable" sentinel so the limiter falls through to the bounded
    in-memory window — which we DO clear via :func:`_reset_email_limiter`
    on each test boundary.
    """
    import api.middleware.rate_limiter as rl

    async def _no_redis(_key: str, _now: float) -> tuple[int, float | None]:
        return (-1, None)

    monkeypatch.setattr(rl, "_redis_limit_check", _no_redis)
    monkeypatch.setattr(rl, "_redis_global_limit_check", _no_redis)
    _reset_email_limiter()
    yield
    _reset_email_limiter()


def test_gotrue_429_with_retry_after_lands_on_body() -> None:
    """GoTrue 429 + ``Retry-After: 240`` → body has ``retry_after_s=240``."""
    session = _LiveModeSession()
    app = _build_app(session)
    with respx.mock(assert_all_called=True) as mock:
        mock.post("http://gotrue.test/otp").mock(
            return_value=httpx.Response(
                429,
                headers={"retry-after": "240"},
                text="over_email_send",
            ),
        )
        with TestClient(app) as client:
            r = client.post("/auth/login", json={"email": "user@example.com"})
    assert r.status_code == 429, r.text
    body = r.json()
    assert body.get("retry_after_s") == 240
    assert "detail" in body
    # Retry-After header survives too.
    assert r.headers.get("retry-after") == "240"


def test_gotrue_429_without_retry_after_uses_default() -> None:
    """GoTrue 429 with no ``Retry-After`` → body still ships the 60s default."""
    session = _LiveModeSession()
    app = _build_app(session)
    with respx.mock(assert_all_called=True) as mock:
        mock.post("http://gotrue.test/otp").mock(
            return_value=httpx.Response(429, text="bare 429"),
        )
        with TestClient(app) as client:
            r = client.post("/auth/login", json={"email": "user@example.com"})
    assert r.status_code == 429
    body = r.json()
    assert body.get("retry_after_s") == _GOTRUE_DEFAULT_COOLDOWN_S
    # Header is set from the resolved seconds, never empty.
    assert r.headers.get("retry-after") == str(_GOTRUE_DEFAULT_COOLDOWN_S)
