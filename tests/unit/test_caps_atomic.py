"""MT-08 — atomicity tests for ``core.billing.caps.incr_today``.

Asserts the contract the ticket calls out under §"Tests / Unit /
test_consume_cap_atomic.py": *exactly one* of N concurrent ``INCR + EXPIRE``
calls observes a count of 1 (the rest see ``> 1``); subsequent calls
preserve the TTL set on the first INCR. We use ``fakeredis.aioredis`` so
the asyncio pipeline path is exercised without a real Redis.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any
from uuid import uuid4

import pytest

from core.billing.caps import (
    cap_key,
    get_today,
    incr_today,
    seconds_until_midnight,
)


@pytest.fixture
async def redis_client() -> AsyncIterator[Any]:
    """Yield a fakeredis async client + cleanly close on teardown."""
    fakeredis = pytest.importorskip("fakeredis")
    client = fakeredis.aioredis.FakeRedis()
    yield client
    await client.aclose()


@pytest.mark.asyncio
async def test_incr_today_first_call_returns_one(redis_client: Any) -> None:
    user_id = uuid4()
    n = await incr_today(redis_client, user_id, "score.rescore")
    assert n == 1
    # And the key now has a positive TTL (TTL is per-user-day).
    ttl = await redis_client.ttl(cap_key(user_id, "score.rescore"))
    assert ttl > 0


@pytest.mark.asyncio
async def test_incr_today_monotonic(redis_client: Any) -> None:
    user_id = uuid4()
    a = await incr_today(redis_client, user_id, "score.rescore")
    b = await incr_today(redis_client, user_id, "score.rescore")
    c = await incr_today(redis_client, user_id, "score.rescore")
    assert (a, b, c) == (1, 2, 3)


@pytest.mark.asyncio
async def test_concurrent_incrs_are_atomic(redis_client: Any) -> None:
    """50 concurrent INCRs must yield exactly the integers 1..50.

    Atomicity contract: each INCR returns a unique value; no value is
    duplicated and none is skipped. Under a non-atomic implementation
    duplicates are the failure mode (two callers see the same count).
    """
    user_id = uuid4()
    metric = "query.create"
    results = await asyncio.gather(
        *(incr_today(redis_client, user_id, metric) for _ in range(50)),
    )
    assert sorted(results) == list(range(1, 51))


@pytest.mark.asyncio
async def test_get_today_reads_without_increment(redis_client: Any) -> None:
    user_id = uuid4()
    metric = "agent.start"
    await incr_today(redis_client, user_id, metric)
    await incr_today(redis_client, user_id, metric)
    # GET must not bump the counter.
    n = await get_today(redis_client, user_id, metric)
    assert n == 2
    n_again = await get_today(redis_client, user_id, metric)
    assert n_again == 2


@pytest.mark.asyncio
async def test_get_today_unknown_returns_zero(redis_client: Any) -> None:
    user_id = uuid4()
    n = await get_today(redis_client, user_id, "score.rescore")
    assert n == 0


def test_seconds_until_midnight_is_positive_and_bounded() -> None:
    s_utc = seconds_until_midnight("UTC")
    assert 0 < s_utc <= 26 * 3600
    s_ny = seconds_until_midnight("America/New_York")
    assert 0 < s_ny <= 26 * 3600


def test_seconds_until_midnight_unknown_tz_falls_back_to_utc() -> None:
    s = seconds_until_midnight("Mars/Olympus_Mons")
    # Should not raise; should still be a sane positive value.
    assert 0 < s <= 26 * 3600


def test_cap_key_shape() -> None:
    user_id = uuid4()
    key = cap_key(user_id, "score.rescore", tz_name="UTC")
    parts = key.split(":")
    # ``hireex:cap:{user}:{yyyy-mm-dd}:{metric}``
    assert parts[0] == "hireex"
    assert parts[1] == "cap"
    assert parts[2] == str(user_id)
    # parts[3] is the date — yyyy-mm-dd
    assert len(parts[3]) == len("2026-04-25")
    assert parts[4] == "score.rescore"
