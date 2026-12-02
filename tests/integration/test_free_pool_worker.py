"""Integration tests for :mod:`core.maintenance.free_pool_worker` (MT-941).

End-to-end coverage with mocked OR HTTP traffic + ``fakeredis``:

* Happy-path round writes the JSON contract under
  ``free_model_pool:v2`` with the expected schema.
* Underqualified round (qualified < 3) does NOT clobber the previous
  Redis value and increments the streak counter.
* SETNX advisory lock prevents two replicas from double-probing
  in a parallel run.
* Sentry alert fires after exactly three consecutive bad rounds.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx
import pytest
import respx

from core.cache import redis_helper
from core.llm.backends import openrouter as backend_mod
from core.llm.free_pool import discover as discover_mod
from core.llm.free_pool import probe as probe_mod
from core.llm.free_pool.probe import ProbeResult
from core.maintenance import free_pool_worker as worker_mod
from core.maintenance.free_pool_worker import (
    POOL_CACHE_KEY,
    POOL_TTL_SECONDS,
    UNDERQUALIFIED_KEY,
    run_free_pool_swap,
)


_OR_MODELS_URL = "https://openrouter.ai/api/v1/models"


def _model(slug: str) -> dict:
    return {
        "id": slug,
        "name": slug,
        "pricing": {"prompt": "0", "completion": "0"},
    }


@pytest.fixture
async def fake_redis() -> Any:
    """Return a fresh ``fakeredis.aioredis.FakeRedis`` per test."""
    fakeredis = pytest.importorskip("fakeredis")
    client = fakeredis.aioredis.FakeRedis()
    try:
        yield client
    finally:
        await client.aclose()


@pytest.fixture(autouse=True)
def _neutralize_user_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(backend_mod, "load_user_settings", lambda *a, **k: {})


@pytest.fixture(autouse=True)
def _or_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-master-key")
    monkeypatch.setenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1")


@pytest.fixture(autouse=True)
def _clear_discover_cache() -> None:
    discover_mod._reset_cache_for_tests()
    yield
    discover_mod._reset_cache_for_tests()


# ---------------------------------------------------------------------
# End-to-end probe stubs.
#
# Replace the three real probe coroutines so the test does not need
# to mock the OR ``/chat/completions`` endpoint -- the per-probe
# behaviour is already covered in test_free_pool_probe. Here we focus
# on the worker glue (Redis swap, lock, alert).
# ---------------------------------------------------------------------
def _ok(latency: int = 100) -> ProbeResult:
    return ProbeResult(success=True, latency_ms=latency, error=None)


def _fail() -> ProbeResult:
    return ProbeResult(success=False, latency_ms=30000, error="shape")


def _patch_probes(
    monkeypatch: pytest.MonkeyPatch,
    *,
    pass_slugs: set[str],
) -> None:
    """Force every probe to pass for ``pass_slugs`` and fail otherwise."""

    async def _maybe_pass(model: str) -> ProbeResult:
        return _ok() if model in pass_slugs else _fail()

    # Patch the names that ``rank_pool`` pulls in via its default
    # arguments at import time. ``rank.rank_pool`` reads its defaults
    # at call time only when no override is passed, so monkeypatching
    # the names in :mod:`core.llm.free_pool.rank` is necessary.
    from core.llm.free_pool import rank as rank_mod

    monkeypatch.setattr(rank_mod, "probe_extractor", _maybe_pass)
    monkeypatch.setattr(rank_mod, "probe_scorer", _maybe_pass)
    monkeypatch.setattr(rank_mod, "probe_archetype", _maybe_pass)


# ---------------------------------------------------------------------
# Tests.
# ---------------------------------------------------------------------
@pytest.mark.asyncio
@respx.mock
async def test_worker_writes_pool_on_happy_round(
    fake_redis: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A clean round writes ``free_model_pool:v2`` with the locked schema."""
    catalog = {
        "data": [_model(f"free/m{i}:free") for i in range(5)],
    }
    respx.get(_OR_MODELS_URL).mock(
        return_value=httpx.Response(200, json=catalog),
    )
    pass_slugs = {f"free/m{i}:free" for i in range(5)}
    _patch_probes(monkeypatch, pass_slugs=pass_slugs)

    payload = await run_free_pool_swap(redis_client=fake_redis, discover_limit=15)

    assert payload is not None
    raw = await fake_redis.get(POOL_CACHE_KEY)
    assert raw is not None
    body = json.loads(raw)
    # Schema lock: every key in the contract is present.
    assert set(body) == {
        "slugs",
        "computed_at",
        "candidates_seen",
        "qualified_count",
        "discarded",
    }
    assert body["candidates_seen"] == 5
    assert body["qualified_count"] == 5
    # Pool is capped at 5.
    assert len(body["slugs"]) == 5
    assert all(slug in pass_slugs for slug in body["slugs"])
    # TTL landed.
    ttl = await fake_redis.ttl(POOL_CACHE_KEY)
    assert 0 < ttl <= POOL_TTL_SECONDS


@pytest.mark.asyncio
@respx.mock
async def test_worker_skips_swap_on_underqualified_round(
    fake_redis: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """qualified < 3 -> previous Redis value stays + counter increments."""
    # Pre-seed a "previous" pool that the bad round must NOT clobber.
    seed = json.dumps({"slugs": ["prev:free"], "computed_at": "x"})
    await fake_redis.set(POOL_CACHE_KEY, seed)

    catalog = {"data": [_model(f"free/m{i}:free") for i in range(5)]}
    respx.get(_OR_MODELS_URL).mock(
        return_value=httpx.Response(200, json=catalog),
    )
    # Only 2 slugs pass -> qualified < _MIN_QUALIFIED (3).
    _patch_probes(monkeypatch, pass_slugs={"free/m0:free", "free/m1:free"})

    payload = await run_free_pool_swap(redis_client=fake_redis, discover_limit=15)

    assert payload is None
    # Previous value preserved.
    raw = await fake_redis.get(POOL_CACHE_KEY)
    assert raw == seed.encode() or raw == seed
    # Counter incremented.
    streak = await fake_redis.get(UNDERQUALIFIED_KEY)
    assert streak in {b"1", "1"}


@pytest.mark.asyncio
@respx.mock
async def test_worker_advisory_lock_prevents_double_probe(
    fake_redis: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two parallel runs -> only one acquires the lock and writes.

    asyncio doesn't force concurrency on its own -- if the first
    coroutine never yields between acquiring the lock and releasing
    it, the second never runs while the lock is held. We install a
    deterministic gate in ``rank_pool`` that holds the leader past
    the follower's lock-acquire attempt, simulating the real-world
    case where rank takes ~1 min of wallclock.
    """
    catalog = {"data": [_model(f"free/m{i}:free") for i in range(5)]}
    respx.get(_OR_MODELS_URL).mock(
        return_value=httpx.Response(200, json=catalog),
    )
    pass_slugs = {f"free/m{i}:free" for i in range(5)}
    _patch_probes(monkeypatch, pass_slugs=pass_slugs)

    # ``leader_in_rank`` is set by the first invocation that reaches
    # rank_pool. The follower waits on it before checking the lock,
    # guaranteeing a deterministic interleaving where the leader
    # holds the lock when the follower attempts SETNX.
    from core.llm.free_pool import rank as rank_mod

    leader_in_rank = asyncio.Event()
    follower_done = asyncio.Event()
    counter = {"calls": 0}
    real_rank = rank_mod.rank_pool

    async def _gated_rank_pool(*args, **kwargs):
        counter["calls"] += 1
        if not leader_in_rank.is_set():
            leader_in_rank.set()
            # Hold inside rank_pool until the follower has attempted
            # its lock-acquire (and bounced).
            await follower_done.wait()
        return await real_rank(*args, **kwargs)

    monkeypatch.setattr(worker_mod, "rank_pool", _gated_rank_pool)

    async def _follower():
        # Park until the leader is in rank_pool, then run the second
        # invocation. The leader is still holding the SETNX lock at
        # this point so SETNX must return None.
        await leader_in_rank.wait()
        try:
            return await run_free_pool_swap(
                redis_client=fake_redis,
                discover_limit=15,
            )
        finally:
            follower_done.set()

    leader_task = asyncio.create_task(
        run_free_pool_swap(redis_client=fake_redis, discover_limit=15),
    )
    follower_task = asyncio.create_task(_follower())
    leader_result, follower_result = await asyncio.gather(
        leader_task,
        follower_task,
    )

    # Leader wrote, follower no-op'd.
    assert leader_result is not None
    assert follower_result is None
    # Only the leader reached rank_pool.
    assert counter["calls"] == 1
    # Redis carries the leader's payload.
    raw = await fake_redis.get(POOL_CACHE_KEY)
    assert raw is not None


@pytest.mark.asyncio
@respx.mock
async def test_worker_sentry_alert_after_three_bad_rounds(
    fake_redis: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Three consecutive underqualified rounds -> Sentry capture fires once."""
    catalog = {"data": [_model(f"free/m{i}:free") for i in range(5)]}
    respx.get(_OR_MODELS_URL).mock(
        return_value=httpx.Response(200, json=catalog),
    )
    _patch_probes(monkeypatch, pass_slugs=set())  # everyone fails

    captured: list[tuple[str, str | None]] = []

    def _fake_alert(consecutive: int, qualified: int) -> None:
        captured.append((str(consecutive), str(qualified)))

    monkeypatch.setattr(worker_mod, "_alert_sentry", _fake_alert)

    for _ in range(3):
        await run_free_pool_swap(redis_client=fake_redis, discover_limit=15)

    # Exactly one Sentry alert at streak == 3.
    assert len(captured) == 1
    assert captured[0][0] == "3"
    # Counter resets after firing so next streak rebuilds from 1.
    streak = await fake_redis.get(UNDERQUALIFIED_KEY)
    assert streak is None


@pytest.mark.asyncio
@respx.mock
async def test_worker_skips_when_discover_5xx(
    fake_redis: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OR ``/models`` 5xx -> worker logs WARNING and returns None.

    Critically: the lock IS released so the next tick can retry, and
    no Redis write lands.
    """
    respx.get(_OR_MODELS_URL).mock(return_value=httpx.Response(503))
    _patch_probes(monkeypatch, pass_slugs=set())

    payload = await run_free_pool_swap(redis_client=fake_redis, discover_limit=15)
    assert payload is None
    assert await fake_redis.get(POOL_CACHE_KEY) is None
    # Lock was released (not held).
    assert await fake_redis.get("free_pool_worker:lock") is None


@pytest.mark.asyncio
async def test_worker_no_redis_skips_silently(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No Redis client + no resolvable singleton -> silent no-op."""

    async def _no_resolve(_unused: Any) -> Any:
        return None

    monkeypatch.setattr(worker_mod, "_resolve_redis_client", _no_resolve)

    result = await run_free_pool_swap(redis_client=None)
    assert result is None
