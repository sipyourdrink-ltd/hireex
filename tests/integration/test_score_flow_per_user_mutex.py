"""MT-556 — per-(user, job) mutex isolates concurrent tenants.

Pre-MT-556 the cross-tenant ``job_listings.is_being_scored`` flag
serialised every tenant's scoring loop on the same JD. Two users
scoring job 12345 raced for the boolean and the loser idled until
either the winner unlocked or the 15-min stale-claim CTE fired.

Post-rewrite the lock lives on ``job_scores.is_in_flight`` keyed on
``(user_id, job_id)`` — disjoint per tenant by construction. This
suite verifies the contract end-to-end against a live Postgres:

* Two users with disjoint queues never block each other.
* Two users scoring the SAME JD both succeed (the
  ``(user_id, job_id)`` UNIQUE constraint is the natural collision
  detector; both upserts win independently).
* The selection CTE atomically claims rows by inserting a placeholder
  ``job_scores`` row with ``is_in_flight = true``.

Skips cleanly when no test DB is reachable.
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
    """Return an asyncpg DSN against the test DB or ``None`` to skip."""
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
        reason="set HIREEX_TEST_DB_DSN to run the per-user mutex suite",
    ),
]


@pytest.fixture
async def engine() -> AsyncIterator[Any]:
    eng = create_async_engine(_DSN, pool_pre_ping=True, poolclass=NullPool)
    yield eng
    await eng.dispose()


@pytest.fixture
async def session_maker(engine: Any) -> AsyncIterator[Any]:
    return async_sessionmaker(engine, expire_on_commit=False)


async def _seed_user(session: AsyncSession) -> uuid.UUID:
    uid = uuid.uuid4()
    await session.execute(
        text(
            "INSERT INTO users (id, email, plan, profile_revision) "
            "VALUES (:id, :em, 'pro', 1) ON CONFLICT (id) DO NOTHING",
        ),
        {"id": str(uid), "em": f"{uid}@mutex.test.invalid"},
    )
    await session.commit()
    return uid


async def _seed_job(
    session: AsyncSession,
    *,
    role_title: str = "Test Role",
) -> int:
    result = await session.execute(
        text(
            "INSERT INTO job_listings "
            "(role_title, role_description, source, external_id) "
            "VALUES (:t, :d, 'mutex_test', :ext) "
            "RETURNING id",
        ),
        {
            "t": role_title,
            "d": "x" * 100,
            "ext": f"mutex-{uuid.uuid4()}",
        },
    )
    row = result.first()
    await session.commit()
    return int(row[0])


async def _claim_count(
    session: AsyncSession,
    *,
    user_id: uuid.UUID,
    job_id: int,
) -> tuple[bool, bool] | None:
    """Return ``(exists, is_in_flight)`` for the claim row, or ``None``."""
    res = await session.execute(
        text(
            "SELECT is_in_flight FROM job_scores "
            "WHERE user_id = CAST(:u AS uuid) AND job_id = :j",
        ),
        {"u": str(user_id), "j": job_id},
    )
    row = res.first()
    if row is None:
        return None
    return True, bool(row[0])


@pytest.mark.asyncio
async def test_two_users_same_job_both_claim(session_maker: Any) -> None:
    """Two users on the SAME JD must both end with ``is_in_flight=true``.

    The legacy ``is_being_scored`` flag would have let one user claim
    and forced the other to skip the row entirely; with the per-user
    mutex, both users land their own claim row.
    """
    from flows.score import _get_unscored_jobs_impl

    async with session_maker() as session:
        user_a = await _seed_user(session)
        user_b = await _seed_user(session)
        job_id = await _seed_job(session, role_title="Concurrent JD")

    # Run the two selection cycles concurrently. The per-user mutex
    # means neither call serialises on the other.
    jobs_a, jobs_b = await asyncio.gather(
        _get_unscored_jobs_impl(str(user_a), limit=10),
        _get_unscored_jobs_impl(str(user_b), limit=10),
    )

    a_ids = [j["id"] for j in jobs_a]
    b_ids = [j["id"] for j in jobs_b]
    assert job_id in a_ids, "user A failed to claim the JD"
    assert job_id in b_ids, "user B failed to claim the JD (mutex regression)"

    async with session_maker() as session:
        a_claim = await _claim_count(
            session,
            user_id=user_a,
            job_id=job_id,
        )
        b_claim = await _claim_count(
            session,
            user_id=user_b,
            job_id=job_id,
        )
    assert a_claim == (True, True)
    assert b_claim == (True, True)


@pytest.mark.asyncio
async def test_disjoint_users_do_not_block(session_maker: Any) -> None:
    """User A scoring job_1 must not delay user B scoring job_2.

    Pre-fix the cross-tenant lock would only block on the same row, so
    this case already passed — but the rewrite must not regress the
    disjoint-queue path. We assert both claims land in parallel.
    """
    from flows.score import _get_unscored_jobs_impl

    async with session_maker() as session:
        user_a = await _seed_user(session)
        user_b = await _seed_user(session)
        job_a = await _seed_job(session, role_title="Disjoint A")
        job_b = await _seed_job(session, role_title="Disjoint B")

    jobs_a, jobs_b = await asyncio.gather(
        _get_unscored_jobs_impl(str(user_a), limit=10),
        _get_unscored_jobs_impl(str(user_b), limit=10),
    )
    assert any(j["id"] == job_a for j in jobs_a)
    assert any(j["id"] == job_b for j in jobs_b)


@pytest.mark.asyncio
async def test_second_call_skips_already_in_flight(
    session_maker: Any,
) -> None:
    """A second call by the SAME user must NOT re-claim a row in flight.

    If user A already holds a claim on job 12345, calling
    ``_get_unscored_jobs_impl`` again before A's worker finishes must
    skip job 12345 — the mutex guards the worker against double-fanning
    the same JD inside one process.
    """
    from flows.score import _get_unscored_jobs_impl

    async with session_maker() as session:
        user = await _seed_user(session)
        job_id = await _seed_job(session, role_title="Double-fan guard")

    first_call = await _get_unscored_jobs_impl(str(user), limit=10)
    second_call = await _get_unscored_jobs_impl(str(user), limit=10)

    first_ids = [j["id"] for j in first_call]
    second_ids = [j["id"] for j in second_call]
    assert job_id in first_ids, "first call failed to claim"
    assert job_id not in second_ids, (
        "second call re-claimed an in-flight row — mutex regression"
    )
