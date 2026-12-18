"""Normal single-flight behavior against the suite's disposable Redis service.

Each case owns a random namespace and removes only its two keys. The ordinary
suite service guard also applies when this module runs through stdlib unittest.
"""

from __future__ import annotations

import os
import unittest
from uuid import uuid4

import redis.asyncio as redis
from core.cache.redis_helper import RedisCache

from _service_guard import find_host_services, refusal_message


class CacheLeaseTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        hits = find_host_services(os.environ)
        if hits:
            raise RuntimeError(refusal_message(hits))
        self.client = redis.from_url(os.environ.get("REDIS_URL", "redis://localhost:6379"))
        await self.client.ping()
        self.key = f"hireex:test:cache-lease:{uuid4().hex}"
        self.cache = RedisCache()
        self.cache.client = self.client
        self.cache.connected = True

    async def asyncTearDown(self) -> None:
        await self.client.delete(self.key, self.key + ":lock")
        await self.client.aclose()

    async def test_computed_value_is_cached_and_lease_released(self) -> None:
        calls = 0

        async def compute() -> dict[str, int]:
            nonlocal calls
            calls += 1
            self.assertIsNotNone(await self.client.get(self.key + ":lock"))
            return {"value": 7}

        self.assertEqual(await self.cache.single_flight(self.key, 60, compute), {"value": 7})
        self.assertEqual(await self.cache.single_flight(self.key, 60, compute), {"value": 7})
        self.assertEqual(calls, 1)
        self.assertIsNone(await self.client.get(self.key + ":lock"))
        self.assertGreater(await self.client.ttl(self.key), 0)

    async def test_declined_cache_value_releases_lease_without_storing(self) -> None:
        async def compute() -> list[str]:
            return []

        self.assertEqual(
            await self.cache.single_flight(self.key, 60, compute, cache_predicate=bool), []
        )
        self.assertIsNone(await self.client.get(self.key))
        self.assertIsNone(await self.client.get(self.key + ":lock"))

    async def test_separate_computations_receive_distinct_lease_tokens(self) -> None:
        tokens: list[bytes | None] = []

        async def compute() -> list[str]:
            tokens.append(await self.client.get(self.key + ":lock"))
            return []

        for _ in range(2):
            await self.cache.single_flight(self.key, 60, compute, cache_predicate=bool)
        self.assertEqual(len(tokens), 2)
        self.assertTrue(all(tokens))
        self.assertNotEqual(tokens[0], tokens[1])

    async def test_compute_exception_propagates_and_releases_owned_lease(self) -> None:
        async def compute() -> str:
            raise ValueError("synthetic compute failure")

        with self.assertRaisesRegex(ValueError, "synthetic compute failure"):
            await self.cache.single_flight(self.key, 60, compute)
        self.assertIsNone(await self.client.get(self.key))
        self.assertIsNone(await self.client.get(self.key + ":lock"))
