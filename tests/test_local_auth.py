from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import HTTPException
from sqlalchemy import func, select, text
from starlette.requests import Request

from app.auth import current_user, require_admin
from app.config import Settings
from app.db import session_scope
from app.main import create_app
from app.tables.identity import User, UserSession
from test_identity_db import _app_role_session, _create_user
from test_identity_db import identity_database as identity_database
from test_identity_db import postgres_database as postgres_database

AUTH_SECRET = "local-auth-test-secret-" + "s" * 32
ACCOUNT_FIELDS = {"id", "role", "auth_mode", "created_at"}


def _request(app: object, path: str = "/api/account") -> Request:
    return Request(
        {
            "type": "http",
            "method": "GET",
            "path": path,
            "headers": [],
            "query_string": b"",
            "app": app,
        }
    )


def _lite_app(database_url: str) -> object:
    return create_app(Settings(database_url=database_url), require_web=False)


def _authenticated_app(database_url: str) -> object:
    return create_app(
        Settings(
            database_url=database_url,
            local_single_user=False,
            allow_remote=True,
            allowed_hosts=("hireex.ai",),
            jwt_secret=AUTH_SECRET,
        ),
        require_web=False,
    )


async def test_local_owner_and_authorization(identity_database: str) -> None:
    app = _lite_app(identity_database)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        first = await client.get("/api/account")
        second = await client.get("/api/account")

        assert first.status_code == 200
        assert second.status_code == 200
        assert "set-cookie" not in first.headers
        assert set(first.json()) == ACCOUNT_FIELDS
        assert first.json()["role"] == "owner"
        assert first.json()["auth_mode"] == "local"
        owner_id = UUID(first.json()["id"])
        assert UUID(second.json()["id"]) == owner_id
        created_at = datetime.fromisoformat(first.json()["created_at"])
        assert created_at.utcoffset() == timedelta(0)
        assert set(second.json()) == ACCOUNT_FIELDS
        assert second.json()["created_at"] == first.json()["created_at"]

        concurrent = await asyncio.gather(*(client.get("/api/account") for _ in range(8)))
        for response in concurrent:
            assert response.status_code == 200
            assert UUID(response.json()["id"]) == owner_id
            assert response.json()["role"] == "owner"

    async with session_scope() as session:
        owners = (await session.scalars(select(User).where(User.is_owner.is_(True)))).all()
        everyone = await session.scalar(select(func.count()).select_from(User))
        stored_owner = owners[0]
    assert len(owners) == 1
    assert everyone == 1
    assert stored_owner.id == owner_id
    assert stored_owner.created_at == created_at

    other_id = await _create_user()
    assert other_id != owner_id
    expires_at = datetime.now(UTC) + timedelta(hours=1)
    async with session_scope() as session:
        session.add(
            UserSession(user_id=owner_id, token_hash="local-owner-token", expires_at=expires_at)
        )
        session.add(
            UserSession(user_id=other_id, token_hash="local-other-token", expires_at=expires_at)
        )

    request = _request(app)
    async with _app_role_session(identity_database) as session:
        resolved = await current_user(request, session)
        stamped = await session.scalar(text("SELECT current_setting('app.current_user_id', true)"))
        visible_tokens = (await session.scalars(select(UserSession.token_hash))).all()
        assert resolved.id == owner_id
        assert resolved.is_owner is True
        assert stamped == str(owner_id)
        assert visible_tokens == ["local-owner-token"]
        assert require_admin(resolved) is resolved

    async with session_scope() as session:
        other = await session.get(User, other_id)
    assert other is not None
    with pytest.raises(HTTPException) as denied:
        require_admin(other)
    assert denied.value.status_code == 403


async def test_authenticated_mode_rejects_missing_and_invalid_credentials(
    identity_database: str,
) -> None:
    app = _authenticated_app(identity_database)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://hireex.ai") as client:
        missing = await client.get("/api/account")
        assert missing.status_code == 401
        assert missing.headers["www-authenticate"] == "Bearer"
        assert "id" not in missing.json()

        for credential in (
            "Bearer synthetic-token",
            "Bearer " + "a" * 64,
            "Bearer " + str(uuid4()),
            f"Bearer {AUTH_SECRET}",
            "Basic dXNlcjpwYXNzd29yZA==",
            "bearer anything",
        ):
            rejected = await client.get("/api/account", headers={"authorization": credential})
            assert rejected.status_code == 401, credential
            assert "id" not in rejected.json()

    async with session_scope() as session:
        anonymous_rows = await session.scalar(select(func.count()).select_from(User))
    assert anonymous_rows == 0


async def test_database_failure_never_yields_anonymous_owner(
    identity_database: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = _lite_app(identity_database)

    async def unavailable(session: object) -> User:
        raise RuntimeError("database unavailable")

    monkeypatch.setattr("app.auth.get_or_create_owner", unavailable)
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        response = await client.get("/api/account")

    assert response.status_code == 500
    assert "id" not in response.text
    async with session_scope() as session:
        rows = await session.scalar(select(func.count()).select_from(User))
    assert rows == 0
