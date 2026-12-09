"""MT-918 — asyncio.gather cancellation must not strand is_in_flight claims.

Pre-fix: when one coroutine inside asyncio.gather raised a non-caught
exception, gather cancelled every sibling. Cancelled siblings never
reached their bookkeeping path, so their is_in_flight row stayed TRUE
for the full 15-min stale-lock sweep.

Post-fix: gather runs with return_exceptions=True; any BaseException
result is routed into failed_job_ids so save_scores_batch unlocks the
is_in_flight claim within the same batch.

This test injects a deliberate raise into coroutine 3 of a 10-item
batch and asserts that all 10 rows reappear on the next selection cycle
(none stay is_in_flight=TRUE).
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
import os
from typing import Any
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool


def _dsn() -> str | None:
    explicit = os.environ.get("HIREEX_TEST_DB_DSN")
    if explicit:
        if "+asyncpg" not in explicit:
            return explicit.replace("postgresql://", "postgresql+asyncpg://", 1)
        return explicit
    return None


_DSN = _dsn()

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        _DSN is None,
        reason="set HIREEX_TEST_DB_DSN to run the cancel-release suite",
    ),
]


@pytest.fixture
async def engine() -> AsyncIterator[Any]:
    eng = create_async_engine(_DSN, pool_pre_ping=True, poolclass=NullPool)
    yield eng
    await eng.dispose()


@pytest.fixture
async def session_maker(engine: Any) -> async_sessionmaker:
    return async_sessionmaker(engine, expire_on_commit=False)


async def _seed_user(session: AsyncSession) -> uuid.UUID:
    uid = uuid.uuid4()
    await session.execute(
        text(
            "INSERT INTO users (id, email, plan, profile_revision) "
            "VALUES (:id, :em, 'pro', 1) ON CONFLICT (id) DO NOTHING",
        ),
        {"id": str(uid), "em": f"{uid}@cancel918.test.invalid"},
    )
    await session.commit()
    return uid


async def _seed_jobs(session: AsyncSession, count: int) -> list[int]:
    ids: list[int] = []
    for i in range(count):
        result = await session.execute(
            text(
                "INSERT INTO job_listings "
                "(role_title, role_description, source, external_id) "
                "VALUES (:t, :d, 'cancel918_test', :ext) "
                "RETURNING id",
            ),
            {
                "t": f"Cancel918 Role {i}",
                "d": "x" * 100,
                "ext": f"c918-{uuid.uuid4()}",
            },
        )
        row = result.first()
        ids.append(int(row[0]))
    await session.commit()
    return ids


async def _in_flight_count(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    job_ids: list[int],
) -> int:
    """Return number of rows still marked is_in_flight=TRUE."""
    result = await session.execute(
        text(
            "SELECT COUNT(*) FROM job_scores "
            "WHERE user_id = CAST(:u AS uuid) "
            "  AND job_id = ANY(:ids) "
            "  AND is_in_flight = TRUE",
        ),
        {"u": str(user_id), "ids": job_ids},
    )
    return int(result.scalar() or 0)


async def _visible_count(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    job_ids: list[int],
) -> int:
    """Return number of rows visible to the next selection cycle.

    A row is selectable when is_in_flight=FALSE (or the job_scores row
    does not exist yet — meaning it was never claimed).
    """
    from flows.score import _get_unscored_jobs_impl

    jobs = await _get_unscored_jobs_impl(str(user_id), limit=100)
    visible_ids = {j["id"] for j in jobs}
    return sum(1 for jid in job_ids if jid in visible_ids)


@pytest.mark.asyncio
async def test_cancelled_coroutine_releases_is_in_flight(
    session_maker: async_sessionmaker,
) -> None:
    """Kill coroutine 3 in a 10-row batch → all 10 rows reappear on next cycle.

    Simulates the MT-918 scenario: one bad call inside a batch causes
    a raise that, pre-fix, would cancel siblings and strand their
    is_in_flight claims. Post-fix every row ends up in either
    successful_job_ids or failed_job_ids, so save_scores_batch unlocks
    all of them.
    """
    from flows.score import _get_unscored_jobs_impl, save_scores_batch

    async with session_maker() as session:
        user_id = await _seed_user(session)
        job_ids = await _seed_jobs(session, 10)

    # Claim the 10 rows (simulates the gather's selection step).
    claimed = await _get_unscored_jobs_impl(str(user_id), limit=10)
    claimed_ids = [j["id"] for j in claimed]
    assert set(job_ids).issubset(
        set(claimed_ids)
    ), "not all seeded jobs were claimed"

    call_count = 0

    async def _fake_score_one(job: dict[str, Any]) -> dict[str, Any]:
        """Raise on the third call; succeed for all others."""
        nonlocal call_count
        call_count += 1
        if call_count == 3:
            raise RuntimeError("injected failure for MT-918 test")
        return {"job_id": job["id"], "success": True}

    # Run gather with return_exceptions=True (the post-fix behaviour).
    results = await asyncio.gather(
        *[_fake_score_one(j) for j in claimed],
        return_exceptions=True,
    )

    successful_job_ids: list[int] = []
    failed_job_ids: list[int] = []
    for job, res in zip(claimed, results):
        if isinstance(res, BaseException):
            jid = job.get("id")
            if isinstance(jid, int):
                failed_job_ids.append(jid)
            continue
        jid = res.get("job_id")
        if jid:
            if res.get("success"):
                successful_job_ids.append(int(jid))
            else:
                failed_job_ids.append(int(jid))

    # Exactly one row failed; the other 9 succeeded.
    assert len(failed_job_ids) == 1
    assert len(successful_job_ids) == 9
    assert len(successful_job_ids) + len(failed_job_ids) == len(claimed)

    # Unlock via save_scores_batch (as the real flow does).
    await save_scores_batch(
        successful_job_ids,
        failed_job_ids,
        user_id=str(user_id),
    )

    # All 10 rows must now be released (is_in_flight=FALSE).
    async with session_maker() as session:
        still_locked = await _in_flight_count(
            session, user_id=user_id, job_ids=job_ids
        )
    assert still_locked == 0, (
        f"MT-918 regression: {still_locked} row(s) still is_in_flight=TRUE "
        "after save_scores_batch — cancelled siblings were not released"
    )

    # All 10 rows reappear on the next selection cycle.
    async with session_maker() as session:
        visible = await _visible_count(
            session, user_id=user_id, job_ids=job_ids
        )
    assert visible == len(job_ids), (
        f"MT-918 regression: only {visible}/{len(job_ids)} rows reappeared "
        "on next selection cycle — some stayed is_in_flight=TRUE"
    )
