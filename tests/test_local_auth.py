from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import Depends, HTTPException
from sqlalchemy import func, select, text
from sqlalchemy.engine import make_url
from starlette.requests import Request

from app.auth import CredentialVerifier, current_user, require_admin
from app.config import Settings
from app.db import session_scope
from app.main import create_app
from app.tables.identity import User, UserSession
from test_boot import OutboundGuard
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


def _authenticated_app(database_url: str, data_dir: Path) -> object:
    return create_app(
        Settings(
            database_url=database_url,
            local_single_user=False,
            allow_remote=True,
            allowed_hosts=("hireex.ai",),
            jwt_secret=AUTH_SECRET,
            data_dir=data_dir,
        ),
        require_web=False,
    )


def test_create_app_rejects_non_callable_credential_verifier() -> None:
    with pytest.raises(TypeError, match="credential verifier must be callable"):
        create_app(Settings(), require_web=False, verifier=object())


def test_create_app_installs_an_explicit_credential_verifier() -> None:
    async def verifier(request: Request, session: object) -> None:
        return None

    app = create_app(Settings(), require_web=False, verifier=verifier)
    assert app.state.credential_verifier is verifier


def test_auth_contract_documents_rls_and_lifetime() -> None:
    verifier_doc = " ".join((CredentialVerifier.__doc__ or "").lower().split())
    assert "task 42" in verifier_doc
    assert "user_sessions" in verifier_doc
    assert "before any identity is stamped" in verifier_doc

    current_doc = " ".join((current_user.__doc__ or "").lower().split())
    assert "expire_on_commit" in current_doc
    assert "upsert" in current_doc


async def test_local_owner_and_authorization(identity_database: str) -> None:
    app = _lite_app(identity_database)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        concurrent = await asyncio.gather(*(client.get("/api/account") for _ in range(8)))
        for response in concurrent:
            assert response.status_code == 200
            assert response.headers["cache-control"] == "no-store"
        owner_id = UUID(concurrent[0].json()["id"])
        for response in concurrent:
            assert UUID(response.json()["id"]) == owner_id
            assert response.json()["role"] == "owner"

        first = await client.get("/api/account")
        second = await client.get("/api/account")

        assert first.status_code == 200
        assert second.status_code == 200
        assert first.headers["cache-control"] == "no-store"
        assert second.headers["cache-control"] == "no-store"
        assert "set-cookie" not in first.headers
        assert set(first.json()) == ACCOUNT_FIELDS
        assert first.json()["role"] == "owner"
        assert first.json()["auth_mode"] == "local"
        assert UUID(first.json()["id"]) == owner_id
        assert UUID(second.json()["id"]) == owner_id
        created_at = datetime.fromisoformat(first.json()["created_at"])
        assert created_at.utcoffset() == timedelta(0)
        assert set(second.json()) == ACCOUNT_FIELDS
        assert second.json()["created_at"] == first.json()["created_at"]

    async with session_scope() as session:
        owners = (await session.scalars(select(User).where(User.is_owner.is_(True)))).all()
        everyone = await session.scalar(select(func.count()).select_from(User))
    assert len(owners) == 1
    stored_owner = owners[0]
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


async def test_admin_guard_is_injectable(identity_database: str) -> None:
    app = _lite_app(identity_database)

    @app.get("/api/test-admin")
    async def admin_only(user: User = Depends(require_admin)) -> dict[str, str]:
        return {"id": str(user.id)}

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        guarded = await client.get("/api/test-admin")
        account = await client.get("/api/account")
    assert guarded.status_code == 200
    assert account.status_code == 200
    assert guarded.json() == {"id": account.json()["id"]}


async def test_authenticated_mode_rejects_missing_and_invalid_credentials(
    identity_database: str, tmp_path: Path
) -> None:
    app = _authenticated_app(identity_database, tmp_path / "data")
    transport = httpx.ASGITransport(app=app)
    port = make_url(identity_database).port
    assert port is not None
    with OutboundGuard(port) as guard:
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

    assert guard.violations == []
    assert guard.allowed_connects == 0

    async with session_scope() as session:
        anonymous_rows = await session.scalar(select(func.count()).select_from(User))
    assert anonymous_rows == 0


async def test_account_resolves_identity_through_the_dependency(
    identity_database: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.auth as auth_module

    app = _lite_app(identity_database)
    seen: list[str] = []
    original = auth_module.current_user

    async def spy(request: Request, session: object) -> User:
        seen.append("resolved")
        return await original(request, session)

    monkeypatch.setattr(auth_module, "current_user", spy)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        response = await client.get("/api/account")
    assert response.status_code == 200
    assert seen == ["resolved"]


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
