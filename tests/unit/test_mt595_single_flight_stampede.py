"""MT-595 — single-flight cold-cache miss control.

Cold-cache scenario: N concurrent callers all miss on the same key. The
single-flight helper picks ONE leader to call ``compute_fn``; the rest
poll Redis for the leader's write. The pre-fix path let every caller
race straight to OpenRouter / Tavily / Postgres, multiplying upstream
spend by N.

These tests run against ``fakeredis.aioredis`` so the SETNX + GET +
DEL path is exercised end-to-end without a real Redis.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any

import fakeredis.aioredis as fakeredis
import pytest

from core.cache.redis_helper import RedisCache


@pytest.fixture
async def cache() -> AsyncIterator[RedisCache]:
    """Yield a ``RedisCache`` bound to an in-memory fakeredis client."""
    rc = RedisCache()
    rc.client = fakeredis.FakeRedis()
    rc.connected = True
    yield rc
    await rc.client.aclose()


@pytest.mark.asyncio
async def test_concurrent_miss_runs_compute_once(cache: RedisCache) -> None:
    """10 parallel callers on a cold key must run ``compute_fn`` exactly once.

    Acceptance criterion lifted verbatim from the MT-595 ticket: spawn
    10 tasks for the same key with a delay-emulating compute_fn.
    Exactly one runs ``compute_fn``; the other nine wait for the
    result and read from cache.
    """
    calls = 0

    async def compute() -> dict[str, int]:
        nonlocal calls
        calls += 1
        # Hold the lock long enough for peers to enter the poll loop.
        await asyncio.sleep(0.2)
        return {"value": 42}

    results = await asyncio.gather(
        *(
            cache.single_flight(
                "test:single_flight:hot_key",
                ttl=60,
                compute_fn=compute,
                poll_interval=0.02,
                poll_timeout=2.0,
            )
            for _ in range(10)
        ),
    )

    assert calls == 1, f"expected exactly one compute call, got {calls}"
    assert all(r == {"value": 42} for r in results), (
        "every peer must observe the leader's value"
    )


@pytest.mark.asyncio
async def test_redis_unavailable_falls_through_to_compute(
    cache: RedisCache,
) -> None:
    """When Redis is degraded, ``single_flight`` must NOT block.

    The helper returns ``compute_fn``'s value directly so the upstream
    call path stays alive even when the cache layer is down.
    """
    cache.connected = False

    calls = 0

    async def compute() -> str:
        nonlocal calls
        calls += 1
        return "ok"

    res = await cache.single_flight(
        "test:single_flight:degraded",
        ttl=60,
        compute_fn=compute,
    )
    assert res == "ok"
    assert calls == 1


@pytest.mark.asyncio
async def test_warm_cache_skips_compute(cache: RedisCache) -> None:
    """Hot read MUST short-circuit before ``compute_fn`` ever runs."""
    await cache.client.set("test:single_flight:warm", '{"hit": true}', ex=60)

    calls = 0

    async def compute() -> dict[str, bool]:
        nonlocal calls
        calls += 1
        return {"hit": False}

    res = await cache.single_flight(
        "test:single_flight:warm",
        ttl=60,
        compute_fn=compute,
    )
    assert res == {"hit": True}
    assert calls == 0


@pytest.mark.asyncio
async def test_cache_predicate_skips_failure_sentinels(
    cache: RedisCache,
) -> None:
    """``cache_predicate=False`` must keep failure values out of the cache.

    Tavily search returns ``[]`` on rate-limit / HTTP failure. We don't
    want that empty list to pin the cache for 24 h, so the predicate
    short-circuits the write.
    """

    async def compute_empty() -> list[Any]:
        return []

    res = await cache.single_flight(
        "test:single_flight:no_cache_on_empty",
        ttl=60,
        compute_fn=compute_empty,
        cache_predicate=bool,
    )
    assert res == []
    raw = await cache.client.get("test:single_flight:no_cache_on_empty")
    assert raw is None, "predicate=False must skip the cache write"


@pytest.mark.asyncio
async def test_lock_released_so_next_caller_can_lead(
    cache: RedisCache,
) -> None:
    """The lock key must be deleted after the leader writes the value.

    A subsequent caller that misses (e.g. after manual invalidation)
    must be able to acquire the lock and recompute — not be blocked
    on a stale lock until its TTL elapses.
    """
    counter = {"n": 0}

    async def compute() -> dict[str, int]:
        counter["n"] += 1
        return {"n": counter["n"]}

    # First caller leads the compute and writes.
    await cache.single_flight(
        "test:single_flight:relead",
        ttl=60,
        compute_fn=compute,
    )
    # Lock must NOT linger.
    raw = await cache.client.get("test:single_flight:relead:lock")
    assert raw is None

    # Wipe the value, leaving a cold key. Second caller must lead.
    await cache.client.delete("test:single_flight:relead")
    res = await cache.single_flight(
        "test:single_flight:relead",
        ttl=60,
        compute_fn=compute,
    )
    assert res == {"n": 2}


@pytest.mark.asyncio
async def test_poll_timeout_degrades_to_compute(cache: RedisCache) -> None:
    """If a leader stalls past ``poll_timeout``, peers must self-compute.

    A worker that crashes mid-compute would leave the lock held until
    its TTL (default 30 s). We must NOT block peers for 30 s — they
    fall through to their own ``compute_fn`` after ``poll_timeout``.
    """
    # Pre-set the lock so single_flight's NX call fails on entry.
    await cache.client.set(
        "test:single_flight:stalled:lock",
        "1",
        ex=30,
        nx=True,
    )

    calls = 0

    async def compute() -> str:
        nonlocal calls
        calls += 1
        return "self-served"

    res = await cache.single_flight(
        "test:single_flight:stalled",
        ttl=60,
        compute_fn=compute,
        poll_interval=0.02,
        poll_timeout=0.1,  # Tight budget so the test stays fast.
    )
    assert res == "self-served"
    assert calls == 1
