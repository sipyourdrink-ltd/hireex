"""MT-580 — advisory locks must survive engine AUTOCOMMIT (pgbouncer).

Asserts that the ``lock_scope`` helper (and the call sites that wrap
their bodies in it) keep ``pg_advisory_xact_lock`` /
``pg_try_advisory_xact_lock`` and ``SELECT … FOR UPDATE`` atomic when
the engine is configured with ``isolation_level="AUTOCOMMIT"`` — the
pgbouncer transaction-mode pooler shape used in production.

The fixture spins up a real Postgres via ``testcontainers`` so the
behaviour matches prod (sqlite has no advisory-lock primitive). The
tests skip when Docker is unavailable.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    async_sessionmaker,
    create_async_engine,
)

from core.db.engine import lock_scope

try:
    from testcontainers.postgres import PostgresContainer
except Exception:
    PostgresContainer = None  # type: ignore[assignment]

pytestmark = pytest.mark.skipif(
    PostgresContainer is None,
    reason="testcontainers not installed — install dev extras to run",
)


@pytest.fixture(scope="module")
def _postgres_dsn() -> str:
    """Boot a disposable Postgres and return an asyncpg DSN."""
    if PostgresContainer is None:
        pytest.skip("testcontainers unavailable")
    container = PostgresContainer("postgres:16-alpine")
    try:
        container.start()
    except Exception as exc:
        pytest.skip(f"Postgres container failed to start: {exc}")
    try:
        url = container.get_connection_url()
        # ``testcontainers`` returns ``postgresql+psycopg2://...``; we
        # need the asyncpg driver for SQLAlchemy async.
        url = url.replace("postgresql+psycopg2://", "postgresql+asyncpg://")
        url = url.replace("postgresql://", "postgresql+asyncpg://")
        yield url
    finally:
        container.stop()


@pytest.fixture
async def autocommit_engine(_postgres_dsn: str) -> AsyncIterator[AsyncEngine]:
    """Build an engine with ``AUTOCOMMIT`` to mimic the pgbouncer prod shape."""
    engine = create_async_engine(
        _postgres_dsn,
        isolation_level="AUTOCOMMIT",
        # Two pooled connections so two concurrent sessions land on
        # different physical connections (advisory lock is per-conn).
        pool_size=2,
        max_overflow=2,
    )
    yield engine
    await engine.dispose()


async def test_lock_scope_serialises_advisory_lock_under_autocommit(
    autocommit_engine: AsyncEngine,
) -> None:
    """Two coroutines on the same advisory key — one blocks until the other commits.

    Without the ``lock_scope`` wrapper an AUTOCOMMIT engine releases
    the advisory lock immediately after the SELECT, so both coroutines
    would observe ``True``. With ``lock_scope`` the second observer
    sees ``False`` until the holder's ``BEGIN..COMMIT`` block exits.
    """
    maker = async_sessionmaker(autocommit_engine, expire_on_commit=False)
    holder_event = asyncio.Event()
    contender_observed: list[bool] = []

    async def _holder() -> None:
        async with maker() as s, lock_scope(s):
            res = await s.execute(
                text(
                    "SELECT pg_try_advisory_xact_lock("
                    "  hashtextextended('mt580:test', 0)) AS got",
                ),
            )
            assert res.scalar() is True
            holder_event.set()
            # Hold long enough for the contender to attempt the lock.
            await asyncio.sleep(0.3)

    async def _contender() -> None:
        await holder_event.wait()
        async with maker() as s, lock_scope(s):
            res = await s.execute(
                text(
                    "SELECT pg_try_advisory_xact_lock("
                    "  hashtextextended('mt580:test', 0)) AS got",
                ),
            )
            contender_observed.append(bool(res.scalar()))

    await asyncio.gather(_holder(), _contender())

    # MT-580: contender must have observed the lock as held while the
    # holder's lock_scope was still open.
    assert contender_observed == [False], (
        "advisory lock did not block under AUTOCOMMIT — MT-580 fix regressed; "
        f"observed={contender_observed}"
    )


async def test_lock_scope_releases_after_commit(
    autocommit_engine: AsyncEngine,
) -> None:
    """After the lock_scope block exits, the next caller can acquire."""
    maker = async_sessionmaker(autocommit_engine, expire_on_commit=False)

    async with maker() as s1, lock_scope(s1):
        res = await s1.execute(
            text(
                "SELECT pg_try_advisory_xact_lock("
                "  hashtextextended('mt580:release', 0)) AS got",
            ),
        )
        assert res.scalar() is True

    # Tiny pause so PG reports the release on the next connection.
    await asyncio.sleep(0.05)

    async with maker() as s2, lock_scope(s2):
        res = await s2.execute(
            text(
                "SELECT pg_try_advisory_xact_lock("
                "  hashtextextended('mt580:release', 0)) AS got",
            ),
        )
        assert res.scalar() is True


async def test_for_update_blocks_concurrent_writer_under_autocommit(
    autocommit_engine: AsyncEngine,
) -> None:
    """``SELECT FOR UPDATE`` inside lock_scope must block a concurrent writer.

    Without lock_scope an AUTOCOMMIT engine releases the row lock
    after the SELECT statement, so two concurrent ``consume_call``
    coroutines would both read the same wallet balance and double
    spend. lock_scope brackets the FOR UPDATE + UPDATE in one txn so
    the row lock survives.
    """
    maker = async_sessionmaker(autocommit_engine, expire_on_commit=False)

    # Set up a tiny ``balances`` table holding the row we contend on.
    async with maker() as s:
        await s.execute(
            text(
                "CREATE TABLE IF NOT EXISTS mt580_balances ("
                "  id int PRIMARY KEY, balance int NOT NULL"
                ")",
            ),
        )
        await s.execute(text("DELETE FROM mt580_balances"))
        await s.execute(
            text("INSERT INTO mt580_balances (id, balance) VALUES (1, 100)"),
        )

    holder_event = asyncio.Event()
    final_balance: list[int] = []

    async def _holder() -> None:
        async with maker() as s, lock_scope(s):
            res = await s.execute(
                text(
                    "SELECT balance FROM mt580_balances WHERE id = 1 FOR UPDATE",
                ),
            )
            balance = int(res.scalar() or 0)
            holder_event.set()
            # Keep the row locked so the contender's FOR UPDATE blocks.
            await asyncio.sleep(0.3)
            await s.execute(
                text(
                    "UPDATE mt580_balances SET balance = :v WHERE id = 1",
                ),
                {"v": balance - 30},
            )

    async def _contender() -> None:
        await holder_event.wait()
        # Small jitter so the holder is firmly inside the FOR UPDATE.
        await asyncio.sleep(0.05)
        async with maker() as s, lock_scope(s):
            res = await s.execute(
                text(
                    "SELECT balance FROM mt580_balances WHERE id = 1 FOR UPDATE",
                ),
            )
            balance = int(res.scalar() or 0)
            await s.execute(
                text(
                    "UPDATE mt580_balances SET balance = :v WHERE id = 1",
                ),
                {"v": balance - 30},
            )

    await asyncio.gather(_holder(), _contender())

    async with maker() as s:
        res = await s.execute(text("SELECT balance FROM mt580_balances WHERE id = 1"))
        final_balance.append(int(res.scalar() or 0))

    # MT-580: the two debits must serialise. Starting balance 100,
    # debit 30 twice → 40. If FOR UPDATE released early, both readers
    # would have observed 100 and the final balance would be 70 (one
    # debit lost). The bug shape is "balance == 70".
    assert final_balance == [40], (
        "FOR UPDATE row lock did not serialise concurrent writers under "
        f"AUTOCOMMIT — MT-580 regression. final={final_balance}"
    )
