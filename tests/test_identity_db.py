from __future__ import annotations

import asyncio
import atexit
import os
import secrets
import shutil
import subprocess
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from app.db import (
    close_database,
    configure_database,
    session_scope,
    set_current_user,
    upgrade_head,
)
from app.tables.identity import (
    User,
    UserSession,
    find_active_session,
    get_or_create_owner,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
POSTGRES_IMAGE = "postgres:17-bookworm"
POSTGRES_PORT_BINDING = "127.0.0.1:55433:5432"
TEST_DATABASE = "hireex_identity_test"
APP_ROLE = "hireex_app"


def _docker(*arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["docker", *arguments],
        capture_output=True,
        text=True,
        check=False,
    )


def _remove_container(name: str) -> None:
    _docker("rm", "-f", name)


def _ensure_image() -> None:
    if _docker("image", "inspect", POSTGRES_IMAGE).returncode != 0:
        pulled = _docker("pull", POSTGRES_IMAGE)
        if pulled.returncode != 0:
            pytest.fail(f"could not pull {POSTGRES_IMAGE}: {pulled.stderr.strip()}")


def _wait_ready(name: str) -> None:
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        ready = _docker(
            "exec",
            name,
            "pg_isready",
            "-U",
            "postgres",
            "-d",
            TEST_DATABASE,
        )
        if ready.returncode == 0:
            return
        time.sleep(0.5)
    pytest.fail(f"PostgreSQL container {name} did not accept connections in time")


@pytest.fixture(scope="session")
def postgres_database() -> Iterator[str]:
    provided = os.environ.get("HIREEX_TEST_DATABASE_URL")
    if provided:
        yield provided
        return

    if shutil.which("docker") is None:
        pytest.fail("docker is required to run the PostgreSQL identity tests")

    _ensure_image()
    name = f"hireex-identity-pg17-{uuid4().hex[:10]}"
    password = secrets.token_urlsafe(24)
    started = _docker(
        "run",
        "-d",
        "--rm",
        "--name",
        name,
        "-e",
        f"POSTGRES_PASSWORD={password}",
        "-e",
        f"POSTGRES_DB={TEST_DATABASE}",
        "-p",
        POSTGRES_PORT_BINDING,
        POSTGRES_IMAGE,
    )
    if started.returncode != 0:
        pytest.fail(f"could not start disposable PostgreSQL: {started.stderr.strip()}")

    atexit.register(_remove_container, name)
    try:
        _wait_ready(name)
        yield (f"postgresql+asyncpg://postgres:{password}@127.0.0.1:55433/{TEST_DATABASE}")
    finally:
        _remove_container(name)
        atexit.unregister(_remove_container)


async def _reset_schema(url: str) -> None:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.begin() as connection:
            await connection.execute(text("DROP SCHEMA IF EXISTS public CASCADE"))
            await connection.execute(text("CREATE SCHEMA public"))
    finally:
        await engine.dispose()


async def _grant_app_role(url: str) -> None:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.begin() as connection:
            await connection.execute(
                text(
                    f"""
                    DO $$
                    BEGIN
                        IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{APP_ROLE}') THEN
                            CREATE ROLE {APP_ROLE} NOLOGIN;
                        END IF;
                    END
                    $$;
                    """
                )
            )
            await connection.execute(text(f"GRANT USAGE ON SCHEMA public TO {APP_ROLE}"))
            await connection.execute(
                text(f"GRANT SELECT, INSERT, UPDATE, DELETE ON users, user_sessions TO {APP_ROLE}")
            )
    finally:
        await engine.dispose()


async def _prepare_database(url: str) -> None:
    await _reset_schema(url)
    await upgrade_head(url)
    await _grant_app_role(url)


@pytest.fixture
async def identity_database(postgres_database: str) -> AsyncIterator[str]:
    await _prepare_database(postgres_database)
    configure_database(postgres_database)
    try:
        yield postgres_database
    finally:
        await close_database()


@asynccontextmanager
async def _app_session(url: str, user_id: UUID) -> AsyncIterator[AsyncSession]:
    """Session that impersonates the non-superuser application role under RLS."""

    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with AsyncSession(engine) as session, session.begin():
            await session.execute(text(f"SET LOCAL ROLE {APP_ROLE}"))
            await set_current_user(session, user_id)
            yield session
    finally:
        await engine.dispose()


async def _create_user() -> UUID:
    async with session_scope() as session:
        user = User()
        session.add(user)
        await session.flush()
        return user.id


def _downgrade_to_base(url: str) -> None:
    config = Config(str(PROJECT_ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(PROJECT_ROOT / "migrations"))
    config.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    command.downgrade(config, "base")


async def test_owner_creation_is_concurrent_and_scoped(identity_database: str) -> None:
    url = identity_database
    barrier = asyncio.Barrier(2)

    async def create_owner() -> UUID:
        async with session_scope() as session:
            await barrier.wait()
            owner = await get_or_create_owner(session)
            return owner.id

    first_id, second_id = await asyncio.gather(create_owner(), create_owner())
    assert first_id == second_id

    async with session_scope() as session:
        owners = (await session.execute(select(User).where(User.is_owner.is_(True)))).scalars()
        assert len(owners.all()) == 1
    owner_id = first_id

    other_id = await _create_user()
    assert other_id != owner_id
    expires_at = datetime.now(UTC) + timedelta(hours=1)

    async with _app_session(url, owner_id) as session:
        session.add(UserSession(user_id=owner_id, token_hash="owner-token", expires_at=expires_at))

    async with _app_session(url, other_id) as session:
        session.add(UserSession(user_id=other_id, token_hash="other-token", expires_at=expires_at))

    async with _app_session(url, owner_id) as session:
        visible = (await session.execute(select(UserSession))).scalars().all()
        assert [row.token_hash for row in visible] == ["owner-token"]
        other_rows = await session.scalar(
            select(func.count()).select_from(UserSession).where(UserSession.user_id == other_id)
        )
        assert other_rows == 0

    async with _app_session(url, other_id) as session:
        visible = (await session.execute(select(UserSession))).scalars().all()
        assert [row.token_hash for row in visible] == ["other-token"]

    with pytest.raises(DBAPIError):
        async with _app_session(url, owner_id) as session:
            session.add(
                UserSession(
                    user_id=other_id,
                    token_hash="forbidden-token",
                    expires_at=expires_at,
                )
            )

    async with _app_session(url, owner_id) as session:
        active = await find_active_session(session, "owner-token")
        assert active is not None
        assert active.is_active()
        await session.execute(
            update(UserSession)
            .where(UserSession.token_hash == "owner-token")
            .values(revoked_at=datetime.now(UTC))
        )

    async with _app_session(url, owner_id) as session:
        assert await find_active_session(session, "owner-token") is None
        assert await find_active_session(session, "other-token") is None


async def test_expired_session_cannot_authenticate(identity_database: str) -> None:
    url = identity_database
    async with session_scope() as session:
        owner = await get_or_create_owner(session)
        owner_id = owner.id
        session.add(
            UserSession(
                user_id=owner_id,
                token_hash="expired-token",
                expires_at=datetime.now(UTC) - timedelta(seconds=1),
            )
        )

    async with _app_session(url, owner_id) as session:
        assert await find_active_session(session, "expired-token") is None


async def test_identity_timestamps_are_utc(identity_database: str) -> None:
    before = datetime.now(UTC)
    expires_at = before + timedelta(hours=2)

    async with session_scope() as session:
        owner = await get_or_create_owner(session)
        owner_id = owner.id
        session.add(UserSession(user_id=owner_id, token_hash="utc-token", expires_at=expires_at))

    async with session_scope() as session:
        stored_owner = await session.get(User, owner_id)
        stored_session = await session.scalar(
            select(UserSession).where(UserSession.token_hash == "utc-token")
        )

    assert stored_owner is not None
    assert stored_session is not None
    after = datetime.now(UTC)

    assert stored_owner.created_at.utcoffset() == timedelta(0)
    assert before - timedelta(seconds=5) <= stored_owner.created_at <= after
    assert stored_session.created_at.utcoffset() == timedelta(0)
    assert before - timedelta(seconds=5) <= stored_session.created_at <= after
    assert stored_session.expires_at.utcoffset() == timedelta(0)
    assert stored_session.expires_at == expires_at


async def test_migration_downgrade_and_upgrade_cycle(identity_database: str) -> None:
    url = identity_database

    async def describe_schema() -> tuple[set[str], dict[str, tuple[bool, bool]], set[str]]:
        engine = create_async_engine(url, poolclass=NullPool)
        try:
            async with engine.connect() as connection:
                tables = set(
                    (
                        await connection.execute(
                            text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
                        )
                    ).scalars()
                )
                rls_rows = (
                    await connection.execute(
                        text(
                            "SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity "
                            "FROM pg_class AS c "
                            "JOIN pg_namespace AS n ON n.oid = c.relnamespace "
                            "WHERE n.nspname = 'public' "
                            "AND c.relname IN ('users', 'user_sessions')"
                        )
                    )
                ).all()
                policies = set(
                    (
                        await connection.execute(
                            text("SELECT policyname FROM pg_policies WHERE schemaname = 'public'")
                        )
                    ).scalars()
                )
        finally:
            await engine.dispose()
        return tables, {row[0]: (row[1], row[2]) for row in rls_rows}, policies

    tables, rls, policies = await describe_schema()
    assert {"users", "user_sessions"} <= tables
    assert rls == {"users": (True, True), "user_sessions": (True, True)}
    assert {"users_self_or_owner", "user_sessions_self"} <= policies

    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            column_types = dict(
                (
                    await connection.execute(
                        text(
                            "SELECT column_name, data_type FROM information_schema.columns "
                            "WHERE table_schema = 'public' AND table_name = 'user_sessions' "
                            "AND column_name IN ('created_at', 'expires_at', 'revoked_at')"
                        )
                    )
                ).all()
            )
    finally:
        await engine.dispose()
    assert column_types == {
        "created_at": "timestamp with time zone",
        "expires_at": "timestamp with time zone",
        "revoked_at": "timestamp with time zone",
    }

    await asyncio.to_thread(_downgrade_to_base, url)
    tables, rls, policies = await describe_schema()
    assert "users" not in tables
    assert "user_sessions" not in tables
    assert rls == {}
    assert policies == set()

    await upgrade_head(url)
    tables, rls, policies = await describe_schema()
    assert {"users", "user_sessions"} <= tables
    assert rls == {"users": (True, True), "user_sessions": (True, True)}
