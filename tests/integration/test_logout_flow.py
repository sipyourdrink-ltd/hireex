"""End-to-end logout flow (MT-21).

The contract under test:

1. With a valid JWT (jti claim present), ``GET /whoami`` returns 200 and
   a ``user_sessions`` row appears for that ``jti``.
2. ``POST /auth/logout`` returns 204 + a cookie-clear ``Set-Cookie``,
   and stamps ``revoked_at`` on the row.
3. Re-using the same JWT against ``/whoami`` now 401s with the
   ``Session revoked.`` detail — even though the signature is still
   valid until ``exp``.
4. ``POST /auth/logout`` is idempotent — a repeat call still returns
   204 (and is a no-op on the audit table).
5. Logging in twice mints two sessions; revoking one leaves the other
   active.

GoTrue is not exercised here — the logout route reads the JWT directly
from the cookie / header, so the only mock surface is the JWT itself.
The DB is an in-memory SQLite that lives for the duration of the test.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any
from uuid import uuid4

from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from jose import jwt
import pytest
import pytest_asyncio
from sqlalchemy import String
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker
from sqlmodel import SQLModel

from api.dependencies import get_db
from api.deps.auth import get_current_user
from api.routes.auth import router as auth_router
from core.config import Settings, get_settings
from core.db.models import User, UserSession
from tests import _sqlite_pg_types  # noqa: F401  (SQLite DDL for PG types)

# Test-only constant — the production secret comes from
# ``HIREEX_AUTH__JWT_SECRET`` and is never hard-coded.
_SECRET = "test-secret-please-change-in-prod-32-bytes-min"


def _make_token(
    email: str,
    *,
    jti: str | None = None,
    secret: str = _SECRET,
    expires_in: int = 3600,
) -> str:
    """Mint a GoTrue-shaped HS256 token; ``jti`` defaults to a fresh UUID."""
    now = datetime.now(UTC)
    claims: dict[str, Any] = {
        "sub": str(uuid4()),
        "email": email,
        "aud": "authenticated",
        "exp": int((now + timedelta(seconds=expires_in)).timestamp()),
        "iat": int(now.timestamp()),
        "jti": jti or str(uuid4()),
    }
    return jwt.encode(claims, secret, algorithm="HS256")


@pytest_asyncio.fixture
async def db_factory() -> AsyncIterator[Any]:
    """Yield a (factory, dispose) pair for an in-memory SQLite database.

    Both ``users`` and ``user_sessions`` are created. ``users.email``
    uses ``CITEXT`` on Postgres but SQLite has no compiler for it, so
    we minimally swap the column type for the test schema only — the
    in-memory DB never sees a real CITEXT load.
    """
    # Patch CITEXT → TEXT only in the local metadata copy used here so
    # the schema can be reflected on SQLite.
    user_table = User.__table__
    original_type = user_table.c.email.type
    user_table.c.email.type = String()
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        future=True,
    )
    _sqlite_pg_types.add_set_config(engine)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(
                lambda sync_conn: SQLModel.metadata.create_all(
                    sync_conn,
                    tables=[user_table, UserSession.__table__],
                ),
            )
        factory = sessionmaker(
            engine,
            class_=AsyncSession,
            expire_on_commit=False,
        )
        yield factory
    finally:
        user_table.c.email.type = original_type
        await engine.dispose()


@pytest.fixture
def app(db_factory: Any) -> FastAPI:
    """Mount auth router + a tiny protected probe on a fresh FastAPI app."""
    test_app = FastAPI()
    test_app.include_router(auth_router)

    @test_app.get("/whoami")
    async def whoami(
        user: Annotated[User, Depends(get_current_user)],
    ) -> dict[str, Any]:
        return {"email": user.email, "id": str(user.id)}

    async def _gen_db() -> AsyncIterator[AsyncSession]:
        # Mirrors ``get_db`` -> ``get_session``: commit when the request
        # body completes, roll back when it raises.
        async with db_factory() as session:
            try:
                yield session
            except Exception:
                await session.rollback()
                raise
            else:
                await session.commit()

    def _settings_override() -> Settings:
        s = Settings()
        s.auth.jwt_secret = _SECRET
        s.auth.cookie_secure = False
        s.auth.cookie_domain = None
        s.auth.cookie_name = "hireex-session"
        return s

    test_app.dependency_overrides[get_db] = _gen_db
    test_app.dependency_overrides[get_settings] = _settings_override
    return test_app


def test_login_records_session_then_logout_revokes(app: FastAPI) -> None:
    jti = "jti-login-then-logout"
    token = _make_token("alice@example.com", jti=jti)
    with TestClient(app) as client:
        # 1. Hitting a protected route mints the user_sessions row.
        r = client.get(
            "/whoami",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert r.status_code == 200, r.text
        assert r.json()["email"] == "alice@example.com"

        # 2. Logout returns 204 + cookie-clear header.
        r = client.post(
            "/auth/logout",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert r.status_code == 204
        set_cookie = r.headers.get("set-cookie", "")
        assert "hireex-session=" in set_cookie
        assert "Max-Age=0" in set_cookie
        assert "HttpOnly" in set_cookie
        # P1-cookie: SameSite=Lax is the canonical setting; Strict
        # blocked the magic-link cross-site POST in some clients.
        # ``cookie_attrs`` refuses None / unknown values outright.
        assert "samesite=lax" in set_cookie.lower()
        assert "samesite=none" not in set_cookie.lower()

        # 3. Re-using the JWT now hits the kill-switch.
        r = client.get(
            "/whoami",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert r.status_code == 401
        assert r.json()["detail"] == "Session revoked."


def test_logout_via_cookie_works(app: FastAPI) -> None:
    """The route honours the ``hireex-session`` cookie, not just headers."""
    jti = "jti-cookie-logout"
    token = _make_token("bob@example.com", jti=jti)
    with TestClient(app) as client:
        client.cookies.set("hireex-session", token)
        r = client.get("/whoami")
        assert r.status_code == 200
        # Re-set in case TestClient dropped it after the redirect.
        client.cookies.set("hireex-session", token)
        r = client.post("/auth/logout")
        assert r.status_code == 204
        # Cookie cleared on the response — TestClient applies it to the
        # jar. Subsequent /whoami without re-setting must 401.
        client.cookies.clear()
        client.cookies.set("hireex-session", token)
        r = client.get("/whoami")
        assert r.status_code == 401
        assert r.json()["detail"] == "Session revoked."


def test_logout_is_idempotent(app: FastAPI) -> None:
    """A second logout with the same JWT still returns 204."""
    token = _make_token("carol@example.com", jti="jti-idem")
    with TestClient(app) as client:
        client.get("/whoami", headers={"Authorization": f"Bearer {token}"})
        r1 = client.post(
            "/auth/logout",
            headers={"Authorization": f"Bearer {token}"},
        )
        r2 = client.post(
            "/auth/logout",
            headers={"Authorization": f"Bearer {token}"},
        )
    assert r1.status_code == 204
    assert r2.status_code == 204


def test_logout_without_token_clears_cookie_204(app: FastAPI) -> None:
    """Calling /logout cold (no session) is still a clean 204 + clear."""
    with TestClient(app) as client:
        r = client.post("/auth/logout")
    assert r.status_code == 204
    set_cookie = r.headers.get("set-cookie", "")
    assert "hireex-session=" in set_cookie
    assert "Max-Age=0" in set_cookie


def test_two_sessions_only_targeted_one_revoked(app: FastAPI) -> None:
    """Two logins → two sessions; logout(t1) leaves t2 still working."""
    t1 = _make_token("dave@example.com", jti="jti-dave-1")
    t2 = _make_token("dave@example.com", jti="jti-dave-2")
    with TestClient(app) as client:
        assert (
            client.get(
                "/whoami",
                headers={"Authorization": f"Bearer {t1}"},
            ).status_code
            == 200
        )
        assert (
            client.get(
                "/whoami",
                headers={"Authorization": f"Bearer {t2}"},
            ).status_code
            == 200
        )
        # Revoke only t1.
        r = client.post(
            "/auth/logout",
            headers={"Authorization": f"Bearer {t1}"},
        )
        assert r.status_code == 204
        # t1 → 401, t2 → 200.
        assert (
            client.get(
                "/whoami",
                headers={"Authorization": f"Bearer {t1}"},
            ).status_code
            == 401
        )
        assert (
            client.get(
                "/whoami",
                headers={"Authorization": f"Bearer {t2}"},
            ).status_code
            == 200
        )


def test_logout_with_garbage_token_returns_204(app: FastAPI) -> None:
    """A non-decodable token does not 500 — still a clean 204 cookie clear."""
    with TestClient(app) as client:
        r = client.post(
            "/auth/logout",
            headers={"Authorization": "Bearer not.a.valid.jwt"},
        )
    assert r.status_code == 204
