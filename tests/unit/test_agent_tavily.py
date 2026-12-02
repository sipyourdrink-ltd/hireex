"""Unit tests for the A-13 Tavily ``web_search`` adapter.

All HTTP traffic is mocked with ``respx``. The Redis cache is replaced
with a dict-backed fake so the cache-hit / cache-miss paths are
exercised without a live Redis. The A-05 :class:`TokenBucket` is
stubbed when the test needs to assert rate-limit behaviour; elsewhere
it is permissive (returns ``True``) so the adapter's other paths are
not gated on Redis.
"""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest
import respx

from core.agents.adapters import tavily as tavily_mod
from core.agents.adapters.tavily import TavilyUnavailable, TavilyWebSearch
from core.agents.adapters.web_search import (
    WebSearchResult,
    get_enabled_web_search,
)
from core.agents.config import AgentConfig, AgentTools

pytestmark = pytest.mark.asyncio


# --------------------------------------------------------------------------- #
# Fixtures.
# --------------------------------------------------------------------------- #


class _FakeRedisClient:
    """Minimal dict-backed Redis client covering ``get`` / ``set`` / ``delete``.

    MT-595: ``set`` honours ``nx=True`` (returns ``None`` when the key
    already exists) so the single-flight helper's lock acquisition path
    is exercised end-to-end against this fake.
    """

    def __init__(self) -> None:
        self.store: dict[str, str] = {}

    async def get(self, key: str) -> bytes | None:
        val = self.store.get(key)
        return val.encode() if val is not None else None

    async def set(
        self,
        key: str,
        value: str,
        ex: int | None = None,
        nx: bool = False,
    ) -> bool | None:
        # ``ex`` is accepted for signature parity; TTL is irrelevant in-mem.
        del ex
        if nx and key in self.store:
            return None
        self.store[key] = value
        return True

    async def delete(self, *keys: str) -> int:
        removed = 0
        for k in keys:
            if k in self.store:
                del self.store[k]
                removed += 1
        return removed


class _PermissiveBucket:
    """Stand-in ``TokenBucket`` that always grants a token."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, int, float]] = []

    async def acquire(
        self,
        key: str,
        capacity: int | None = None,
        refill_per_second: float | None = None,
    ) -> bool:
        self.calls.append((key, int(capacity or 0), float(refill_per_second or 0.0)))
        return True


class _DenyingBucket:
    """``TokenBucket`` that denies after ``allow_first`` takes."""

    def __init__(self, allow_first: int = 1) -> None:
        self._remaining = allow_first
        self.calls = 0

    async def acquire(
        self,
        key: str,
        capacity: int | None = None,
        refill_per_second: float | None = None,
    ) -> bool:
        del key, capacity, refill_per_second
        self.calls += 1
        if self._remaining > 0:
            self._remaining -= 1
            return True
        return False


@pytest.fixture
def fake_redis(monkeypatch: pytest.MonkeyPatch) -> _FakeRedisClient:
    """Point the Tavily module at an in-memory Redis-shaped fake.

    MT-595: also flips ``_cache.connected = True`` so the single-flight
    helper exercises its lock + write path against this fake instead of
    falling through to ``compute_fn`` directly (the degraded path).
    """
    client = _FakeRedisClient()
    monkeypatch.setattr(tavily_mod._cache, "client", client)
    monkeypatch.setattr(tavily_mod._cache, "connected", True)
    return client


def _tavily_body(n: int) -> dict[str, object]:
    return {
        "results": [
            {
                "title": f"Result {i}",
                "url": f"https://example.com/{i}",
                "content": f"Snippet {i}",
                "score": 1.0 - (i * 0.1),
            }
            for i in range(n)
        ],
    }


# --------------------------------------------------------------------------- #
# Behaviour tests.
# --------------------------------------------------------------------------- #


@respx.mock
async def test_search_happy_path_returns_parsed_results(
    fake_redis: _FakeRedisClient,
) -> None:
    """Tavily returns 5 rows; adapter parses them into ``WebSearchResult``."""
    del fake_redis  # fixture side-effect
    route = respx.post("https://api.tavily.com/search").mock(
        return_value=httpx.Response(200, json=_tavily_body(5)),
    )
    tool = TavilyWebSearch(api_key="key", bucket=_PermissiveBucket())
    try:
        results = await tool.search("senior python engineer")
    finally:
        await tool._client.aclose()

    assert len(results) == 5
    assert all(isinstance(r, WebSearchResult) for r in results)
    assert results[0].title == "Result 0"
    assert results[0].url == "https://example.com/0"
    assert results[0].snippet == "Snippet 0"
    assert results[0].score == pytest.approx(1.0)
    assert route.call_count == 1


def test_missing_api_key_raises_tavily_unavailable() -> None:
    """Empty key in the ctor is rejected with ``TavilyUnavailable``."""
    with pytest.raises(TavilyUnavailable):
        TavilyWebSearch(api_key="")
    with pytest.raises(TavilyUnavailable):
        TavilyWebSearch(api_key=None)


def test_get_enabled_web_search_returns_none_when_disabled() -> None:
    """Toggle-off config yields ``None`` from the resolver."""
    cfg = AgentConfig(tools=AgentTools(tavily_enabled=False))
    assert get_enabled_web_search(cfg) is None

    # Enabled but no key also short-circuits to ``None`` without ctor call.
    cfg = AgentConfig(
        tools=AgentTools(tavily_enabled=True, tavily_api_key=None),
    )
    assert get_enabled_web_search(cfg) is None


@respx.mock
async def test_http_500_returns_empty_list(fake_redis: _FakeRedisClient) -> None:
    """A 500 from Tavily degrades to ``[]`` without raising."""
    del fake_redis
    respx.post("https://api.tavily.com/search").mock(
        return_value=httpx.Response(500),
    )
    tool = TavilyWebSearch(api_key="key", bucket=_PermissiveBucket())
    try:
        results = await tool.search("q")
    finally:
        await tool._client.aclose()

    assert results == []


@respx.mock
async def test_http_429_returns_empty_list(fake_redis: _FakeRedisClient) -> None:
    """A 429 from Tavily degrades to ``[]`` without raising."""
    del fake_redis
    respx.post("https://api.tavily.com/search").mock(
        return_value=httpx.Response(429),
    )
    tool = TavilyWebSearch(api_key="key", bucket=_PermissiveBucket())
    try:
        results = await tool.search("q")
    finally:
        await tool._client.aclose()

    assert results == []


@respx.mock
async def test_cache_hit_skips_http(fake_redis: _FakeRedisClient) -> None:
    """A pre-seeded cache row short-circuits the HTTP path."""
    cached = [
        WebSearchResult(
            title="Cached",
            url="https://example.com/cached",
            snippet="From cache",
            score=0.9,
        ),
    ]
    key = TavilyWebSearch._cache_key("same-query")
    fake_redis.store[key] = json.dumps([row.model_dump() for row in cached])

    route = respx.post("https://api.tavily.com/search").mock(
        return_value=httpx.Response(500),
    )
    tool = TavilyWebSearch(api_key="key", bucket=_PermissiveBucket())
    try:
        results = await tool.search("same-query")
    finally:
        await tool._client.aclose()

    assert len(results) == 1
    assert results[0].title == "Cached"
    assert route.call_count == 0


async def test_domain_rate_limit_returns_empty(
    fake_redis: _FakeRedisClient,
) -> None:
    """Bucket denial skips the HTTP call and returns ``[]``."""
    del fake_redis
    bucket = _DenyingBucket(allow_first=0)
    tool = TavilyWebSearch(api_key="key", bucket=bucket)

    # respx is not activated — a stray HTTP call would raise, proving we
    # never hit the wire once the bucket denies.
    try:
        results = await tool.search("q")
    finally:
        await tool._client.aclose()

    assert results == []
    assert bucket.calls == 1


async def test_repeated_calls_throttled_by_bucket(
    fake_redis: _FakeRedisClient,
) -> None:
    """10 rapid calls with a 1-qps bucket produce exactly 1 HTTP call."""
    bucket = _DenyingBucket(allow_first=1)
    tool = TavilyWebSearch(api_key="key", bucket=bucket)

    with respx.mock(base_url="https://api.tavily.com") as mock:
        route = mock.post("/search").mock(
            return_value=httpx.Response(200, json=_tavily_body(1)),
        )
        try:
            outputs = await asyncio.gather(
                *(tool.search(f"q-{i}") for i in range(10)),
            )
        finally:
            await tool._client.aclose()

    # Exactly one call escaped the bucket.
    assert route.call_count == 1
    # Exactly one gather arm produced results; the rest got ``[]``.
    non_empty = [o for o in outputs if o]
    assert len(non_empty) == 1
    # All 10 attempts consulted the bucket.
    assert bucket.calls == 10
    # Cache was populated for the one lucky query.
    assert any(key.startswith("agent:tavily:q:") for key in fake_redis.store)


@respx.mock
async def test_timeout_returns_empty(fake_redis: _FakeRedisClient) -> None:
    """A transport-level timeout returns ``[]`` without raising."""
    del fake_redis
    respx.post("https://api.tavily.com/search").mock(
        side_effect=httpx.ReadTimeout("simulated 31s timeout"),
    )
    tool = TavilyWebSearch(api_key="key", bucket=_PermissiveBucket())
    try:
        results = await tool.search("q")
    finally:
        await tool._client.aclose()

    assert results == []
