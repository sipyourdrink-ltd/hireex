"""MT-13 — pg advisory lock prevents two scheduler instances from
running the same job concurrently.

The lock primitive is Postgres-specific (``pg_try_advisory_xact_lock``);
the test skips when no Postgres is reachable. When the compose
Postgres is up, asserts:

* one session takes the lock; the other observes ``False`` for the
  same name within the same transaction window.
* releasing the holder's transaction lets the next caller acquire it.

Falls back to skipping with a clear message — the unit suite stays
green even on a laptop without a running Postgres.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
import os

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from core.maintenance.scheduler import pg_advisory_lock


def _async_dsn() -> str | None:
    """Return an async Postgres DSN if one is set; else ``None``."""
    explicit = os.environ.get("HIREEX_TEST_DB_DSN")
    if not explicit:
        return None
    if explicit.startswith("postgresql://"):
        return explicit.replace("postgresql://", "postgresql+asyncpg://", 1)
    return explicit


_DSN = _async_dsn()
pytestmark = pytest.mark.skipif(
    _DSN is None,
    reason="set HIREEX_TEST_DB_DSN to a Postgres test DB to exercise pg_advisory_lock",
)


@pytest.fixture
async def two_sessions() -> AsyncIterator[tuple[AsyncSession, AsyncSession]]:
    """Yield two isolated sessions backed by independent connections."""
    assert _DSN is not None
    engine = create_async_engine(_DSN, pool_pre_ping=True)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as s1, maker() as s2:
        yield (s1, s2)
    await engine.dispose()


async def test_concurrent_replicas_serialise(
    two_sessions: tuple[AsyncSession, AsyncSession],
) -> None:
    """Two replicas attempting the same job — exactly one wins."""
    s1, s2 = two_sessions
    # Begin transactions so xact_lock has a transaction to attach to.
    await s1.execute(text("BEGIN"))
    await s2.execute(text("BEGIN"))

    async with (
        pg_advisory_lock(s1, "retention_sweep") as got1,
        pg_advisory_lock(s2, "retention_sweep") as got2,
    ):
        # Exactly one replica observes ``True``.
        assert got1 ^ got2

    await s1.execute(text("ROLLBACK"))
    await s2.execute(text("ROLLBACK"))


async def test_lock_releases_after_transaction(
    two_sessions: tuple[AsyncSession, AsyncSession],
) -> None:
    """After the holder's transaction ends, the next caller acquires."""
    s1, s2 = two_sessions
    await s1.execute(text("BEGIN"))
    async with pg_advisory_lock(s1, "cap_recycler") as got1:
        assert got1 is True
    await s1.execute(text("ROLLBACK"))

    # Tiny pause so Postgres reports lock release on the second session.
    await asyncio.sleep(0.05)

    await s2.execute(text("BEGIN"))
    async with pg_advisory_lock(s2, "cap_recycler") as got2:
        assert got2 is True
    await s2.execute(text("ROLLBACK"))
