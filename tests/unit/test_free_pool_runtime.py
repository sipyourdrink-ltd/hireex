"""Unit tests for :mod:`core.llm.free_pool.runtime` (MT-941/2).

Exercises :func:`get_free_chain` across every fallback rung in the
ladder:

* (a) Redis happy path — five qualified slugs in cache → returns them.
* (b) Redis miss — no key → MT-939 hardcoded chain.
* (c) Corrupt JSON / wrong shape → MT-939 hardcoded chain.
* (d) Too few slugs (< 3) → MT-939 hardcoded chain.
* (e) Redis unreachable / connect error → MT-939 hardcoded chain.
* (f) In-process cache hits within the 30 s TTL.

The tests inject a ``FakeRedis`` stub via the ``redis_client`` keyword
argument so production Redis is never touched. The module-level
in-process cache is reset between cases via the
``_reset_local_cache`` test hook.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from core.llm.free_pool import runtime as free_pool_runtime
from core.llm.free_pool.runtime import (
    _CACHE_KEY,
    _HARDCODED_CHAIN,
    _LOCAL_CACHE_TTL_S,
    _MIN_POOL_SIZE,
    get_free_chain,
)


class _FakeRedis:
    """Async stub mirroring the surface :func:`get_free_chain` consumes.

    Tracks ``connect`` + ``get_json`` call counts so the cache-hit case
    can assert that subsequent calls within the TTL window do NOT hit
    Redis.
    """

    def __init__(
        self,
        *,
        payload: Any | None = None,
        raise_on_get: BaseException | None = None,
        raise_on_connect: BaseException | None = None,
    ) -> None:
        self._payload = payload
        self._raise_on_get = raise_on_get
        self._raise_on_connect = raise_on_connect
        self.get_json_calls: list[str] = []
        self.connect_calls: int = 0

    async def connect(self) -> None:
        self.connect_calls += 1
        if self._raise_on_connect is not None:
            raise self._raise_on_connect

    async def get_json(self, key: str) -> Any | None:
        self.get_json_calls.append(key)
        if self._raise_on_get is not None:
            raise self._raise_on_get
        return self._payload


@pytest.fixture(autouse=True)
def _reset_module_cache() -> None:
    """Drop the in-process cache between every test case.

    ``get_free_chain`` keeps a 30 s LRU; without this fixture the first
    test in a module would warm the cache and mask later branches.
    """
    free_pool_runtime._reset_local_cache()
    yield
    free_pool_runtime._reset_local_cache()


# ---------------------------------------------------------------------------
# (a) Redis happy path
# ---------------------------------------------------------------------------


def test_redis_happy_path_returns_cached_slugs() -> None:
    """Five qualified slugs in cache → runtime returns them verbatim."""
    cached = [
        "vendor-a/model-1:free",
        "vendor-b/model-2:free",
        "vendor-c/model-3:free",
        "vendor-d/model-4:free",
        "vendor-e/model-5:free",
    ]
    fake = _FakeRedis(
        payload={
            "slugs": cached,
            "computed_at": "2026-04-30T19:23:00Z",
            "candidates_seen": 15,
            "qualified_count": 7,
            "discarded": [],
        },
    )
    result = asyncio.run(get_free_chain(redis_client=fake))
    assert result == cached
    assert fake.get_json_calls == [_CACHE_KEY]


def test_redis_happy_path_returns_independent_copy() -> None:
    """Mutating the returned list MUST NOT poison the in-process cache."""
    cached = [
        "vendor-a/model-1:free",
        "vendor-b/model-2:free",
        "vendor-c/model-3:free",
    ]
    fake = _FakeRedis(payload={"slugs": cached})
    first = asyncio.run(get_free_chain(redis_client=fake))
    first.append("trojan/horse:free")
    second = asyncio.run(get_free_chain(redis_client=fake))
    # Subsequent call hits the in-process cache; the trojan entry must
    # NOT have leaked through.
    assert second == cached
    assert "trojan/horse:free" not in second


# ---------------------------------------------------------------------------
# (b) Redis miss — key not present
# ---------------------------------------------------------------------------


def test_missing_key_falls_back_to_hardcoded_chain() -> None:
    """Worker has not run yet (or TTL expired) → MT-939 floor wins."""
    fake = _FakeRedis(payload=None)
    result = asyncio.run(get_free_chain(redis_client=fake))
    assert tuple(result) == _HARDCODED_CHAIN


# ---------------------------------------------------------------------------
# (c) Corrupt JSON / wrong shape
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "payload",
    [
        # Missing the slugs key entirely.
        {"computed_at": "2026-04-30T19:23:00Z"},
        # slugs is the wrong type.
        {"slugs": "not-a-list"},
        # slugs entry is the wrong type (worker contract is list[str]).
        {"slugs": [1, 2, 3, 4, 5]},
        # Empty string in the slug list — treat as corrupt.
        {"slugs": ["a/b:free", "", "c/d:free"]},
        # Non-dict payload (e.g. an array landed in the cache).
        ["not", "a", "dict"],
        # Bare string — definitely not a payload.
        "totally garbage",
    ],
)
def test_corrupt_payload_falls_back_to_hardcoded_chain(
    payload: Any,
) -> None:
    """Any malformed payload shape must fall through to the floor."""
    fake = _FakeRedis(payload=payload)
    result = asyncio.run(get_free_chain(redis_client=fake))
    assert tuple(result) == _HARDCODED_CHAIN


# ---------------------------------------------------------------------------
# (d) Too few slugs
# ---------------------------------------------------------------------------


def test_underfilled_pool_falls_back_to_hardcoded_chain() -> None:
    """``len(slugs) < _MIN_POOL_SIZE`` → fall back to the warm floor."""
    # Two qualified models — one short of the qualification floor.
    fake = _FakeRedis(
        payload={
            "slugs": ["vendor-a/model-1:free", "vendor-b/model-2:free"],
            "computed_at": "2026-04-30T19:23:00Z",
            "qualified_count": 2,
        },
    )
    result = asyncio.run(get_free_chain(redis_client=fake))
    assert tuple(result) == _HARDCODED_CHAIN


def test_exactly_min_pool_size_is_accepted() -> None:
    """Boundary case: exactly :data:`_MIN_POOL_SIZE` slugs flows through."""
    cached = ["vendor-a/m:free", "vendor-b/m:free", "vendor-c/m:free"]
    assert len(cached) == _MIN_POOL_SIZE
    fake = _FakeRedis(payload={"slugs": cached})
    result = asyncio.run(get_free_chain(redis_client=fake))
    assert result == cached


def test_empty_slugs_list_falls_back() -> None:
    """``slugs=[]`` → fall back, not return an empty chain."""
    fake = _FakeRedis(payload={"slugs": []})
    result = asyncio.run(get_free_chain(redis_client=fake))
    assert tuple(result) == _HARDCODED_CHAIN


# ---------------------------------------------------------------------------
# (e) Redis unreachable / connect error
# ---------------------------------------------------------------------------


def test_connect_error_falls_back() -> None:
    """``connect`` raising → treat as Redis unreachable."""
    fake = _FakeRedis(
        payload={"slugs": ["this", "should", "never", "be", "seen"]},
        raise_on_connect=ConnectionError("broken pipe"),
    )
    result = asyncio.run(get_free_chain(redis_client=fake))
    assert tuple(result) == _HARDCODED_CHAIN


def test_get_json_error_falls_back() -> None:
    """``get_json`` raising → treat as Redis unreachable."""
    fake = _FakeRedis(raise_on_get=RuntimeError("redis dropped"))
    result = asyncio.run(get_free_chain(redis_client=fake))
    assert tuple(result) == _HARDCODED_CHAIN


def test_no_redis_client_and_helper_unavailable_falls_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When the global cache helper module fails to import, fall back."""
    real_import = __import__

    def _fail_import(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "core.cache.redis_helper":
            raise ImportError("simulated import failure")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr("builtins.__import__", _fail_import)
    result = asyncio.run(get_free_chain())
    assert tuple(result) == _HARDCODED_CHAIN


# ---------------------------------------------------------------------------
# (f) In-process cache hits within TTL
# ---------------------------------------------------------------------------


def test_cache_hit_within_ttl_skips_redis() -> None:
    """Two calls inside the TTL window → only one Redis get."""
    cached = ["a/m:free", "b/m:free", "c/m:free", "d/m:free", "e/m:free"]
    fake = _FakeRedis(payload={"slugs": cached})
    first = asyncio.run(get_free_chain(redis_client=fake))
    second = asyncio.run(get_free_chain(redis_client=fake))
    assert first == cached
    assert second == cached
    # Second call MUST NOT have hit Redis again.
    assert fake.get_json_calls == [_CACHE_KEY]


def test_cache_expires_after_ttl(monkeypatch: pytest.MonkeyPatch) -> None:
    """After the TTL window, the next call hits Redis again."""
    cached_first = [
        "first/a:free",
        "first/b:free",
        "first/c:free",
        "first/d:free",
        "first/e:free",
    ]
    cached_second = [
        "second/a:free",
        "second/b:free",
        "second/c:free",
    ]
    fake = _FakeRedis(payload={"slugs": cached_first})

    pinned = {"now": 1000.0}

    def _now() -> float:
        return pinned["now"]

    monkeypatch.setattr(free_pool_runtime.time, "monotonic", _now)
    result = asyncio.run(get_free_chain(redis_client=fake))
    assert result == cached_first

    # Advance the clock past the TTL; flip the payload to a fresh set
    # so we can prove Redis was re-read.
    pinned["now"] += _LOCAL_CACHE_TTL_S + 1.0
    fake._payload = {"slugs": cached_second}
    second = asyncio.run(get_free_chain(redis_client=fake))
    assert second == cached_second
    # Two Redis reads, one before the TTL expiry and one after.
    assert fake.get_json_calls == [_CACHE_KEY, _CACHE_KEY]


def test_fallback_path_is_also_cached(monkeypatch: pytest.MonkeyPatch) -> None:
    """A fallback result is cached so repeated misses do not hammer Redis.

    When Redis returns ``None`` and we serve the hardcoded chain, the
    next call inside the TTL window must hit the in-process cache and
    NOT reach Redis again. Without this guard a long Redis outage would
    turn ``get_free_chain`` into a per-request Redis poll.
    """
    fake = _FakeRedis(payload=None)
    pinned = {"now": 5000.0}
    monkeypatch.setattr(
        free_pool_runtime.time, "monotonic", lambda: pinned["now"]
    )
    first = asyncio.run(get_free_chain(redis_client=fake))
    second = asyncio.run(get_free_chain(redis_client=fake))
    assert tuple(first) == _HARDCODED_CHAIN
    assert tuple(second) == _HARDCODED_CHAIN
    # One Redis read total — the fallback was reused from cache.
    assert fake.get_json_calls == [_CACHE_KEY]


# ---------------------------------------------------------------------------
# Hardcoded-chain pin: catches drift against MT-939
# ---------------------------------------------------------------------------


def test_hardcoded_chain_matches_mt939_contract() -> None:
    """The runtime's fallback list MUST stay in lock-step with MT-939.

    If this assertion fails, the deploy ladder has drifted: either the
    fallback chain in :data:`core.config.AgentLLMSettings.fallback_chain`
    was updated without bumping :data:`_HARDCODED_CHAIN`, or vice
    versa. Both lists are sourced from the same MT-939 ranking and
    must match.
    """
    expected = (
        "openai/gpt-oss-120b:free",
        "inclusionai/ling-2.6-1t:free",
        "tencent/hy3-preview:free",
        "nvidia/nemotron-3-super-120b-a12b:free",
        "z-ai/glm-4.5-air:free",
    )
    assert expected == _HARDCODED_CHAIN
