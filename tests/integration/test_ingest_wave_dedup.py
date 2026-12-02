"""MT-235 regression: shared-fetch single-flight collapses redundant fetches.

Two (or more) tenants asking ``fetch_jobs_from_source`` for the same
``(source, query, location, filters)`` slice within the cache TTL must
trigger ONE upstream ``adapter.search_jobs`` call — not one per tenant.
The same shape applies to the agent fire_query path
(``core.agents.dispatch_fire_query._fetch_linkedin``).

Both tests stub the Redis client with an in-process dict so the test
runs without a live Redis. The cache module is shared (one global
``cache`` instance), which is why the tests reset its state between
cases.
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from core.cache.redis_helper import cache as _redis_cache
from flows.ingest import (
    _shared_fetch_cache_key,
    fetch_jobs_from_source,
)


class _InMemoryRedis:
    """Minimal stand-in for ``redis.asyncio.Redis`` covering single_flight.

    Implements ``get`` / ``set(..., ex, nx)`` / ``delete`` with the same
    return-shape contract the helper relies on. Async because the real
    client is async.
    """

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
    """Different LinkedIn filter sets do NOT share a cache row."""
    adapter = _make_adapter(
        "linkedin",
        [{"id": "j1"}],
    )

    await fetch_jobs_from_source(
        "linkedin",
        "Senior MLE",
        "Remote",
        limit=25,
        adapter=adapter,
        time_filter="day",
        workplace_types=[2],
    )
    await fetch_jobs_from_source(
        "linkedin",
        "Senior MLE",
        "Remote",
        limit=25,
        adapter=adapter,
        time_filter="day",
        workplace_types=[2, 3],
    )

    # Different ``workplace_types`` ⇒ different keys ⇒ two real fetches.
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
        "linkedin",
        "Senior MLE",
        "Remote",
        25,
        {"tf": "day", "wt": [2], "ea": False},
    )
    k2 = _shared_fetch_cache_key(
        "linkedin",
        "Senior MLE",
        "Remote",
        25,
        {"ea": False, "wt": [2], "tf": "day"},
    )
    assert k1 == k2
    assert k1.startswith("ingest:fetch:linkedin:")


@pytest.mark.asyncio
async def test_fire_query_linkedin_dedup(
    fake_redis: _InMemoryRedis,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``_fetch_linkedin`` (agent path) shares fetches across tenants."""
    from core.agents import dispatch_fire_query as dfq

    # Pin locations so two callers exercise identical (query, loc) keys.
    monkeypatch.setattr(
        dfq,
        "_LINKEDIN_LOCATIONS_FALLBACK",
        ("European Union",),
    )
    monkeypatch.setattr(dfq, "_load_linkedin_locations", lambda: [])

    search_calls = 0

    async def _fake_search(**_kwargs):
        nonlocal search_calls
        search_calls += 1
        return [{"id": "fl1"}]

    fake_adapter = MagicMock()
    fake_adapter.initialize = AsyncMock()
    fake_adapter.aclose = AsyncMock()
    fake_adapter.search_jobs = _fake_search

    with patch(
        "core.sources.linkedin.api.LinkedInAdapter",
        return_value=fake_adapter,
    ):
        a = await dfq._fetch_linkedin("Senior MLE Remote")
        b = await dfq._fetch_linkedin("Senior MLE Remote")

    assert a == [{"id": "fl1"}]
    assert b == [{"id": "fl1"}]
    # Single upstream HTTP fetch across two agent ticks (different
    # tenants, identical query) — the heart of MT-235.
    assert search_calls == 1
