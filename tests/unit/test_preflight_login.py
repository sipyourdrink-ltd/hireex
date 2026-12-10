"""Unit tests for the MT-19 three-branch login (``api/routes/auth.py``).

Each branch is exercised in isolation by overriding the dependency
injectors. GoTrue's ``/otp`` is stubbed via ``respx``; Resend's
``/emails`` is stubbed the same way. The DB session is faked with a
small stub that records the SQL the route fires so the partial-unique
INSERT and the JSONB mode read both surface in the assertions.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from typing import Any
from unittest.mock import AsyncMock, MagicMock

from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx
import pytest
import respx

from api.dependencies import get_db
from api.middleware.rate_limiter import _reset_email_limiter
from api.routes.auth import router as auth_router
from core.config import Settings, get_settings

# ---------------------------------------------------------------------------
# Fake AsyncSession — records every executed SQL string + params
# ---------------------------------------------------------------------------


class _FakeResult:
    def __init__(self, scalar: Any = None) -> None:
        self._scalar = scalar
        # Rows affected (the email outbox INSERT reads it).
        self.rowcount = 1

    def scalar_one_or_none(self) -> Any:
        return self._scalar

    def scalar(self) -> Any:
        return self._scalar

    def mappings(self) -> _FakeResult:
        return self

    def all(self) -> list[Any]:
        return []

    def scalars(self) -> _FakeResult:
        return self


class FakeSession:
    """Records every SQL the route layer fires; configurable scalar returns."""

    def __init__(
        self,
        *,
        mode_value: str | None = None,
        approved_email: str | None = None,
    ) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        # ``AsyncSession.bind``: no engine behind the double.
        self.bind = None
        self._mode_value = mode_value
        self._approved_email = approved_email
        self.committed = 0

    async def execute(self, stmt: Any, *_a: Any, **_kw: Any) -> _FakeResult:
        sql = str(stmt)
        params = stmt.compile().params if hasattr(stmt, "compile") else {}
        self.calls.append((sql, dict(params)))
        # Simulate the mode read.
        if "FROM app_settings" in sql:
            return _FakeResult(self._mode_value)
        # Simulate the approved-email check.
        if "FROM approved_invitations" in sql:
            return _FakeResult(
                1
                if (
                    self._approved_email and params.get("email") == self._approved_email
                )
                else None,
            )
        # INSERT INTO pending_invitations RETURNING id.
        if "INSERT INTO pending_invitations" in sql:
            return _FakeResult("00000000-0000-0000-0000-000000000aaa")
        # INSERT INTO users (ultra-admin upsert) — no return value used.
        return _FakeResult(None)

    async def commit(self) -> None:
        self.committed += 1

    async def close(self) -> None:
        pass


# ---------------------------------------------------------------------------
# Fixture that mounts the auth router on a clean app + overrides
# ---------------------------------------------------------------------------


def _build_app(session: FakeSession) -> FastAPI:
    app = FastAPI()
    app.include_router(auth_router)

    def _settings_override() -> Settings:
        s = Settings()
        s.auth.gotrue_url = "http://gotrue.test"
        s.auth.gotrue_anon_key = "anon-test"
        s.auth.cookie_secure = False
        s.auth.cookie_domain = None
        s.web.public_origin = "https://app.example.com"
        # Tighten allowlist to the exact email the test uses.
        s.admin.ultra_admins = ["admin@example.com", "owner@example.com"]
        # Resend disabled for the unit suite — falls into the no-op
        # branch so we never make a network call from the helper.
        s.resend.api_key = ""
        return s

    async def _db_override() -> AsyncIterator[FakeSession]:
        yield session

    app.dependency_overrides[get_settings] = _settings_override
    app.dependency_overrides[get_db] = _db_override
    return app


@pytest.fixture(autouse=True)
def _reset_limiter(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    # Keep the per-email limiter on its in-memory window, which this
    # fixture resets; a reachable Redis would carry counts across tests
    # and runs.
    offline = MagicMock()
    offline.client = None
    offline.connected = False
    offline.connect = AsyncMock(side_effect=RuntimeError("redis offline"))
    monkeypatch.setattr("core.cache.redis_helper.cache", offline)
    _reset_email_limiter()
    yield
    _reset_email_limiter()


# ---------------------------------------------------------------------------
# Branch 1: ultra-admin allowlist short-circuits to GoTrue
# ---------------------------------------------------------------------------


def test_ultra_admin_login_calls_gotrue() -> None:
    """An allowlist email goes straight to GoTrue, no pending row."""
    session = FakeSession(mode_value=None)
    app = _build_app(session)
    with respx.mock(assert_all_called=True) as mock:
        mock.post("http://gotrue.test/otp").mock(
            return_value=httpx.Response(200, json={}),
        )
        with TestClient(app) as client:
            r = client.post(
                "/auth/login",
                json={"email": "admin@example.com"},
            )
    assert r.status_code == 202, r.text
    assert r.json() == {"status": "sent", "locale": "en"}
    # No pending row was inserted.
    assert not any(
        "INSERT INTO pending_invitations" in sql for sql, _ in session.calls
    ), session.calls
    # The ultra-admin upsert ran.
    assert any(
        "INSERT INTO users" in sql and "is_ultra_admin" in sql
        for sql, _ in session.calls
    ), session.calls


# ---------------------------------------------------------------------------
# Branch 2: live mode → straight GoTrue
# ---------------------------------------------------------------------------


def test_live_mode_unknown_email_calls_gotrue() -> None:
    """Mode=live + unknown email → GoTrue OTP, no pending row."""
    session = FakeSession(mode_value='"live"')
    app = _build_app(session)
    with respx.mock(assert_all_called=True) as mock:
        mock.post("http://gotrue.test/otp").mock(
            return_value=httpx.Response(200, json={}),
        )
        with TestClient(app) as client:
            r = client.post(
                "/auth/login",
                json={"email": "stranger@example.com"},
            )
    assert r.status_code == 202
    assert not any(
        "INSERT INTO pending_invitations" in sql for sql, _ in session.calls
    ), session.calls


# ---------------------------------------------------------------------------
# Branch 2 (variant): preflight + already-approved → straight GoTrue
# ---------------------------------------------------------------------------


def test_approved_email_in_preflight_calls_gotrue() -> None:
    """Email in approved_invitations bypasses the gate even in preflight."""
    session = FakeSession(
        mode_value='"preflight"',
        approved_email="alice@example.com",
    )
    app = _build_app(session)
    with respx.mock(assert_all_called=True) as mock:
        mock.post("http://gotrue.test/otp").mock(
            return_value=httpx.Response(200, json={}),
        )
        with TestClient(app) as client:
            r = client.post(
                "/auth/login",
                json={"email": "alice@example.com"},
            )
    assert r.status_code == 202
    assert not any(
        "INSERT INTO pending_invitations" in sql for sql, _ in session.calls
    ), session.calls


# ---------------------------------------------------------------------------
# Branch 3: preflight + unknown → pending row + neutral 202
# ---------------------------------------------------------------------------


def test_preflight_unknown_email_creates_pending_row() -> None:
    """Mode=preflight + unknown email → pending_invitations insert, no GoTrue."""
    session = FakeSession(mode_value='"preflight"')
    app = _build_app(session)
    # GoTrue should NEVER be hit on this branch — assert via respx that
    # any call to it would fail the test (no route registered).
    with respx.mock(assert_all_called=False) as _mock, TestClient(app) as client:
        r = client.post(
            "/auth/login",
            json={"email": "outsider@example.com"},
        )
    assert r.status_code == 202
    # Same neutral envelope as the live flow — anti-enumeration.
    assert r.json() == {"status": "sent", "locale": "en"}
    # Pending row INSERT ran.
    assert any("INSERT INTO pending_invitations" in sql for sql, _ in session.calls), (
        session.calls
    )


def test_response_envelope_is_identical_across_branches() -> None:
    """All three branches return the same neutral payload."""
    # Branch 1
    session_1 = FakeSession()
    app_1 = _build_app(session_1)
    with respx.mock() as mock:
        mock.post("http://gotrue.test/otp").mock(
            return_value=httpx.Response(200, json={}),
        )
        with TestClient(app_1) as client:
            r1 = client.post("/auth/login", json={"email": "admin@example.com"})
    # Branch 3
    session_3 = FakeSession(mode_value='"preflight"')
    app_3 = _build_app(session_3)
    with respx.mock() as _mock, TestClient(app_3) as client:
        r3 = client.post("/auth/login", json={"email": "outsider@example.com"})
    assert r1.json() == r3.json()
    assert r1.status_code == r3.status_code == 202
