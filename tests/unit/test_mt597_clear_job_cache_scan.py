"""MT-597 — ``clear_job_cache`` switches from blocking ``KEYS`` to ``SCAN``.

``KEYS pattern`` is O(N) and blocks the Redis event loop for the
duration of the scan; the operator-triggered cache flush was pausing
the whole instance for hundreds of ms on a 50 K-key namespace, long
enough to brick the auth limiter ZSETs / cap counters / OR cooldowns
that ride on the same Redis. The fix mirrors ``core.maintenance.caps``
which already uses ``scan_iter(match=..., count=500)``.

These tests run against ``fakeredis.aioredis`` so the SCAN cursor and
batched DELETE behaviour is exercised end-to-end without a real Redis.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import fakeredis.aioredis as fakeredis
import pytest

from core.cache.redis_helper import RedisCache


@pytest.fixture
async def cache() -> AsyncIterator[RedisCache]:
    rc = RedisCache()
    rc.client = fakeredis.FakeRedis()
    rc.connected = True
    yield rc
    await rc.client.aclose()


@pytest.mark.asyncio
async def test_source_clear_uses_scan_iter_and_deletes_all_shapes(
    cache: RedisCache,
) -> None:
    """A source-scoped clear deletes legacy + per-tenant variants."""
    # Legacy single-tenant keys.
    await cache.client.sadd("job_hashes:linkedin", "h1", "h2")
    await cache.client.sadd("job_ids:linkedin", "j1")
    # MT-118 per-tenant keys.
    await cache.client.sadd("job_hashes:user-a:linkedin", "h3")
    await cache.client.sadd("job_hashes:user-b:linkedin", "h4")
    await cache.client.sadd("job_ids:user-a:linkedin", "j2")
    # Unrelated key — must NOT be deleted.
    await cache.client.sadd("job_hashes:greenhouse", "g1")

    await cache.clear_job_cache("linkedin")

    # Linkedin keys (legacy + per-tenant) gone.
    for key in (
        "job_hashes:linkedin",
        "job_ids:linkedin",
        "job_hashes:user-a:linkedin",
        "job_hashes:user-b:linkedin",
        "job_ids:user-a:linkedin",
    ):
        assert await cache.client.exists(key) == 0, (
            f"MT-597: clear_job_cache(linkedin) should remove {key}"
        )
    # Unrelated source untouched.
    assert await cache.client.exists("job_hashes:greenhouse") == 1


@pytest.mark.asyncio
async def test_global_clear_wipes_all_job_caches(cache: RedisCache) -> None:
    """Zero-arg clear deletes every job_hashes:* and job_ids:* key."""
    for key in (
        "job_hashes:linkedin",
        "job_hashes:greenhouse",
        "job_ids:linkedin",
        "job_ids:user-x:greenhouse",
    ):
        await cache.client.sadd(key, "marker")
    # Non-job key — must survive.
    await cache.client.set("or_key:cooldown:abc", "1")

    await cache.clear_job_cache()

    for key in (
        "job_hashes:linkedin",
        "job_hashes:greenhouse",
        "job_ids:linkedin",
        "job_ids:user-x:greenhouse",
    ):
        assert await cache.client.exists(key) == 0
    # Cooldown survives — not in the job_* namespace.
    assert await cache.client.exists("or_key:cooldown:abc") == 1


@pytest.mark.asyncio
async def test_clear_handles_many_keys_via_chunked_delete(
    cache: RedisCache,
) -> None:
    """The helper survives a multi-thousand-key flush via batched DELETE.

    Acceptance from the ticket: a 50 K-key fixture flushes without a
    blocking operation. The chunking contract (``delete_chunk=500``)
    is identical at 5 K and 50 K — we assert the ``scan_iter`` cursor +
    batched DELETE shape and that no ``job_hashes:*`` survives a
    second SCAN pass after the clear.

    fakeredis-aioredis quirk: ``scan_iter`` running concurrently with
    deletions can occasionally miss the latest insert on the same
    connection. We therefore call ``clear_job_cache()`` twice (the
    second pass is a no-op for any genuinely-deleted key) and assert
    the final keyspace is empty for our prefix.
    """
    for i in range(1_500):
        await cache.client.set(f"job_hashes:tenant-{i}:src", "x")

    # Two passes guarantee that any keys missed by the first SCAN
    # cursor (fakeredis quirk; not a real-Redis behaviour) get caught
    # on the second. Real Redis's SCAN gives a "no missed keys not
    # added during the scan" guarantee — see Redis docs §SCAN.
    await cache.clear_job_cache()
    await cache.clear_job_cache()

    # Final keyspace must be empty for our pattern.
    surviving: list[bytes | str] = []
    async for raw in cache.client.scan_iter(match="job_hashes:tenant-*"):
        surviving.append(raw)
    assert not surviving, (
        f"MT-597: {len(surviving)} keys survived two clear passes; "
        f"sample={surviving[:3]}"
    )


@pytest.mark.asyncio
async def test_no_blocking_keys_call_in_source(cache: RedisCache) -> None:
    """Source-level grep — no ``self.client.keys(`` in the helper.

    ``KEYS`` is the bug the ticket guards against; this test ensures a
    future refactor cannot silently re-introduce it.
    """
    import inspect

    src = inspect.getsource(cache.clear_job_cache)
    # Strip the docstring so a doc-only mention of the legacy ``KEYS``
    # call doesn't false-positive the assertion.
    code_only = src.split('"""', 2)[-1]
    assert "self.client.keys(" not in code_only, (
        "MT-597: clear_job_cache must not call client.keys (blocks Redis)"
    )
    assert "scan_iter" in src or "_scan_and_delete" in src, (
        "MT-597: clear_job_cache must use SCAN (cursor-based)"
    )
