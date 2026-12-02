"""MT-13 — cap recycler is a no-op when all keys have valid TTLs.

Uses ``fakeredis.aioredis`` so the test stays pure-Python. Asserts:

* keys with a healthy TTL are scanned but not modified
  (``rows_touched == 0``);
* keys with no TTL or a TTL > 27h are force-expired to 60 s;
* the recycler is idempotent — running twice on a clean store still
  returns ``rows_touched == 0``.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest

from core.maintenance.caps import recycle_caps


@pytest.fixture
async def redis_client() -> AsyncIterator[Any]:
    fakeredis = pytest.importorskip("fakeredis")
    client = fakeredis.aioredis.FakeRedis()
    yield client
    await client.aclose()


async def test_noop_when_ttls_valid(redis_client: Any) -> None:
    """50 healthy keys → recycler scans them all, mutates none."""
    for i in range(50):
        await redis_client.set(
            f"hireex:cap:user-{i}:2026-04-25:score.rescore",
            0,
            ex=3600,
        )

    stats = await recycle_caps(redis_client)

    assert stats.keys_scanned == 50
    assert stats.rows_touched == 0


async def test_force_expires_orphan(redis_client: Any) -> None:
    """A key without a TTL is force-expired to 60 s."""
    key = "hireex:cap:userX:2026-04-25:agent.start"
    await redis_client.set(key, 0)
    await redis_client.persist(key)
    assert await redis_client.ttl(key) == -1

    stats = await recycle_caps(redis_client)

    assert stats.rows_touched == 1
    ttl = await redis_client.ttl(key)
    # Force-expire window is 60s; a tick of slack covers the call cost.
    assert 0 < ttl <= 60


async def test_force_expires_overlong_ttl(redis_client: Any) -> None:
    """A key with TTL > 27h is force-expired."""
    key = "hireex:cap:userY:2026-04-25:score.rescore"
    # 48h > 86400 + 3600 cap.
    await redis_client.set(key, 0, ex=48 * 3600)

    stats = await recycle_caps(redis_client)

    assert stats.rows_touched == 1
    assert 0 < (await redis_client.ttl(key)) <= 60


async def test_idempotent_after_one_pass(redis_client: Any) -> None:
    """Once orphans are burned-in, a second pass is a no-op."""
    key = "hireex:cap:userZ:2026-04-25:query.create"
    await redis_client.set(key, 0)
    await redis_client.persist(key)

    first = await recycle_caps(redis_client)
    second = await recycle_caps(redis_client)

    assert first.rows_touched == 1
    assert second.rows_touched == 0
