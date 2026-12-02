"""MT-630 — GET /api/unsubscribe MUST NOT mutate state.

Mail clients prefetch unsubscribe URLs (Apple Mail Privacy, Gmail image
proxy, M365 SafeLinks, Mimecast, Proofpoint, Outlook ATP). A mutating
GET silently unsubscribes paying users behind every corporate inbox
gateway. This file pins the contract:

* GET renders a confirmation HTML form with a one-click POST button —
  no DB writes.
* GET on a bad / expired token returns 400.
* POST is the only mutating path; it INSERTs the suppression row.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any

from fastapi import FastAPI
import httpx
import pytest

from api.dependencies import get_db
from api.routes.unsubscribe import router as unsubscribe_router
from core.admin.unsubscribe_token import sign_unsubscribe_token
from core.config import get_settings

_TEST_JWT_SECRET = "unit-test-jwt-secret-min-32-chars-of-entropy-x"


class _FakeSession:
    """Minimal session stub that records every ``execute`` call.

    The real ``AsyncSession`` is unnecessary for this test — we only
    care whether the GET handler calls ``execute`` at all (it must
    not, MT-630), and that the POST handler calls it exactly once.
    """

    def __init__(self) -> None:
        self.executes: list[tuple[Any, dict[str, Any] | None]] = []
        self.commits: int = 0

    async def execute(
        self,
        stmt: Any,
        params: dict[str, Any] | None = None,
    ) -> None:
        self.executes.append((stmt, params))

    async def commit(self) -> None:
        self.commits += 1


def _stub_settings() -> SimpleNamespace:
    """Tiny stand-in for the real Settings — only ``auth.jwt_secret`` is read."""
    return SimpleNamespace(auth=SimpleNamespace(jwt_secret=_TEST_JWT_SECRET))


def _make_app(fake_session: _FakeSession) -> FastAPI:
    app = FastAPI()
    app.include_router(unsubscribe_router)

    async def _get_db_override() -> AsyncIterator[_FakeSession]:
        yield fake_session

    def _get_settings_override() -> SimpleNamespace:
        return _stub_settings()

    app.dependency_overrides[get_db] = _get_db_override
    app.dependency_overrides[get_settings] = _get_settings_override
    return app


@pytest.mark.asyncio
async def test_get_does_not_mutate_state() -> None:
    """MT-630: scanner prefetch GET must not write to email_suppressions."""
    token = sign_unsubscribe_token("user1@example.com", _TEST_JWT_SECRET)
    fake_session = _FakeSession()
    app = _make_app(fake_session)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://test",
    ) as client:
        resp = await client.get(f"/api/unsubscribe?t={token}")

    assert resp.status_code == 200
    assert "Confirm unsubscribe" in resp.text
    assert f"action='/api/unsubscribe?t={token}'" in resp.text
    # The smoking-gun assertion: zero DB calls on a GET.
    assert fake_session.executes == []
    assert fake_session.commits == 0
    # Defence-in-depth headers.
    assert resp.headers["cache-control"] == "no-store"
    assert resp.headers["x-robots-tag"] == "noindex, nofollow"
    assert resp.headers["vary"] == "User-Agent"


@pytest.mark.asyncio
async def test_get_with_bad_token_returns_400_no_mutation() -> None:
    """A scanner with a forged token must not 200 *or* mutate."""
    fake_session = _FakeSession()
    app = _make_app(fake_session)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://test",
    ) as client:
        resp = await client.get("/api/unsubscribe?t=garbage.token.here")

    assert resp.status_code == 400
    assert fake_session.executes == []
    assert fake_session.commits == 0


@pytest.mark.asyncio
async def test_post_commits_suppression() -> None:
    """RFC 8058 path still flips the suppression row."""
    token = sign_unsubscribe_token("user1@example.com", _TEST_JWT_SECRET)
    fake_session = _FakeSession()
    app = _make_app(fake_session)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://test",
    ) as client:
        resp = await client.post(f"/api/unsubscribe?t={token}")

    assert resp.status_code == 204
    # One INSERT + one commit.
    assert len(fake_session.executes) == 1
    assert fake_session.commits == 1
    _stmt, params = fake_session.executes[0]
    assert params == {"email": "user1@example.com", "token": token[:200]}
