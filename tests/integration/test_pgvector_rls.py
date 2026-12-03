"""MT-919 / MT-910 / MT-915 integration: ``users`` + ``agent_job_postings`` RLS.

Three behavioural guarantees against a live Postgres with the
``2026_05_01_0007`` migration applied:

1. Non-admin sessions see only their own ``users`` row (MT-910).
2. Non-admin sessions see zero ``agent_job_postings`` rows (MT-919).
3. ``app_user_login`` carries ``rolbypassrls = TRUE`` (MT-915).

Skips cleanly when no live Postgres is reachable.
"""

from __future__ import annotations

import asyncio
import os
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from tests.integration.rls_helpers import act_as_app_user


def _dsn() -> str:
    explicit = os.environ.get("HIREEX_TEST_DB_DSN")
    if explicit:
        if "+asyncpg" not in explicit:
            return explicit.replace("postgresql://", "postgresql+asyncpg://", 1)
        return explicit
    url = os.environ.get("HIREEX_DATABASE__URL")
    if url:
        return url if "+asyncpg" in url else url.replace(
            "postgresql://", "postgresql+asyncpg://", 1,
        )
    return "postgresql+asyncpg://postgres:postgres@db:5432/postgres"


def _db_available() -> bool:
    async def _probe() -> bool:
        engine = create_async_engine(_dsn())
        try:
            async with engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
        except Exception:
            return False
        finally:
            await engine.dispose()
        return True

    try:
        return asyncio.get_event_loop().run_until_complete(_probe())
    except RuntimeError:
        return asyncio.run(_probe())


_DB_UP = _db_available()
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not _DB_UP, reason="Postgres not reachable"),
]


@pytest.fixture
async def engine() -> Any:
    eng = create_async_engine(_dsn(), pool_pre_ping=True, poolclass=NullPool)
    yield eng
    await eng.dispose()


async def _rls_enabled(engine: Any, table: str) -> bool:
    async with engine.connect() as conn:
        row = (
            await conn.execute(
                text("SELECT relrowsecurity FROM pg_class WHERE relname = :n"),
                {"n": table},
            )
        ).scalar_one_or_none()
    return bool(row)


@pytest.fixture
async def _users_rls_ready(engine: Any) -> bool:
    if not await _rls_enabled(engine, "users"):
        pytest.skip("RLS not enabled on users — run alembic upgrade head")
    return True


@pytest.fixture
async def _postings_rls_ready(engine: Any) -> bool:
    if not await _rls_enabled(engine, "agent_job_postings"):
        pytest.skip(
            "RLS not enabled on agent_job_postings — run alembic upgrade head",
        )
    return True


async def _stamp(
    session: AsyncSession,
    user_id: UUID | None,
    *,
    is_admin: bool,
) -> None:
    """Apply RLS context to ``session`` (transaction-local), as the app role."""
    await act_as_app_user(session, "users", "agent_job_postings")
    await session.execute(
        text("SELECT set_config('app.current_user_id', :uid, true)"),
        {"uid": "" if user_id is None else str(user_id)},
    )
    await session.execute(
        text("SELECT set_config('app.current_user_is_admin', :flag, true)"),
        {"flag": "true" if is_admin else "false"},
    )


def _maker(engine: Any) -> Any:
    return sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


async def _seed_two_users(engine: Any) -> tuple[UUID, UUID]:
    """Seed two users via the privileged role; returns IDs."""
    user_a = uuid4()
    user_b = uuid4()
    async with engine.begin() as conn:
        for uid, prefix in ((user_a, "a"), (user_b, "b")):
            await conn.execute(
                text(
                    "INSERT INTO users (id, email, plan) "
                    "VALUES (:id, :email, 'free') "
                    "ON CONFLICT (id) DO NOTHING",
                ),
                {
                    "id": str(uid),
                    "email": f"{prefix}-{uid.hex[:8]}@rls-users.invalid",
                },
            )
    return user_a, user_b


# ---- MT-910: users self-row policy --------------------------------------


@pytest.mark.asyncio
async def test_users_non_admin_sees_only_own_row(
    engine: Any,
    _users_rls_ready: bool,
) -> None:
    """A stamped non-admin sees exactly their own ``users`` row."""
    user_a, user_b = await _seed_two_users(engine)
    async with _maker(engine)() as session:
        await _stamp(session, user_a, is_admin=False)
        rows = (
            await session.execute(
                text(
                    "SELECT id FROM users "
                    "WHERE id IN (CAST(:a AS uuid), CAST(:b AS uuid))",
                ),
                {"a": str(user_a), "b": str(user_b)},
            )
        ).all()
    ids = {str(r[0]) for r in rows}
    assert str(user_a) in ids
    assert str(user_b) not in ids, "MT-910: cross-tenant users leak"


@pytest.mark.asyncio
async def test_users_admin_sees_every_row(
    engine: Any,
    _users_rls_ready: bool,
) -> None:
    """Admin context lifts the gate (admin user-management surfaces)."""
    user_a, user_b = await _seed_two_users(engine)
    async with _maker(engine)() as session:
        await _stamp(session, None, is_admin=True)
        rows = (
            await session.execute(
                text(
                    "SELECT id FROM users "
                    "WHERE id IN (CAST(:a AS uuid), CAST(:b AS uuid))",
                ),
                {"a": str(user_a), "b": str(user_b)},
            )
        ).all()
    assert {str(r[0]) for r in rows} == {str(user_a), str(user_b)}


@pytest.mark.asyncio
async def test_users_unstamped_session_sees_nothing(
    engine: Any,
    _users_rls_ready: bool,
) -> None:
    """Unstamped session reads zero rows — fail-closed predicate guard."""
    user_a, _ = await _seed_two_users(engine)
    async with _maker(engine)() as session:
        await _stamp(session, None, is_admin=False)
        rows = (
            await session.execute(
                text("SELECT id FROM users WHERE id = CAST(:a AS uuid)"),
                {"a": str(user_a)},
            )
        ).all()
    assert rows == []


# ---- MT-919: agent_job_postings is admin-only ---------------------------


@pytest.mark.asyncio
async def test_agent_postings_non_admin_sees_nothing(
    engine: Any,
    _postings_rls_ready: bool,
) -> None:
    """Non-admin reads zero rows — pgvector dedup must run as admin."""
    async with _maker(engine)() as session:
        await _stamp(session, uuid4(), is_admin=False)
        rows = (
            await session.execute(
                text("SELECT id FROM agent_job_postings LIMIT 5"),
            )
        ).all()
    assert rows == [], f"MT-919: cross-tenant ingest leak — got {rows!r}"


@pytest.mark.asyncio
async def test_agent_postings_admin_sees_corpus(
    engine: Any,
    _postings_rls_ready: bool,
) -> None:
    """Admin context reads the corpus — dedup contract.

    The seed sets every NOT NULL column (``uuid``, the owning company,
    ``apply_url``) and a ``status`` the check constraint allows.
    """
    marker = uuid4()
    async with engine.begin() as conn:
        company_id = (
            await conn.execute(
                text(
                    "INSERT INTO agent_companies (uuid, domain, name_canonical) "
                    "VALUES (:uuid, :domain, 'rls-marker') RETURNING id",
                ),
                {"uuid": str(uuid4()), "domain": f"rls-{marker.hex[:12]}.invalid"},
            )
        ).scalar_one()
        posting_id = (
            await conn.execute(
                text(
                    "INSERT INTO agent_job_postings (uuid, company_id, "
                    "source_channel, external_id, role_title, apply_url, status) "
                    "VALUES (:uuid, :company_id, 'rls-test', :ext, 'rls-marker', "
                    ":url, 'live') RETURNING id",
                ),
                {
                    "uuid": str(marker),
                    "company_id": company_id,
                    "ext": f"rls-{marker.hex}",
                    "url": f"https://jobs.invalid/{marker.hex}",
                },
            )
        ).scalar_one()
    try:
        async with _maker(engine)() as session:
            await _stamp(session, None, is_admin=True)
            row = (
                await session.execute(
                    text("SELECT id FROM agent_job_postings WHERE id = :id"),
                    {"id": posting_id},
                )
            ).first()
        assert row is not None
        assert int(row[0]) == posting_id
    finally:
        async with engine.begin() as conn:
            await conn.execute(
                text("DELETE FROM agent_job_postings WHERE id = :id"),
                {"id": posting_id},
            )
            await conn.execute(
                text("DELETE FROM agent_companies WHERE id = :id"),
                {"id": company_id},
            )


# ---- MT-915: app_user_login carries BYPASSRLS post-migration ------------


@pytest.mark.asyncio
async def test_app_user_login_has_bypassrls(engine: Any) -> None:
    """``app_user_login`` MUST have ``rolbypassrls = TRUE`` post-MT-915."""
    async with engine.connect() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT rolbypassrls FROM pg_authid "
                    "WHERE rolname = 'app_user_login'",
                ),
            )
        ).scalar_one_or_none()
    if row is None:
        pytest.skip("app_user_login role not pre-created in this test DB")
    assert bool(row) is True, (
        "MT-915: app_user_login lost BYPASSRLS — score worker writes will "
        "abort with 'new row violates row-level security policy'."
    )
