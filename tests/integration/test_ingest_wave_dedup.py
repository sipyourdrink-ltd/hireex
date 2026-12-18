"""MT-235 regression: shared-fetch single-flight collapses redundant fetches.

Two (or more) tenants asking ``fetch_jobs_from_source`` for the same
``(source, query, location, filters)`` slice within the cache TTL must
trigger ONE upstream ``adapter.search_jobs`` call — not one per tenant.

The tests stub the Redis client with an in-process dict so the test
runs without a live Redis. The cache module is shared (one global
``cache`` instance), which is why the tests reset its state between
cases.
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from core.cache.redis_helper import _SF_PUBLISH, _SF_RELEASE
from core.cache.redis_helper import cache as _redis_cache
from flows.ingest import (
    _shared_fetch_cache_key,
    fetch_jobs_from_source,
)


class _InMemoryRedis:
    """In-memory Redis for cache reads and lease-checked writes and releases."""

    def __init__(self) -> None:
        self.store: dict[str, str] = {}

    async def get(self, key: str) -> bytes | None:
        v = self.store.get(key)
        return v.encode() if v is not None else None

    async def set(
        self,
        key: str,
        value: str,
        *,
        ex: int | None = None,
        nx: bool = False,
    ) -> bool | None:
        if nx and key in self.store:
            return None
        self.store[key] = value
        return True

    async def delete(self, key: str) -> int:
        return 1 if self.store.pop(key, None) is not None else 0

    async def eval(self, script: str, numkeys: int, lock_key: str, *args: str | int) -> int:
        if script == _SF_PUBLISH and numkeys == 2:
            cache_key, token, value, ttl = args
            assert isinstance(cache_key, str) and isinstance(value, str)
            assert isinstance(ttl, int) and ttl > 0
            if self.store.get(lock_key) != token:
                return 0
            await self.set(cache_key, value, ex=ttl)
            return 1
        if script == _SF_RELEASE and numkeys == 1:
            (token,) = args
            if self.store.get(lock_key) != token:
                return 0
            return await self.delete(lock_key)
        raise AssertionError("unexpected Redis script")


@pytest.fixture
def fake_redis(monkeypatch: pytest.MonkeyPatch) -> _InMemoryRedis:
    """Wire the global cache helper to an in-memory Redis double."""
    fake = _InMemoryRedis()
    monkeypatch.setattr(_redis_cache, "client", fake, raising=False)
    monkeypatch.setattr(_redis_cache, "connected", True, raising=False)
    return fake


def _make_adapter(source: str, payload: list[dict[str, Any]]) -> MagicMock:
    """Build a non-paginating adapter stub returning ``payload``."""
    adapter = MagicMock()
    adapter.source_name = source
    adapter.search_jobs = AsyncMock(return_value=list(payload))
    return adapter


@pytest.mark.asyncio
async def test_two_users_share_one_fetch(fake_redis: _InMemoryRedis) -> None:
    """Two callers with identical (source, query, location) collapse to 1 fetch."""
    rows = [{"id": "j1"}, {"id": "j2"}]
    adapter = _make_adapter("greenhouse", rows)

    out_a = await fetch_jobs_from_source(
        "greenhouse",
        "Senior MLE",
        "Remote",
        limit=25,
        adapter=adapter,
    )
    out_b = await fetch_jobs_from_source(
        "greenhouse",
        "Senior MLE",
        "Remote",
        limit=25,
        adapter=adapter,
    )

    # Identical results returned — both tenants see the same corpus slice.
    assert out_a == rows
    assert out_b == rows
    # Single upstream call across both tenants — the second call is
    # served straight from the single_flight cache.
    assert adapter.search_jobs.await_count == 1


@pytest.mark.asyncio
async def test_distinct_queries_do_not_collapse(
    fake_redis: _InMemoryRedis,
) -> None:
    """Different queries produce different cache keys → independent fetches."""
    adapter = _make_adapter(
        "greenhouse",
        [{"id": "j1"}],
    )

    await fetch_jobs_from_source(
        "greenhouse",
        "Senior MLE",
        "Remote",
        limit=25,
        adapter=adapter,
    )
    await fetch_jobs_from_source(
        "greenhouse",
        "Staff DE",
        "Remote",
        limit=25,
        adapter=adapter,
    )

    # Two distinct slices ⇒ two upstream fetches.
    assert adapter.search_jobs.await_count == 2


@pytest.mark.asyncio
async def test_empty_result_not_cached(fake_redis: _InMemoryRedis) -> None:
    """Empty fetch is not poisoned — next caller refetches.

    The cache_predicate filters out empty lists so a transient zero
    response (rate-limited adapter, parser fault) does not block the
    next ingest cycle from retrying.
    """
    adapter = _make_adapter("greenhouse", [])

    out_a = await fetch_jobs_from_source(
        "greenhouse",
        "Foo Bar",
        "Remote",
        limit=25,
        adapter=adapter,
    )
    out_b = await fetch_jobs_from_source(
        "greenhouse",
        "Foo Bar",
        "Remote",
        limit=25,
        adapter=adapter,
    )

    assert out_a == []
    assert out_b == []
    # Both calls refetched because the empty result was never cached.
    assert adapter.search_jobs.await_count == 2


@pytest.mark.asyncio
async def test_filters_partition_cache(fake_redis: _InMemoryRedis) -> None:
    """Different filter sets do NOT share a cache row."""
    adapter = _make_adapter(
        "greenhouse",
        [{"id": "j1"}],
    )

    await fetch_jobs_from_source(
        "greenhouse",
        "Senior MLE",
        "Remote",
        limit=25,
        adapter=adapter,
        time_filter="day",
    )
    await fetch_jobs_from_source(
        "greenhouse",
        "Senior MLE",
        "Remote",
        limit=25,
        adapter=adapter,
        time_filter="week",
    )

    # Different ``time_filter`` ⇒ different keys ⇒ two real fetches.
    assert adapter.search_jobs.await_count == 2


@pytest.mark.asyncio
async def test_concurrent_callers_collapse_to_one_fetch(
    fake_redis: _InMemoryRedis,
) -> None:
    """Concurrent identical callers single-flight to one upstream call."""
    rows = [{"id": "j1"}]
    # Use a slow adapter so the second call enters during the first's
    # in-flight window — that is the exact case single_flight defends.
    call_count = 0

    async def _slow_search(**_kwargs):
        nonlocal call_count
        call_count += 1
        await asyncio.sleep(0.05)
        return list(rows)

    adapter = MagicMock()
    adapter.source_name = "greenhouse"
    adapter.search_jobs = _slow_search

    a, b, c = await asyncio.gather(
        fetch_jobs_from_source(
            "greenhouse",
            "Senior MLE",
            "Remote",
            limit=25,
            adapter=adapter,
        ),
        fetch_jobs_from_source(
            "greenhouse",
            "Senior MLE",
            "Remote",
            limit=25,
            adapter=adapter,
        ),
        fetch_jobs_from_source(
            "greenhouse",
            "Senior MLE",
            "Remote",
            limit=25,
            adapter=adapter,
        ),
    )

    assert a == b == c == rows
    # All three concurrent callers piggyback on the leader's compute.
    assert call_count == 1


def test_cache_key_is_deterministic_and_sorted() -> None:
    """Key is stable across dict-order permutations of the same filters."""
    k1 = _shared_fetch_cache_key(
        "greenhouse",
        "Senior MLE",
        "Remote",
        25,
        {"tf": "day", "x": [2], "y": False},
    )
    k2 = _shared_fetch_cache_key(
        "greenhouse",
        "Senior MLE",
        "Remote",
        25,
        {"y": False, "x": [2], "tf": "day"},
    )
    assert k1 == k2
    assert k1.startswith("ingest:fetch:greenhouse:")
