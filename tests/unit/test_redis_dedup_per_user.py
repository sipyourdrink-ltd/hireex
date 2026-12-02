"""MT-118 unit tests: redis content-hash key is tenant-scoped.

`job_hashes:<source>` was shared across every tenant, so Alice's
warmed cache poisoned Bob's first ingest cycle (every fresh row
flagged as content-duplicate → empty shortlist on day 1).

These tests pin the new key shape and the per-user isolation contract.
"""

from __future__ import annotations

import pytest

from core.cache.redis_helper import RedisCache


def test_legacy_key_for_zero_arg() -> None:
    """No `user_id` → legacy `job_hashes:<source>` key for back-compat."""
    assert RedisCache._hashes_key("linkedin") == "job_hashes:linkedin"


def test_per_user_key_includes_user_id() -> None:
    """A `user_id` slots between the namespace prefix and the source."""
    key = RedisCache._hashes_key("linkedin", user_id="alice@example.com")
    assert key == "job_hashes:alice@example.com:linkedin"


def test_alice_and_bob_get_different_keys() -> None:
    """Two tenants on the same source must hash to disjoint Redis keys."""
    a = RedisCache._hashes_key("jobspy_indeed", user_id="alice@example.com")
    b = RedisCache._hashes_key("jobspy_indeed", user_id="bob@example.com")
    assert a != b


class _FakeAsyncClient:
    """Minimal async stub for `RedisCache` writes."""

    def __init__(self) -> None:
        self.added: dict[str, set[str]] = {}
        self.expires: dict[str, int] = {}

    async def sadd(self, key: str, *members: str) -> int:
        self.added.setdefault(key, set()).update(members)
        return len(members)

    async def expire(self, key: str, ttl: int) -> bool:
        self.expires[key] = ttl
        return True

    async def smembers(self, key: str) -> set[bytes]:
        return {m.encode() for m in self.added.get(key, set())}


@pytest.mark.asyncio
async def test_per_user_isolation_on_cache_then_lookup() -> None:
    """Alice's cached set must NOT appear in Bob's `get_existing_job_hashes`."""
    cache = RedisCache()
    cache.client = _FakeAsyncClient()  # type: ignore[assignment]
    cache.connected = True

    alice_jobs = [{"title": "Senior MLE", "company": "Acme", "location": "Remote"}]
    bob_jobs = [{"title": "Senior MLE", "company": "Globex", "location": "Remote"}]

    await cache.cache_job_hashes(
        "jobspy_indeed",
        alice_jobs,
        ttl=900,
        user_id="alice@example.com",
    )
    await cache.cache_job_hashes(
        "jobspy_indeed",
        bob_jobs,
        ttl=900,
        user_id="bob@example.com",
    )

    a_set = await cache.get_existing_job_hashes(
        "jobspy_indeed",
        user_id="alice@example.com",
    )
    b_set = await cache.get_existing_job_hashes(
        "jobspy_indeed",
        user_id="bob@example.com",
    )

    assert a_set
    assert b_set
    assert a_set.isdisjoint(b_set), (
        "Alice's content hashes leaked into Bob's lookup; the per-user "
        "key isolation regressed."
    )
