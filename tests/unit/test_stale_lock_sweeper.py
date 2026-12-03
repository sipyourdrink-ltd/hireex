"""MT-556 — :func:`run_score_lock_sweep` releases stale ``is_in_flight`` claims.

Pre-MT-556 the equivalent stale-claim CTE lived inline in
:func:`flows.score._get_unscored_jobs_impl` against the cross-tenant
``job_listings.is_being_scored`` flag. Post-rewrite the per-(user, job)
mutex on ``job_scores`` is swept by an out-of-band 5-min job; this
unit suite locks down the contract:

* Rows with ``in_flight_started_at < now() - threshold`` get released
  (default 5 min since MT-912; ``HIREEX_SCORE_LOCK_STALE_MINUTES``
  overrides it, MT-953).
* Fresh rows (claim younger than the threshold) are left untouched.
* The sweep tolerates a missing table / DB blip without crashing
  the scheduler tick.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from core.maintenance.score_locks import run_score_lock_sweep


@pytest.fixture
async def session() -> AsyncIterator[AsyncSession]:
    """In-memory SQLite session with a minimal ``job_scores`` shape.

    Only the columns the sweeper touches are present; SQLite's UPDATE
    ... RETURNING support (3.35+) covers the count contract.
    """
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "CREATE TABLE job_scores ("
                " id INTEGER PRIMARY KEY AUTOINCREMENT,"
                " user_id TEXT NOT NULL,"
                " job_id INTEGER NOT NULL,"
                " is_in_flight BOOLEAN NOT NULL DEFAULT FALSE,"
                " in_flight_started_at TIMESTAMP,"
                " updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP"
                ")",
            ),
        )
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as s:
        yield s
    await engine.dispose()


async def _seed_claim(
    session: AsyncSession,
    *,
    user_id: UUID,
    job_id: int,
    started_at: datetime | None,
    in_flight: bool = True,
) -> None:
    await session.execute(
        text(
            "INSERT INTO job_scores "
            "(user_id, job_id, is_in_flight, in_flight_started_at) "
            "VALUES (:u, :j, :flag, :ts)",
        ),
        {
            "u": str(user_id),
            "j": job_id,
            "flag": in_flight,
            "ts": started_at,
        },
    )
    await session.commit()


async def test_sweeper_releases_stale_claims_older_than_15_min(
    session: AsyncSession,
) -> None:
    """A claim with ``started_at`` 16 min ago must flip to false."""
    user_id = uuid4()
    now = datetime(2026, 4, 27, 12, 0, 0, tzinfo=UTC)
    stale = now - timedelta(minutes=16)
    await _seed_claim(
        session,
        user_id=user_id,
        job_id=42,
        started_at=stale,
    )

    stats = await run_score_lock_sweep(session, now=now)
    await session.commit()

    assert stats.rows_touched == 1

    row = (
        await session.execute(
            text(
                "SELECT is_in_flight, in_flight_started_at "
                "FROM job_scores WHERE job_id = 42",
            ),
        )
    ).first()
    assert row is not None
    assert bool(row[0]) is False
    assert row[1] is None


async def test_sweeper_leaves_fresh_claims_alone(
    session: AsyncSession,
) -> None:
    """A claim 5 min old is well within tail latency — must stay locked."""
    user_id = uuid4()
    now = datetime(2026, 4, 27, 12, 0, 0, tzinfo=UTC)
    fresh = now - timedelta(minutes=5)
    await _seed_claim(
        session,
        user_id=user_id,
        job_id=99,
        started_at=fresh,
    )

    stats = await run_score_lock_sweep(session, now=now)
    await session.commit()

    assert stats.rows_touched == 0

    row = (
        await session.execute(
            text(
                "SELECT is_in_flight FROM job_scores WHERE job_id = 99",
            ),
        )
    ).first()
    assert row is not None
    assert bool(row[0]) is True


async def test_sweeper_ignores_already_released_rows(
    session: AsyncSession,
) -> None:
    """Rows where ``is_in_flight = false`` must not be touched."""
    user_id = uuid4()
    now = datetime(2026, 4, 27, 12, 0, 0, tzinfo=UTC)
    stale = now - timedelta(minutes=20)
    await _seed_claim(
        session,
        user_id=user_id,
        job_id=7,
        started_at=stale,
        in_flight=False,  # already released
    )

    stats = await run_score_lock_sweep(session, now=now)
    await session.commit()

    assert stats.rows_touched == 0


async def test_sweeper_releases_multiple_users(
    session: AsyncSession,
) -> None:
    """The sweep is global — releases stale claims across all tenants."""
    now = datetime(2026, 4, 27, 12, 0, 0, tzinfo=UTC)
    stale = now - timedelta(minutes=30)

    for job_id in (1, 2, 3):
        await _seed_claim(
            session,
            user_id=uuid4(),
            job_id=job_id,
            started_at=stale,
        )

    stats = await run_score_lock_sweep(session, now=now)
    await session.commit()

    assert stats.rows_touched == 3

    row = (
        await session.execute(
            text(
                "SELECT COUNT(*) FROM job_scores WHERE is_in_flight = true",
            ),
        )
    ).first()
    assert int(row[0]) == 0


async def test_sweeper_tolerates_missing_table() -> None:
    """A DB blip / missing table must not crash the scheduler tick."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    maker = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with maker() as s:
            stats = await run_score_lock_sweep(s)
            assert stats.rows_touched == 0
    finally:
        await engine.dispose()


async def test_sweeper_honours_env_threshold_override(
    session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """MT-953: ``HIREEX_SCORE_LOCK_STALE_MINUTES=2`` reclaims a 3-min claim.

    The 3-min claim is fresh under the 5-min default (MT-912); with the
    env override an operator can dial reclamation more aggressive
    without a code-deploy.
    """
    monkeypatch.setenv("HIREEX_SCORE_LOCK_STALE_MINUTES", "2")
    user_id = uuid4()
    now = datetime(2026, 4, 30, 14, 0, 0, tzinfo=UTC)
    three_min_ago = now - timedelta(minutes=3)
    await _seed_claim(session, user_id=user_id, job_id=101, started_at=three_min_ago)

    stats = await run_score_lock_sweep(session, now=now)
    await session.commit()

    assert stats.rows_touched == 1


async def test_sweeper_clamps_invalid_env_to_default(
    session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A garbage env value falls back to the 5-min default — does NOT crash."""
    monkeypatch.setenv("HIREEX_SCORE_LOCK_STALE_MINUTES", "definitely-not-an-int")
    user_id = uuid4()
    now = datetime(2026, 4, 30, 14, 0, 0, tzinfo=UTC)
    # 3 min < 5 min default → must NOT release.
    fresh = now - timedelta(minutes=3)
    await _seed_claim(session, user_id=user_id, job_id=202, started_at=fresh)

    stats = await run_score_lock_sweep(session, now=now)
    await session.commit()

    assert stats.rows_touched == 0


async def test_sweeper_clamps_out_of_range_env_to_default(
    session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A value outside [1, 60] minutes is rejected, default kicks in."""
    monkeypatch.setenv("HIREEX_SCORE_LOCK_STALE_MINUTES", "0")
    user_id = uuid4()
    now = datetime(2026, 4, 30, 14, 0, 0, tzinfo=UTC)
    fresh = now - timedelta(minutes=3)
    await _seed_claim(session, user_id=user_id, job_id=303, started_at=fresh)

    stats = await run_score_lock_sweep(session, now=now)
    await session.commit()

    # Default 5-min still applies — 3-min claim is fresh.
    assert stats.rows_touched == 0


async def test_sweeper_emits_warning_on_high_release_count(
    session: AsyncSession,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """50+ released rows in one sweep emits a paging-grade WARNING (MT-953)."""
    import logging

    caplog.set_level(logging.WARNING, logger="core.maintenance.score_locks")
    now = datetime(2026, 4, 30, 14, 0, 0, tzinfo=UTC)
    stale = now - timedelta(minutes=20)
    for job_id in range(1000, 1055):  # 55 stale claims
        await _seed_claim(
            session,
            user_id=uuid4(),
            job_id=job_id,
            started_at=stale,
        )

    stats = await run_score_lock_sweep(session, now=now)
    await session.commit()

    assert stats.rows_touched == 55
    assert any(
        "score_locks.high_release_count" in rec.message for rec in caplog.records
    ), "expected high-release-count WARNING for ops paging"
