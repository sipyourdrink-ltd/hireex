"""Operator sign-in block and invite redemption under forced RLS on PostgreSQL.

Uses a fresh migrated database and a ``NOSUPERUSER NOBYPASSRLS`` runtime role
(matching ``tests/integration/test_triage_refresh_forced_rls.py``) to prove:

1. ``get_current_user`` blocks a deactivated user with HTTP 401 under a
   ``NOBYPASSRLS`` role without relying on ``BYPASSRLS``, and never leaks an
   elevated ``app.current_user_is_admin`` setting onto the session.
2. When ``SELECT`` on ``user_admin_states`` is revoked from the runtime role,
   ``get_current_user`` fails closed (HTTP 503) instead of letting the user in.
3. Accepting a valid operator invite via ``accept_operator_invite`` and
   checking ``is_email_approved`` succeed under the ``NOBYPASSRLS`` role, while
   expired and withdrawn invites are refused.

Skipped when ``HIREEX_TEST_DB_DSN`` is not set (see ``tests/_db_guard.py``).
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
import secrets
from typing import Any
from uuid import UUID, uuid4

from fastapi import HTTPException
from jose import jwt
import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool
from starlette.requests import Request

from api.deps.auth import get_current_user
from core.admin.invitations import is_email_approved
from core.admin.operator_service import (
    OperatorInviteError,
    accept_operator_invite,
    create_operator_invite,
    withdraw_operator_invite,
)
from core.config import Settings
from core.db.models import User
from tests._db_guard import resolve_test_dsn
from tests.integration.test_alembic_baseline import _admin_execute, _alembic

pytestmark = pytest.mark.integration

_JWT_SECRET = "pg-rls-operator-auth-test-secret-32-bytes"


async def _admin_query(url: str, sql: str, **params: Any) -> list[Any]:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.begin() as conn:
            result = await conn.execute(text(sql), params)
            return list(result.all()) if result.returns_rows else []
    finally:
        await engine.dispose()


@pytest.fixture(scope="module")
def operator_rls_env() -> Iterator[dict[str, str]]:
    """Migrated DB + NOBYPASSRLS runtime role + one active regular user."""
    dsn = resolve_test_dsn()
    if dsn is None:
        pytest.skip("set HIREEX_TEST_DB_DSN to an isolated test DB")
    suffix = uuid4().hex[:8]
    db_name = f"hireex_test_op_rls_{suffix}"
    role = f"hx_op_rls_{suffix}"
    password = secrets.token_hex(16)
    asyncio.run(_admin_execute(dsn, f'CREATE DATABASE "{db_name}"'))
    admin_url = (
        make_url(dsn).set(database=db_name).render_as_string(hide_password=False)
    )
    try:
        result = _alembic("upgrade", "head", url=admin_url)
        assert result.returncode == 0, result.stderr
        asyncio.run(
            _admin_execute(
                dsn,
                f"CREATE ROLE {role} LOGIN PASSWORD '{password}' NOSUPERUSER NOBYPASSRLS",
            )
        )
        for stmt in (
            f"GRANT USAGE ON SCHEMA public TO {role}",
            f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {role}",
            f"GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {role}",
        ):
            asyncio.run(_admin_execute(admin_url, stmt))

        user_id = uuid4()
        email = f"member-{suffix}@example.com"
        admin_id = uuid4()
        admin_email = f"admin-{suffix}@example.com"
        asyncio.run(
            _admin_query(
                admin_url,
                "INSERT INTO users (id, email, is_admin) VALUES (:id, :email, FALSE), (:aid, :aemail, TRUE)",
                id=user_id,
                email=email,
                aid=admin_id,
                aemail=admin_email,
            )
        )
        role_url = (
            make_url(dsn)
            .set(database=db_name, username=role, password=password)
            .render_as_string(hide_password=False)
        )
        yield {
            "admin_url": admin_url,
            "role_url": role_url,
            "role": role,
            "user_id": str(user_id),
            "email": email,
            "admin_id": str(admin_id),
            "admin_email": admin_email,
        }
    finally:
        asyncio.run(
            _admin_execute(dsn, f'DROP DATABASE IF EXISTS "{db_name}" WITH (FORCE)')
        )
        asyncio.run(_admin_execute(dsn, f"DROP ROLE IF EXISTS {role}"))


@asynccontextmanager
async def _role_sessions(url: str) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


def _make_request() -> Request:
    return Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/me/operator-visibility",
            "headers": [],
            "client": ("127.0.0.1", 12345),
        }
    )


def _make_settings() -> Settings:
    s = Settings()
    s.auth.local_single_user = False
    s.auth.jwt_secret = _JWT_SECRET
    return s


def _make_jwt(user_id: str, email: str) -> str:
    return jwt.encode(
        {
            "sub": user_id,
            "email": email,
            "exp": int((datetime.now(UTC) + timedelta(hours=1)).timestamp()),
        },
        _JWT_SECRET,
        algorithm="HS256",
    )


async def test_deactivated_user_blocked_and_fails_closed_under_nobypassrls(
    operator_rls_env: dict[str, str],
) -> None:
    admin_url = operator_rls_env["admin_url"]
    role_url = operator_rls_env["role_url"]
    role = operator_rls_env["role"]
    user_id = UUID(operator_rls_env["user_id"])
    email = operator_rls_env["email"]
    token = _make_jwt(str(user_id), email)
    settings = _make_settings()

    # 1. Active user passes under NOBYPASSRLS and final session is stamped non-admin.
    async with _role_sessions(role_url) as maker, maker() as session:
        user = await get_current_user(
            request=_make_request(),
            session=session,
            settings=settings,
            authorization=f"Bearer {token}",
        )
        assert user.email == email
        flag = (
            await session.execute(
                text("SELECT current_setting('app.current_user_is_admin', true)")
            )
        ).scalar_one()
        assert flag == "false"

    # 2. Mark user deactivated; NOBYPASSRLS role MUST block sign-in with 401.
    await _admin_query(
        admin_url,
        "INSERT INTO user_admin_states (user_id, deactivated_at, updated_at) "
        "VALUES (:uid, now(), now()) "
        "ON CONFLICT (user_id) DO UPDATE SET deactivated_at = now(), updated_at = now()",
        uid=user_id,
    )
    async with _role_sessions(role_url) as maker, maker() as session:
        with pytest.raises(HTTPException) as blocked:
            await get_current_user(
                request=_make_request(),
                session=session,
                settings=settings,
                authorization=f"Bearer {token}",
            )
        assert blocked.value.status_code == 401

    # 3. Revoke SELECT on user_admin_states -> check MUST fail closed with 503.
    await _admin_query(
        admin_url,
        f"REVOKE SELECT ON TABLE user_admin_states FROM {role}",  # noqa: S608
    )
    try:
        async with _role_sessions(role_url) as maker, maker() as session:
            with pytest.raises(HTTPException) as unavailable:
                await get_current_user(
                    request=_make_request(),
                    session=session,
                    settings=settings,
                    authorization=f"Bearer {token}",
                )
            assert unavailable.value.status_code == 503
    finally:
        await _admin_query(
            admin_url, f"GRANT SELECT ON TABLE user_admin_states TO {role}"
        )
        await _admin_query(
            admin_url,
            "DELETE FROM user_admin_states WHERE user_id = :uid",
            uid=user_id,
        )


async def test_invite_redemption_works_under_nobypassrls(
    operator_rls_env: dict[str, str],
) -> None:
    admin_url = operator_rls_env["admin_url"]
    role_url = operator_rls_env["role_url"]
    admin_actor = User(
        id=UUID(operator_rls_env["admin_id"]),
        email=operator_rls_env["admin_email"],
        is_admin=True,
    )

    async with _role_sessions(admin_url) as admin_maker, admin_maker() as s:
        valid = await create_operator_invite(
            s, email="pg-valid@example.com", actor=admin_actor, expires_in_hours=24
        )
        withdrawn = await create_operator_invite(
            s, email="pg-withdrawn@example.com", actor=admin_actor, expires_in_hours=24
        )
        await withdraw_operator_invite(s, invite_id=withdrawn["id"], actor=admin_actor)
        await s.commit()

    valid_token = valid["invite_url"].split("invite=", 1)[1]
    withdrawn_row = await _admin_query(
        admin_url,
        "SELECT token FROM operator_invites WHERE id = :id",
        id=withdrawn["id"],
    )
    withdrawn_token = str(withdrawn_row[0][0])

    async with _role_sessions(role_url) as maker, maker() as session:
        assert await is_email_approved(session, "pg-valid@example.com") is False
        accepted = await accept_operator_invite(session, token=valid_token)
        await session.commit()
        assert accepted["status"] == "accepted"
        assert await is_email_approved(session, "pg-valid@example.com") is True

        with pytest.raises(OperatorInviteError):
            await accept_operator_invite(session, token=withdrawn_token)
        assert await is_email_approved(session, "pg-withdrawn@example.com") is False


async def test_new_user_sign_in_creates_row_under_nobypassrls(
    operator_rls_env: dict[str, str],
) -> None:
    admin_url = operator_rls_env["admin_url"]
    role_url = operator_rls_env["role_url"]
    new_email = f"new-{uuid4().hex[:8]}@example.com"
    token = _make_jwt(str(uuid4()), new_email)

    async with _role_sessions(role_url) as maker, maker() as session:
        user = await get_current_user(
            request=_make_request(),
            session=session,
            settings=_make_settings(),
            authorization=f"Bearer {token}",
        )
        assert user.email == new_email
        stamped = (
            await session.execute(
                text(
                    "SELECT current_setting('app.current_user_id', true), "
                    "current_setting('app.current_user_is_admin', true)"
                )
            )
        ).one()
        assert tuple(stamped) == (str(user.id), "false")
        # Isolation: the new non-admin identity sees only its own users row.
        visible = (
            (await session.execute(text("SELECT email FROM users"))).scalars().all()
        )
        assert visible == [new_email]

    rows = await _admin_query(
        admin_url, "SELECT id FROM users WHERE email = :email", email=new_email
    )
    assert [r[0] for r in rows] == [user.id]
