"""MT-599 — proc/tool metrics use per-tenant Redis hashes.

Pre-fix the ``hireex:proc:<name>:metrics`` and ``hireex:tool:<name>:metrics``
hashes aggregated every tenant's worker into a single bucket — when one
tenant's runaway tick produced 10 K Tavily errors the panel claimed
Tavily was down even though every other tenant was fine. The fix
namespaces every key under ``user:<uid>`` when a ``user_id`` is
supplied, while keeping the legacy un-suffixed key for back-compat.

Tests run against ``fakeredis.aioredis`` so the SCAN-based rollup is
exercised end-to-end.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import fakeredis.aioredis as fakeredis
import pytest

from core.agents import tool_metrics
from core.cache import proc_metrics
from core.cache.redis_helper import RedisCache


@pytest.fixture
async def cache_singleton() -> AsyncIterator[RedisCache]:
    """Stand up a fakeredis-backed cache singleton for every metrics test."""
    from core.cache.redis_helper import cache as _cache

    saved_client = _cache.client
    saved_connected = _cache.connected
    _cache.client = fakeredis.FakeRedis()
    _cache.connected = True
    yield _cache
    await _cache.client.aclose()
    _cache.client = saved_client
    _cache.connected = saved_connected


# ---------------------------------------------------------------------------
# proc_metrics
# ---------------------------------------------------------------------------


def test_counters_key_namespaces_per_user() -> None:
    """``counters_key`` MUST inject ``user:<uid>`` when given a user."""
    assert (
        proc_metrics.counters_key("scoring", "alice@example.com")
        == "hireex:proc:scoring:user:alice@example.com:metrics"
    )
    # Legacy callers (no user_id) keep the un-suffixed form.
    assert proc_metrics.counters_key("scoring") == "hireex:proc:scoring:metrics"


def test_latency_key_namespaces_per_user() -> None:
    """Same per-user namespacing for the latency window list."""
    assert (
        proc_metrics.latency_key("scoring", "bob")
        == "hireex:proc:scoring:user:bob:latency_window"
    )
    assert proc_metrics.latency_key("scoring") == "hireex:proc:scoring:latency_window"


@pytest.mark.asyncio
async def test_proc_incr_writes_to_per_user_hash(
    cache_singleton: RedisCache,
) -> None:
    """``incr(..., user_id=...)`` lands on the per-tenant hash, not the global one."""
    await proc_metrics.incr("scoring", "scored", 3, user_id="alice")
    await proc_metrics.incr("scoring", "scored", 5, user_id="bob")

    raw_alice = await cache_singleton.client.hgetall(
        "hireex:proc:scoring:user:alice:metrics",
    )
    raw_bob = await cache_singleton.client.hgetall(
        "hireex:proc:scoring:user:bob:metrics",
    )
    raw_global = await cache_singleton.client.hgetall(
        "hireex:proc:scoring:metrics",
    )

    assert int(raw_alice[b"scored"]) == 3
    assert int(raw_bob[b"scored"]) == 5
    # No bleed into the legacy global key.
    assert raw_global == {}


@pytest.mark.asyncio
async def test_proc_incr_refreshes_per_user_ttl(
    cache_singleton: RedisCache,
) -> None:
    """Per-user keys carry a 24h TTL refreshed on every write (MT-599 §Acceptance)."""
    await proc_metrics.incr("scoring", "scored", 1, user_id="alice")

    ttl = await cache_singleton.client.ttl(
        "hireex:proc:scoring:user:alice:metrics",
    )
    # Allow some slack — fakeredis returns the seconds-remaining int.
    assert 0 < ttl <= 24 * 3600


@pytest.mark.asyncio
async def test_proc_global_rollup_sums_across_tenants(
    cache_singleton: RedisCache,
) -> None:
    """``snapshot_global_rollup`` aggregates every tenant's per-user counters."""
    await proc_metrics.incr("scoring", "scored", 3, user_id="alice")
    await proc_metrics.incr("scoring", "scored", 5, user_id="bob")
    await proc_metrics.incr("scoring", "errors", 2, user_id="alice")

    rollup = await proc_metrics.snapshot_global_rollup("scoring")
    assert rollup["counters"]["scored"] == 8  # 3 + 5
    assert rollup["operational"]["errors"] == 2


# ---------------------------------------------------------------------------
# tool_metrics
# ---------------------------------------------------------------------------


def test_tool_metrics_hash_key_namespaces_per_user() -> None:
    """``_metrics_hash_key`` injects ``user:<uid>`` when given a user."""
    assert (
        tool_metrics._metrics_hash_key("tavily.search", "alice")
        == "hireex:tool:tavily.search:user:alice:metrics"
    )
    assert (
        tool_metrics._metrics_hash_key("tavily.search")
        == "hireex:tool:tavily.search:metrics"
    )


@pytest.mark.asyncio
async def test_tool_write_success_per_user_hash(
    cache_singleton: RedisCache,
) -> None:
    """A per-user write lands on the namespaced key only."""
    await tool_metrics._write_success(
        "tavily.search",
        duration_ms=42,
        tokens_out=5,
        user_id="alice",
    )

    raw_alice = await cache_singleton.client.hgetall(
        "hireex:tool:tavily.search:user:alice:metrics",
    )
    raw_global = await cache_singleton.client.hgetall(
        "hireex:tool:tavily.search:metrics",
    )
    assert int(raw_alice[b"calls"]) == 1
    assert int(raw_alice[b"tokens_out"]) == 5
    assert raw_global == {}


@pytest.mark.asyncio
async def test_tool_global_rollup_sums_calls(
    cache_singleton: RedisCache,
) -> None:
    """``read_metrics_global_rollup`` aggregates calls + errors + tokens."""
    await tool_metrics._write_success(
        "tavily.search",
        duration_ms=10,
        tokens_out=3,
        user_id="alice",
    )
    await tool_metrics._write_success(
        "tavily.search",
        duration_ms=12,
        tokens_out=4,
        user_id="bob",
    )
    await tool_metrics._write_error(
        "tavily.search",
        user_id="alice",
    )

    rollup = await tool_metrics.read_metrics_global_rollup("tavily.search")
    assert rollup["calls"] == 2  # one per tenant
    assert rollup["errors"] == 1
    assert rollup["tokens_out"] == 7  # 3 + 4
    # last_called_at must be present from the success writes.
    assert "last_called_at" in rollup


@pytest.mark.asyncio
async def test_tool_per_user_ttl_refreshed_on_success(
    cache_singleton: RedisCache,
) -> None:
    """Per-user tool keys carry a 24h TTL refreshed on every success."""
    await tool_metrics._write_success(
        "tavily.search",
        duration_ms=10,
        tokens_out=1,
        user_id="alice",
    )
    ttl = await cache_singleton.client.ttl(
        "hireex:tool:tavily.search:user:alice:metrics",
    )
    assert 0 < ttl <= 24 * 3600


@pytest.mark.asyncio
async def test_legacy_global_writes_unchanged(
    cache_singleton: RedisCache,
) -> None:
    """Legacy callers that pass no ``user_id`` still hit the un-suffixed key.

    Back-compat invariant: pre-MT-599 callers continue working until
    they're updated to pass a tenant. Avoids a Big Bang refactor.
    """
    await proc_metrics.incr("scoring", "scored", 7)  # no user_id
    await tool_metrics._write_success(
        "tavily.search",
        duration_ms=8,
        tokens_out=2,
    )

    raw_proc = await cache_singleton.client.hgetall(
        "hireex:proc:scoring:metrics",
    )
    raw_tool = await cache_singleton.client.hgetall(
        "hireex:tool:tavily.search:metrics",
    )
    assert int(raw_proc[b"scored"]) == 7
    assert int(raw_tool[b"calls"]) == 1
