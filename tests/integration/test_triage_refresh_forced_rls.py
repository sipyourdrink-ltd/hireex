"""``POST /triage/refresh`` under forced row-level security on PostgreSQL.

The discovery tables use ``FORCE ROW LEVEL SECURITY``. Here the API talks
to a fresh migrated database as a role with the runtime role's grants but
without ``BYPASSRLS``, so every write to those tables must carry the
caller's RLS context (``app.current_user_id``). Before the fix the route
enqueued the attempt on a new session that had none, and the insert was
rejected.

Skipped when ``HIREEX_TEST_DB_DSN`` is not set (see ``tests/_db_guard.py``).
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
import secrets
from typing import Annotated, Any
from uuid import UUID, uuid4

from fastapi import Depends
import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from api.dependencies import get_db
from api.deps.auth import get_current_user
from api.main import app
from core.db.models import User
from core.db.rls import set_session_user
from core.discovery.dispatch import DiscoveryQueueError, dispatch_async
from tests._db_guard import resolve_test_dsn
from tests.integration.test_alembic_baseline import _admin_execute, _alembic

pytestmark = pytest.mark.integration


async def _admin_query(url: str, sql: str, **params: Any) -> list[Any]:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.begin() as conn:
            result = await conn.execute(text(sql), params)
            return list(result.all()) if result.returns_rows else []
    finally:
        await engine.dispose()


@pytest.fixture(scope="module")
def forced_rls_env() -> Iterator[dict[str, str]]:
    """Migrated database, a NOBYPASSRLS role with the runtime grants, one user."""
    dsn = resolve_test_dsn()
    if dsn is None:
        pytest.skip("set HIREEX_TEST_DB_DSN to an isolated test DB")
    suffix = uuid4().hex[:8]
    db_name = f"hireex_test_rls_{suffix}"
    role = f"hx_rls_probe_{suffix}"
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
        asyncio.run(
            _admin_query(
                admin_url,
                "INSERT INTO users (id, email) VALUES (:id, :email)",
                id=user_id,
                email=f"rls-probe-{suffix}@example.com",
            )
        )
        role_url = (
            make_url(dsn)
            .set(database=db_name, username=role, password=password)
            .render_as_string(hide_password=False)
        )
        yield {"admin_url": admin_url, "role_url": role_url, "user_id": str(user_id)}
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


async def _attempts(admin_url: str, user_id: str) -> list[Any]:
    return await _admin_query(
        admin_url,
        "SELECT id, trigger_kind FROM discovery_attempts WHERE user_id = :uid",
        uid=UUID(user_id),
    )


async def test_tables_force_rls_for_the_probe_role(
    forced_rls_env: dict[str, str],
) -> None:
    """Control: without an RLS context the probe role cannot enqueue."""
    rows = await _admin_query(
        forced_rls_env["admin_url"],
        "SELECT relforcerowsecurity FROM pg_class WHERE relname = 'discovery_attempts'",
    )
    assert rows == [(True,)]
    async with _role_sessions(forced_rls_env["role_url"]) as maker, maker() as session:
        with pytest.raises(DiscoveryQueueError, match="row-level security"):
            await dispatch_async(
                "agent_tick",
                forced_rls_env["user_id"],
                session=session,
            )


async def test_dispatch_on_its_own_session_stamps_the_caller(
    forced_rls_env: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``dispatch_async`` without a session sets the RLS context itself."""
    async with _role_sessions(forced_rls_env["role_url"]) as maker:

        @asynccontextmanager
        async def _get_session() -> AsyncIterator[AsyncSession]:
            async with maker() as s:
                yield s

        monkeypatch.setattr("core.discovery.dispatch.get_session", _get_session)
        before = await _attempts(forced_rls_env["admin_url"], forced_rls_env["user_id"])
        run_id = await dispatch_async("agent_tick", forced_rls_env["user_id"])
        after = await _attempts(forced_rls_env["admin_url"], forced_rls_env["user_id"])
    assert len(after) == len(before) + 1
    assert UUID(run_id) in {row[0] for row in after}


async def test_triage_refresh_enqueues_under_forced_rls(
    forced_rls_env: dict[str, str],
) -> None:
    """The route writes the attempt through the caller's RLS-stamped session."""
    uid = UUID(forced_rls_env["user_id"])
    async with _role_sessions(forced_rls_env["role_url"]) as maker:

        async def _db() -> AsyncIterator[AsyncSession]:
            async with maker() as session:
                yield session

        async def _caller(session: Annotated[AsyncSession, Depends(get_db)]) -> User:
            # Mirrors get_current_user: stamp the request session.
            await set_session_user(session, uid, is_admin=False)
            return User(
                id=uid, email="rls-probe@example.com", plan="pro", is_admin=False
            )

        app.dependency_overrides[get_db] = _db
        app.dependency_overrides[get_current_user] = _caller
        try:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://test",
            ) as client:
                resp = await client.post("/triage/refresh")
        finally:
            app.dependency_overrides.pop(get_db, None)
            app.dependency_overrides.pop(get_current_user, None)

    assert resp.status_code == 202, resp.text
    run_id = UUID(resp.json()["run_id"])
    rows = await _attempts(forced_rls_env["admin_url"], forced_rls_env["user_id"])
    assert (run_id, "triage_refresh") in {(row[0], row[1]) for row in rows}
