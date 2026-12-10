"""MT-13 — retention sweep keeps fresh rows, deletes only stale ones.

Pure-Python tests using sqlite (in-memory) so the suite has no
Postgres dependency. Asserts the core contract:

* ``job_scores`` rows older than the retention window (the same for
  every user) are deleted;
* rows fresher than the window survive untouched;
* flat-window tables (``score_reuse_audit`` 30d, ``webhook_inbox`` 14d)
  honour their own cutoffs;
* tables that don't exist on the connection are skipped (no-op).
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

from core.limits import SCORE_RETENTION_DAYS
from core.maintenance.retention import run_retention_sweep


# ---------------------------------------------------------------------
# In-memory sqlite engine + minimal schema mimicking the Postgres tables.
# ---------------------------------------------------------------------
@pytest.fixture
async def session() -> AsyncIterator[AsyncSession]:
    """Yield an :class:`AsyncSession` against an in-memory sqlite DB."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "CREATE TABLE users ( id TEXT PRIMARY KEY)",
            ),
        )
        await conn.execute(
            text(
                "CREATE TABLE job_scores ("
                " id INTEGER PRIMARY KEY AUTOINCREMENT,"
                " user_id TEXT NOT NULL,"
                " job_id INTEGER NOT NULL,"
                " created_at TIMESTAMP NOT NULL"
                ")",
            ),
        )
        await conn.execute(
            text(
                "CREATE TABLE score_reuse_audit ("
                " id INTEGER PRIMARY KEY AUTOINCREMENT,"
                " created_at TIMESTAMP NOT NULL"
                ")",
            ),
        )
        # MT-622: prod schema uses ``received_at`` (per migration
        # ``2026_12_02_0001_baseline``). Test fixture must
        # mirror that column name so a regression in retention.py
        # (e.g. typo'ing it back to ``created_at``) is caught here.
        await conn.execute(
            text(
                "CREATE TABLE webhook_inbox ("
                " id INTEGER PRIMARY KEY AUTOINCREMENT,"
                " received_at TIMESTAMP NOT NULL"
                ")",
            ),
        )
        await conn.execute(
            text(
                "CREATE TABLE agent_audit_entries ("
                " id INTEGER PRIMARY KEY AUTOINCREMENT,"
                " ts TIMESTAMP NOT NULL,"
                " event TEXT NOT NULL"
                ")",
            ),
        )
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as s:
        yield s
    await engine.dispose()


async def _insert_user(session: AsyncSession) -> str:
    user_id = str(uuid4())
    await session.execute(
        text("INSERT INTO users (id) VALUES (:id)"),
        {"id": user_id},
    )
    return user_id


async def _insert_job_score(
    session: AsyncSession,
    *,
    user_id: str,
    age_days: int,
) -> None:
    created = datetime.now(UTC) - timedelta(days=age_days)
    await session.execute(
        text(
            "INSERT INTO job_scores (user_id, job_id, created_at) VALUES (:u, :j, :ts)",
        ),
        {"u": user_id, "j": 1, "ts": created},
    )


async def _count(session: AsyncSession, table: str) -> int:
    # ``table`` is a test-local literal; safe to interpolate.
    sql = f"SELECT COUNT(*) FROM {table}"  # noqa: S608 — test fixture, static literal.
    res = await session.execute(text(sql))
    return int(res.scalar() or 0)


# ---------------------------------------------------------------------
# Tests.
# ---------------------------------------------------------------------
async def test_deletes_only_old_rows(session: AsyncSession) -> None:
    """Rows past the retention window are gone, fresher rows untouched."""
    user = await _insert_user(session)
    stale = SCORE_RETENTION_DAYS + 20
    for _ in range(10):  # 10 rows older than the cutoff.
        await _insert_job_score(session, user_id=user, age_days=stale)
    for _ in range(10):  # 10 rows aged 1 day — well within the window.
        await _insert_job_score(session, user_id=user, age_days=1)
    await session.commit()

    stats = await run_retention_sweep(session)
    await session.commit()

    assert stats.per_table["job_scores"] == 10
    assert await _count(session, "job_scores") == 10  # the 1-day-old rows.


async def test_one_window_for_every_user(session: AsyncSession) -> None:
    """Every user gets the same window: 180 days.

    A row just inside the window survives and a row just outside it is
    purged, for each of two users.
    """
    assert SCORE_RETENTION_DAYS == 180
    first = await _insert_user(session)
    second = await _insert_user(session)
    for user in (first, second):
        await _insert_job_score(session, user_id=user, age_days=170)
        await _insert_job_score(session, user_id=user, age_days=190)
    await session.commit()

    stats = await run_retention_sweep(session)
    await session.commit()

    assert stats.per_table["job_scores"] == 2
    res = await session.execute(
        text("SELECT user_id FROM job_scores ORDER BY user_id"),
    )
    surviving = [row[0] for row in res.fetchall()]
    assert surviving == sorted([first, second])


async def test_score_reuse_audit_flat_30d(session: AsyncSession) -> None:
    """``score_reuse_audit`` is purged at a flat 30-day cutoff."""
    now = datetime.now(UTC)
    fresh = now - timedelta(days=10)
    stale = now - timedelta(days=60)
    await session.execute(
        text("INSERT INTO score_reuse_audit (created_at) VALUES (:t)"),
        {"t": fresh},
    )
    await session.execute(
        text("INSERT INTO score_reuse_audit (created_at) VALUES (:t)"),
        {"t": stale},
    )
    await session.commit()

    stats = await run_retention_sweep(session)
    await session.commit()

    assert stats.per_table["score_reuse_audit"] == 1
    assert await _count(session, "score_reuse_audit") == 1


async def test_webhook_inbox_14d(session: AsyncSession) -> None:
    """MT-622 — ``webhook_inbox`` purges rows older than 14 days.

    Regression: the column is ``received_at``; using ``created_at``
    raised ``UndefinedColumnError`` on every retention tick and aborted
    later steps. Asserts the sweep
    actually deletes a stale row instead of bailing on the typo.
    """
    now = datetime.now(UTC)
    await session.execute(
        text("INSERT INTO webhook_inbox (received_at) VALUES (:t)"),
        {"t": now - timedelta(days=20)},
    )
    await session.execute(
        text("INSERT INTO webhook_inbox (received_at) VALUES (:t)"),
        {"t": now - timedelta(days=5)},
    )
    await session.commit()

    stats = await run_retention_sweep(session)
    await session.commit()

    assert stats.per_table["webhook_inbox"] == 1
    assert await _count(session, "webhook_inbox") == 1


async def test_missing_table_skipped(session: AsyncSession) -> None:
    """Dropping a table mid-flight produces a no-op for that table."""
    await session.execute(text("DROP TABLE webhook_inbox"))
    await session.commit()

    stats = await run_retention_sweep(session)
    await session.commit()

    assert "webhook_inbox" not in stats.per_table
    # Other tables still report (zero or otherwise).
    assert "job_scores" in stats.per_table


async def test_idempotent(session: AsyncSession) -> None:
    """Re-running the sweep deletes more rows or none."""
    user = await _insert_user(session)
    for _ in range(3):
        await _insert_job_score(
            session,
            user_id=user,
            age_days=SCORE_RETENTION_DAYS + 20,
        )
    await session.commit()

    first = await run_retention_sweep(session)
    await session.commit()
    second = await run_retention_sweep(session)
    await session.commit()

    assert first.per_table["job_scores"] == 3
    assert second.per_table["job_scores"] == 0


async def test_maintenance_runs_split_window(session: AsyncSession) -> None:
    """MT-155 — ``maintenance_runs`` honours the 90/365 split.

    ``ok=TRUE`` rows older than 90 days are purged; ``ok=FALSE`` rows
    in the same window survive (kept for 365 days for post-mortem). The
    fixture covers both sides of the cutoff.
    """
    await session.execute(
        text(
            "CREATE TABLE maintenance_runs ("
            " id INTEGER PRIMARY KEY AUTOINCREMENT,"
            " started_at TIMESTAMP NOT NULL,"
            " ok BOOLEAN NOT NULL"
            ")",
        ),
    )
    now = datetime.now(UTC)
    rows = [
        (now - timedelta(days=10), True),  # fresh ok: keep
        (now - timedelta(days=120), True),  # stale ok: PURGE (>90d)
        (now - timedelta(days=120), False),  # mid-fail: keep (<365d)
        (now - timedelta(days=400), False),  # stale fail: PURGE (>365d)
    ]
    for ts, ok in rows:
        await session.execute(
            text(
                "INSERT INTO maintenance_runs (started_at, ok) VALUES (:t, :ok)",
            ),
            {"t": ts, "ok": ok},
        )
    await session.commit()

    stats = await run_retention_sweep(session)
    await session.commit()

    assert stats.per_table["maintenance_runs"] == 2
    assert await _count(session, "maintenance_runs") == 2


async def test_agent_dead_letter_90d(session: AsyncSession) -> None:
    """MT-157 — ``agent_dead_letter`` rows older than 90 days are purged."""
    await session.execute(
        text(
            "CREATE TABLE agent_dead_letter ("
            " id INTEGER PRIMARY KEY AUTOINCREMENT,"
            " inserted_at TIMESTAMP NOT NULL"
            ")",
        ),
    )
    now = datetime.now(UTC)
    await session.execute(
        text("INSERT INTO agent_dead_letter (inserted_at) VALUES (:t)"),
        {"t": now - timedelta(days=120)},
    )
    await session.execute(
        text("INSERT INTO agent_dead_letter (inserted_at) VALUES (:t)"),
        {"t": now - timedelta(days=10)},
    )
    await session.commit()

    stats = await run_retention_sweep(session)
    await session.commit()

    assert stats.per_table["agent_dead_letter"] == 1
    assert await _count(session, "agent_dead_letter") == 1
