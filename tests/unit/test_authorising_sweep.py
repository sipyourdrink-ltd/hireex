"""MT-29: :func:`run_authorising_sweep` invariants.

Three-row matrix:
    * ``'completed'`` row — must be untouched.
    * ``'authorising'`` row younger than 1 h — must be untouched (not stale).
    * ``'authorising'`` row older than 1 h, with ``or_generation_id`` set
      — must flip to ``'completed'`` (OR says the call landed).

Additional branches:
    * Stale row without ``or_generation_id`` → ``'orphaned'``.
    * Stale row where OR returns 404 → ``'rejected_by_or'``.
    * Stale row where OR returns a transient error → skipped (status unchanged).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from core.maintenance.authorising_sweep import (
    AuthorisingSweepStats,
    run_authorising_sweep,
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------
@pytest.fixture
async def session() -> AsyncIterator[AsyncSession]:
    """In-memory SQLite session with the minimal model_calls schema."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "CREATE TABLE model_calls ("
                " id INTEGER PRIMARY KEY AUTOINCREMENT,"
                " user_id TEXT NOT NULL,"
                " model TEXT NOT NULL DEFAULT 'anthropic/claude-haiku-4',"
                " cost_cents_charged INTEGER NOT NULL DEFAULT 0,"
                " cost_cents_actual INTEGER,"
                " or_generation_id TEXT,"
                " status TEXT NOT NULL DEFAULT 'completed',"
                " created_at TIMESTAMP NOT NULL"
                ")",
            ),
        )
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as s:
        yield s
    await engine.dispose()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
async def _insert(
    session: AsyncSession,
    *,
    status: str,
    created_at: datetime,
    or_generation_id: str | None = None,
) -> int:
    """Insert a model_calls row and return its id."""
    result = await session.execute(
        text(
            "INSERT INTO model_calls "
            "(user_id, status, created_at, or_generation_id) "
            "VALUES (:uid, :status, :ts, :gen) RETURNING id",
        ),
        {
            "uid": str(uuid4()),
            "status": status,
            "ts": created_at,
            "gen": or_generation_id,
        },
    )
    row = result.first()
    return int(row[0])  # type: ignore[index]


async def _get_status(session: AsyncSession, row_id: int) -> str:
    result = await session.execute(
        text("SELECT status FROM model_calls WHERE id = :id"),
        {"id": row_id},
    )
    return str(result.scalar())


# ---------------------------------------------------------------------------
# Clock anchor
# ---------------------------------------------------------------------------
NOW = datetime(2026, 4, 25, 10, 0, 0, tzinfo=UTC)
STALE = NOW - timedelta(hours=2)  # definitely older than 1 h threshold
FRESH = NOW - timedelta(minutes=30)  # younger than the threshold


# ---------------------------------------------------------------------------
# Core three-row invariant
# ---------------------------------------------------------------------------
async def test_only_stale_authorising_rows_are_flipped(
    session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Completed rows and fresh-authorising rows are never mutated.

    Only the stale authorising row with an or_generation_id gets
    resolved to 'completed'.
    """
    completed_id = await _insert(session, status="completed", created_at=STALE)
    fresh_id = await _insert(session, status="authorising", created_at=FRESH)
    stale_id = await _insert(
        session,
        status="authorising",
        created_at=STALE,
        or_generation_id="gen-abc-123",
    )
    await session.commit()

    async def _fake_fetch(gen_id: str, *, timeout: float = 10.0) -> int:
        return 42  # 42 cents — OR confirms the call

    monkeypatch.setattr(
        "core.maintenance.authorising_sweep.fetch_generation_cost",
        _fake_fetch,
    )

    stats = await run_authorising_sweep(session, now=NOW)
    await session.commit()

    assert isinstance(stats, AuthorisingSweepStats)
    assert stats.rows_touched == 1
    assert stats.completed == 1
    assert stats.orphaned == 0
    assert stats.rejected_by_or == 0
    assert stats.skipped == 0
    assert stale_id in stats.row_ids

    assert await _get_status(session, completed_id) == "completed"
    assert await _get_status(session, fresh_id) == "authorising"
    assert await _get_status(session, stale_id) == "completed"


# ---------------------------------------------------------------------------
# Orphaned branch — no or_generation_id
# ---------------------------------------------------------------------------
async def test_stale_row_without_gen_id_becomes_orphaned(
    session: AsyncSession,
) -> None:
    """Stale rows with no or_generation_id flip to 'orphaned'."""
    row_id = await _insert(
        session,
        status="authorising",
        created_at=STALE,
        or_generation_id=None,
    )
    await session.commit()

    stats = await run_authorising_sweep(session, now=NOW)
    await session.commit()

    assert stats.rows_touched == 1
    assert stats.orphaned == 1
    assert stats.completed == 0
    assert await _get_status(session, row_id) == "orphaned"


# ---------------------------------------------------------------------------
# rejected_by_or branch — OR returns 404
# ---------------------------------------------------------------------------
async def test_stale_row_or_404_becomes_rejected(
    session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OR 404 → 'rejected_by_or' (call never reached OpenRouter)."""
    from core.billing.openrouter import OpenRouterManagementError

    row_id = await _insert(
        session,
        status="authorising",
        created_at=STALE,
        or_generation_id="gen-ghost-404",
    )
    await session.commit()

    async def _fake_404(gen_id: str, *, timeout: float = 10.0) -> int:
        raise OpenRouterManagementError("OR generation.get failed: 404 not found")

    monkeypatch.setattr(
        "core.maintenance.authorising_sweep.fetch_generation_cost",
        _fake_404,
    )

    stats = await run_authorising_sweep(session, now=NOW)
    await session.commit()

    assert stats.rows_touched == 1
    assert stats.rejected_by_or == 1
    assert await _get_status(session, row_id) == "rejected_by_or"


# ---------------------------------------------------------------------------
# Transient OR error — row skipped, retried next run
# ---------------------------------------------------------------------------
async def test_or_transient_error_skips_row(
    session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Non-404 OR errors leave the row in 'authorising' for retry."""
    from core.billing.openrouter import OpenRouterManagementError

    row_id = await _insert(
        session,
        status="authorising",
        created_at=STALE,
        or_generation_id="gen-timeout-xyz",
    )
    await session.commit()

    async def _fake_timeout(gen_id: str, *, timeout: float = 10.0) -> int:
        raise OpenRouterManagementError("OR generation.get failed: 503 gateway timeout")

    monkeypatch.setattr(
        "core.maintenance.authorising_sweep.fetch_generation_cost",
        _fake_timeout,
    )

    stats = await run_authorising_sweep(session, now=NOW)
    await session.commit()

    assert stats.rows_touched == 0
    assert stats.skipped == 1
    # Row stays authorising — will be retried next run.
    assert await _get_status(session, row_id) == "authorising"


# ---------------------------------------------------------------------------
# Missing table — graceful degradation
# ---------------------------------------------------------------------------
async def test_sweep_quiet_on_missing_table() -> None:
    """Returns empty stats without raising when model_calls doesn't exist."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as s:
        stats = await run_authorising_sweep(s, now=NOW)
    await engine.dispose()

    assert stats.rows_touched == 0
    assert stats.skipped == 0
