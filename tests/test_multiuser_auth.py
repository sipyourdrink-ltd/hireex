"""Authenticated sessions: magic links, CSRF, revocation, and invitations."""

from __future__ import annotations

import re
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from app.auth import (
    CSRF_COOKIE,
    CSRF_HEADER,
    SESSION_COOKIE,
    session_verifier,
)
from app.config import Settings
from app.db import close_database, configure_database
from app.main import create_app
from app.routes.admin import router as admin_router
from app.routes.auth import router as auth_router
from test_identity_db import identity_database as identity_database
from test_identity_db import postgres_database as postgres_database

AUTH_SECRET = "multiuser-auth-test-secret-" + "s" * 32
TOKEN_PATTERN = re.compile(r"token=([A-Za-z0-9_-]+)")


class FakeMailer:
    def __init__(self) -> None:
        self.messages: list[dict[str, str]] = []

    async def __call__(self, *, to: str, subject: str, body: str) -> None:
        self.messages.append({"to": to, "subject": subject, "body": body})

    def last_token(self) -> str:
        match = TOKEN_PATTERN.search(self.messages[-1]["body"])
        assert match is not None
        return match.group(1)


@pytest.fixture
async def auth_database(identity_database: str) -> AsyncIterator[str]:
    await close_database()
    configure_database(identity_database, runtime_role="hireex_app")
    try:
        yield identity_database
    finally:
        await close_database()


async def _seed_user(
    url: str,
    *,
    email: str | None = None,
    role: str = "member",
    is_owner: bool = False,
) -> UUID:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.begin() as connection:
            row = (
                await connection.execute(
                    text(
                        "INSERT INTO users (email, role, is_owner) "
                        "VALUES (:email, :role, :is_owner) RETURNING id"
                    ),
                    {"email": email, "role": role, "is_owner": is_owner},
                )
            ).one()
        return row.id
    finally:
        await engine.dispose()


async def _execute(url: str, statement: str, params: dict[str, Any] | None = None) -> None:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.begin() as connection:
            await connection.execute(text(statement), params or {})
    finally:
        await engine.dispose()


def _authenticated_app(url: str, data_dir: Path, *, mailer: object | None = None) -> Any:
    app = create_app(
        Settings(
            database_url=url,
            local_single_user=False,
            allow_remote=True,
            allowed_hosts=("hireex.ai",),
            jwt_secret=AUTH_SECRET,
            data_dir=data_dir,
        ),
        require_web=False,
        data_dir=data_dir,
        verifier=session_verifier,
    )
    app.state.mailer = mailer
    app.include_router(auth_router)
    app.include_router(admin_router)
    return app


def _local_app(url: str, data_dir: Path) -> Any:
    app = create_app(
        Settings(database_url=url, data_dir=data_dir), require_web=False, data_dir=data_dir
    )
    app.include_router(auth_router)
    return app


def _client(app: Any) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="https://hireex.ai",
    )


def _csrf(client: httpx.AsyncClient) -> dict[str, str]:
    return {CSRF_HEADER: client.cookies.get(CSRF_COOKIE)}


async def _login(client: httpx.AsyncClient, mailer: FakeMailer, email: str) -> httpx.Response:
    request = await client.post("/api/auth/magic-link/request", json={"email": email})
    assert request.status_code == 202, request.text
    consumed = await client.post(
        "/api/auth/magic-link/consume", json={"token": mailer.last_token()}
    )
    assert consumed.status_code == 200, consumed.text
    return consumed


async def _owner_client(
    url: str, data_dir: Path, mailer: FakeMailer, email: str
) -> httpx.AsyncClient:
    client = _client(_authenticated_app(url, data_dir, mailer=mailer))
    await _login(client, mailer, email)
    return client


def _assert_secure_cookies(response: httpx.Response) -> None:
    cookies = response.headers.get_list("set-cookie")
    session = next(line for line in cookies if line.startswith(f"{SESSION_COOKIE}="))
    csrf = next(line for line in cookies if line.startswith(f"{CSRF_COOKIE}="))
    assert "Secure" in session and "HttpOnly" in session and "SameSite=lax" in session
    assert "Path=/" in session
    assert "Secure" in csrf and "SameSite=lax" in csrf
    assert "HttpOnly" not in csrf


async def test_magic_link_session_csrf_and_tenant_isolation(
    auth_database: str, tmp_path: Path
) -> None:
    url = auth_database
    data_dir = tmp_path / "data"
    await _seed_user(url, email="owner@example.test", is_owner=True)
    member_id = await _seed_user(url, email="member@example.test")
    mailer = FakeMailer()
    app = _authenticated_app(url, data_dir, mailer=mailer)

    async with _client(app) as client:
        unknown = await client.post(
            "/api/auth/magic-link/request", json={"email": "nobody@example.test"}
        )
        assert unknown.status_code == 202
        assert mailer.messages == []

        request = await client.post(
            "/api/auth/magic-link/request", json={"email": "member@example.test"}
        )
        assert request.status_code == 202
        assert len(mailer.messages) == 1
        assert "member@example.test" in mailer.messages[0]["to"]
        token = mailer.last_token()
        assert token not in request.text

        rejected = await client.post("/api/auth/magic-link/consume", json={"token": "x" * 32})
        assert rejected.status_code == 401

        consumed = await client.post("/api/auth/magic-link/consume", json={"token": token})
        assert consumed.status_code == 200, consumed.text
        assert UUID(consumed.json()["id"]) == member_id
        assert consumed.json()["role"] == "member"
        _assert_secure_cookies(consumed)

        reused = await client.post("/api/auth/magic-link/consume", json={"token": token})
        assert reused.status_code == 401

        account = await client.get("/api/account")
        assert account.status_code == 200
        assert UUID(account.json()["id"]) == member_id

        blocked = await client.post("/api/auth/logout")
        assert blocked.status_code == 403
        wrong = await client.post(
            "/api/auth/logout", headers={CSRF_HEADER: "not-the-cookie"}
        )
        assert wrong.status_code == 403

        allowed = await client.post("/api/auth/logout", headers=_csrf(client))
        assert allowed.status_code == 200
        signed_out = await client.get("/api/account")
        assert signed_out.status_code == 401

    # A member can never reach the admin surface, even with a valid session.
    async with _client(_authenticated_app(url, data_dir, mailer=mailer)) as member:
        await _login(member, mailer, "member@example.test")
        assert (await member.get("/api/admin/users")).status_code == 403


async def test_missing_mailer_and_local_mode_are_explicit(
    auth_database: str, tmp_path: Path
) -> None:
    url = auth_database
    await _seed_user(url, email="owner@example.test", is_owner=True)
    app = _authenticated_app(url, tmp_path / "data")
    async with _client(app) as client:
        response = await client.post(
            "/api/auth/magic-link/request", json={"email": "owner@example.test"}
        )
        assert response.status_code == 503
        assert response.json()["detail"] == "email delivery is not configured"

    local = _local_app(url, tmp_path / "local")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=local), base_url="http://localhost"
    ) as client:
        response = await client.post(
            "/api/auth/magic-link/request", json={"email": "owner@example.test"}
        )
        assert response.status_code == 409
        assert (await client.post("/api/auth/logout")).status_code == 409


async def test_expired_and_revoked_sessions_are_rejected(
    auth_database: str, tmp_path: Path
) -> None:
    url = auth_database
    mailer = FakeMailer()
    user_id = await _seed_user(url, email="member@example.test")
    app = _authenticated_app(url, tmp_path / "data", mailer=mailer)

    async with _client(app) as client:
        await _login(client, mailer, "member@example.test")
        assert (await client.get("/api/account")).status_code == 200

        await _execute(
            url,
            "UPDATE user_sessions SET revoked_at = now() WHERE user_id = :user_id",
            {"user_id": user_id},
        )
        assert (await client.get("/api/account")).status_code == 401

    async with _client(app) as client:
        await _login(client, mailer, "member@example.test")
        assert (await client.get("/api/account")).status_code == 200
        await _execute(
            url,
            "UPDATE user_sessions SET expires_at = now() - interval '1 second' "
            "WHERE user_id = :user_id",
            {"user_id": user_id},
        )
        assert (await client.get("/api/account")).status_code == 401

    # A deactivated account's live session stops resolving.
    async with _client(app) as client:
        await _login(client, mailer, "member@example.test")
        await _execute(
            url,
            "UPDATE users SET status = 'deactivated', deactivated_at = now() "
            "WHERE id = :user_id",
            {"user_id": user_id},
        )
        assert (await client.get("/api/account")).status_code == 401


async def test_invitation_creates_scoped_account_once(
    auth_database: str, tmp_path: Path
) -> None:
    url = auth_database
    data_dir = tmp_path / "data"
    mailer = FakeMailer()
    await _seed_user(url, email="owner@example.test", is_owner=True)
    owner = await _owner_client(url, data_dir, mailer, "owner@example.test")

    early = datetime.now(UTC)
    try:
        created = await owner.post(
            "/api/admin/invitations",
            json={"email": "invited@example.test", "role": "admin"},
            headers=_csrf(owner),
        )
        assert created.status_code == 200, created.text
        payload = created.json()
        token = payload["token"]
        assert payload["accept_path"] == "/api/auth/invitations/accept"
        assert payload["invitation"]["role"] == "admin"
        assert early - timedelta(seconds=5) <= _parse(payload["invitation"]["expires_at"])

        anonymous = _client(_authenticated_app(url, data_dir, mailer=mailer))
        async with anonymous:
            accepted = await anonymous.post(
                "/api/auth/invitations/accept", json={"token": token}
            )
            assert accepted.status_code == 200, accepted.text
            assert accepted.json()["role"] == "admin"
            _assert_secure_cookies(accepted)
            invited_id = UUID(accepted.json()["id"])
            assert (await anonymous.get("/api/account")).status_code == 200
            reused = await anonymous.post(
                "/api/auth/invitations/accept", json={"token": token}
            )
            assert reused.status_code == 400
            duplicate = await anonymous.post(
                "/api/auth/invitations/accept", json={"token": token}
            )
            assert duplicate.status_code == 400

        listed = await owner.get("/api/admin/users", params={"search": "invited@"})
        assert listed.status_code == 200
        items = listed.json()["items"]
        assert [UUID(item["id"]) for item in items] == [invited_id]
        assert items[0]["role"] == "admin"

        # An invited member (not admin) may not invite anyone.
        member_invite = await owner.post(
            "/api/admin/invitations",
            json={"email": "plain@example.test", "role": "member"},
            headers=_csrf(owner),
        )
        member_token = member_invite.json()["token"]
    finally:
        await owner.aclose()
    async with _client(_authenticated_app(url, data_dir, mailer=mailer)) as member:
        accepted = await member.post(
            "/api/auth/invitations/accept", json={"token": member_token}
        )
        assert accepted.status_code == 200
        refused = await member.post(
            "/api/admin/invitations",
            json={"email": "other@example.test", "role": "member"},
            headers=_csrf(member),
        )
        assert refused.status_code == 403


async def test_expired_invitation_is_rejected(auth_database: str, tmp_path: Path) -> None:
    url = auth_database
    data_dir = tmp_path / "data"
    mailer = FakeMailer()
    await _seed_user(url, email="owner@example.test", is_owner=True)
    owner = await _owner_client(url, data_dir, mailer, "owner@example.test")
    try:
        created = await owner.post(
            "/api/admin/invitations",
            json={"email": "late@example.test", "role": "member"},
            headers=_csrf(owner),
        )
        token = created.json()["token"]
    finally:
        await owner.aclose()
    await _execute(
        url,
        "UPDATE invitations SET expires_at = now() - interval '1 minute' "
        "WHERE email = 'late@example.test'",
    )
    async with _client(_authenticated_app(url, data_dir, mailer=mailer)) as client:
        response = await client.post("/api/auth/invitations/accept", json={"token": token})
        assert response.status_code == 400


def _parse(value: str) -> datetime:
    return datetime.fromisoformat(value)
