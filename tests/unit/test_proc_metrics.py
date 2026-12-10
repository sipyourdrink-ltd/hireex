"""T-505 unit tests: ``/procs/{name}/metrics`` + ``core.cache.proc_metrics``.

Exercises the structured counter surface end-to-end with a
dictionary-backed fake Redis client so no external service is required.
Covers:

* Empty state → zeros + ``started_at=null``.
* HINCRBY round-trip → counters tick up, endpoint reflects them.
* Latency window is bounded at 600 entries (LPUSH + LTRIM contract).
* ``reset`` wipes both the hash and the latency list.
* Derived ``tokens_per_sec_60s`` computed from (sample, ts) pair.
* Unknown proc → 404.
"""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
import pytest

from api.main import app
from core.cache import proc_metrics, redis_helper


class _FakeRedis:
    """Minimal in-memory Redis stand-in covering the calls we make."""

    def __init__(self) -> None:
        self.hashes: dict[str, dict[str, str]] = {}
        self.lists: dict[str, list[str]] = {}

    async def delete(self, *keys: str) -> int:
        n = 0
        for k in keys:
            if k in self.hashes:
                del self.hashes[k]
                n += 1
            if k in self.lists:
                del self.lists[k]
                n += 1
        return n

    async def hset(
        self,
        key: str,
        *,
        mapping: dict[str, Any] | None = None,
    ) -> int:
        h = self.hashes.setdefault(key, {})
        if mapping:
            for k, v in mapping.items():
                h[k] = str(v)
        return len(h)

    async def hincrby(self, key: str, field: str, amount: int) -> int:
        h = self.hashes.setdefault(key, {})
        current = int(h.get(field, "0") or "0")
        h[field] = str(current + int(amount))
        return current + int(amount)

    async def hgetall(self, key: str) -> dict[str, str]:
        return dict(self.hashes.get(key, {}))

    async def lpush(self, key: str, *values: Any) -> int:
        lst = self.lists.setdefault(key, [])
        for v in values:
            lst.insert(0, str(v))
        return len(lst)

    async def ltrim(self, key: str, start: int, stop: int) -> str:
        lst = self.lists.get(key)
        if lst is None:
            return "OK"
        # Redis semantics: inclusive ``stop``.
        self.lists[key] = lst[start : stop + 1]
        return "OK"

    async def lrange(self, key: str, start: int, stop: int) -> list[str]:
        lst = self.lists.get(key, [])
        if stop == -1:
            return list(lst[start:])
        return list(lst[start : stop + 1])

    async def ping(self) -> bool:
        return True


@pytest.fixture
def fake_redis(monkeypatch: pytest.MonkeyPatch) -> _FakeRedis:
    """Swap the shared ``cache`` client for an in-memory fake."""
    client = _FakeRedis()
    monkeypatch.setattr(redis_helper.cache, "client", client)
    monkeypatch.setattr(redis_helper.cache, "connected", True)
    return client


async def test_snapshot_empty_returns_zeros(fake_redis: _FakeRedis) -> None:
    """Pre-first-session: hash missing → all zeros + started_at null."""
    snap = await proc_metrics.snapshot("score")
    assert snap["process"] == "score"
    assert snap["started_at"] is None
    assert snap["counters"] == {
        "fetched": 0,
        "scored": 0,
        "duplicates": 0,
        "off_topic": 0,
        "failed": 0,
        "cycles": 0,
    }
    assert snap["operational"]["tokens_total"] == 0
    assert snap["operational"]["tokens_per_sec_60s"] == 0.0
    assert snap["operational"]["avg_row_latency_ms_60s"] == 0


async def test_reset_stamps_started_at(fake_redis: _FakeRedis) -> None:
    t = 1_700_000_000.0
    await proc_metrics.reset("score", started_at=t)
    assert fake_redis.hashes["hireex:proc:score:metrics"]["started_at"] == str(t)
    snap = await proc_metrics.snapshot("score")
    assert snap["started_at"] == pytest.approx(t)


async def test_reset_clears_previous_session(fake_redis: _FakeRedis) -> None:
    await proc_metrics.incr("score", "scored", 5)
    await proc_metrics.push_latency("score", 123)
    await proc_metrics.reset("score", started_at=1.0)
    snap = await proc_metrics.snapshot("score")
    assert snap["counters"]["scored"] == 0
    assert snap["operational"]["avg_row_latency_ms_60s"] == 0


async def test_incr_accumulates_across_calls(fake_redis: _FakeRedis) -> None:
    await proc_metrics.reset("score", started_at=1.0)
    for _ in range(3):
        await proc_metrics.incr("score", "fetched", 10)
    snap = await proc_metrics.snapshot("score")
    assert snap["counters"]["fetched"] == 30


async def test_latency_window_bounded_at_600(fake_redis: _FakeRedis) -> None:
    """LTRIM keeps the list at ``LATENCY_WINDOW_MAX`` entries."""
    await proc_metrics.reset("score", started_at=1.0)
    for i in range(proc_metrics.LATENCY_WINDOW_MAX + 50):
        await proc_metrics.push_latency("score", i)
    window = fake_redis.lists["hireex:proc:score:latency_window"]
    assert len(window) == proc_metrics.LATENCY_WINDOW_MAX


async def test_avg_latency_averages_window(fake_redis: _FakeRedis) -> None:
    await proc_metrics.reset("score", started_at=1.0)
    for ms in (100, 200, 300):
        await proc_metrics.push_latency("score", ms)
    snap = await proc_metrics.snapshot("score")
    assert snap["operational"]["avg_row_latency_ms_60s"] == 200


async def test_tokens_per_sec_derived_from_sample(
    fake_redis: _FakeRedis,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Given a (sample, ts) pair and a current tokens_total, derive a rate."""
    await proc_metrics.reset("score", started_at=1.0)
    # Pin "now" to 1 s after the sample timestamp.
    fixed_ts_ms = 1_000_000 * 1000
    monkeypatch.setattr(proc_metrics.time, "time", lambda: fixed_ts_ms / 1000)
    # Sample taken 1 s ago, tokens_total has grown by 500 since.
    fake_redis.hashes["hireex:proc:score:metrics"] = {
        "started_at": "1.0",
        "tokens_total": "1500",
        "tokens_total_sample": "1000",
        "tokens_total_at": str(fixed_ts_ms - 1000),  # 1 s earlier
    }
    snap = await proc_metrics.snapshot("score")
    # 500 tokens over ~1 s → ~500.0 tokens/sec.
    assert snap["operational"]["tokens_total"] == 1500
    assert snap["operational"]["tokens_per_sec_60s"] == pytest.approx(500.0, abs=1.0)


async def test_endpoint_returns_structured_shape(fake_redis: _FakeRedis) -> None:
    """``/procs/score/metrics`` echoes the snapshot dict over HTTP."""
    await proc_metrics.reset("score", started_at=1.0)
    await proc_metrics.incr("score", "scored", 7)
    await proc_metrics.incr("score", "cycles", 1)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/procs/score/metrics")
    assert r.status_code == 200
    body = r.json()
    assert body["process"] == "score"
    assert body["counters"]["scored"] == 7
    assert body["counters"]["cycles"] == 1
    # Shape contract: every counter + operational field is present.
    for key in ("fetched", "scored", "duplicates", "off_topic", "failed", "cycles"):
        assert key in body["counters"]
    for key in (
        "tokens_total",
        "tokens_per_sec_60s",
        "retries",
        "errors",
        "avg_row_latency_ms_60s",
    ):
        assert key in body["operational"]


async def test_endpoint_unknown_proc_404(fake_redis: _FakeRedis) -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/procs/nope/metrics")
    assert r.status_code == 404


async def test_endpoint_unmigrated_proc_404(fake_redis: _FakeRedis) -> None:
    """Procs outside the ``_METRICS_PROCS`` allow-list 404 so the web
    frontend falls back to legacy log-parsed stats for ``/ingest`` etc.
    """
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        for unmigrated in ("ingest", "verify"):
            r = await c.get(f"/procs/{unmigrated}/metrics")
            assert r.status_code == 404, unmigrated
            body = r.json()
            assert "metrics not available" in body["detail"]


async def test_endpoint_no_redis_returns_zeros(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Redis down → endpoint still responds with all-zeros + null started_at."""
    monkeypatch.setattr(redis_helper.cache, "client", None)
    monkeypatch.setattr(redis_helper.cache, "connected", False)

    async def _fail_connect() -> None:
        raise RuntimeError("redis offline")

    monkeypatch.setattr(redis_helper.cache, "connect", _fail_connect)

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/procs/score/metrics")
    assert r.status_code == 200
    body = r.json()
    assert body["started_at"] is None
    assert body["counters"]["scored"] == 0
    assert body["operational"]["tokens_total"] == 0


async def test_reset_sync_without_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    """``reset_sync`` invoked from a sync thread runs without a running loop."""
    runs: list[float] = []

    # MT-599: ``reset_sync`` now forwards ``user_id`` so the fake must
    # accept it (the legacy call path passes ``user_id=None``).
    async def _fake_reset(
        name: str,
        *,
        started_at: float | None = None,
        user_id: str | None = None,
    ) -> None:
        runs.append(started_at if started_at is not None else -1.0)

    monkeypatch.setattr(proc_metrics, "reset", _fake_reset)

    # Simulate a sync-context caller by running in a worker thread.
    def _in_sync() -> None:
        proc_metrics.reset_sync("score", started_at=42.0)

    await asyncio.to_thread(_in_sync)
    assert runs == [42.0]


async def test_openrouter_pop_call_stats_drains_counters() -> None:
    """Backend's pop_call_stats is the T-505 contract the worker consumes."""
    from core.llm.backends.openrouter import OpenRouterBackend

    # Skip full construction; poke the instance counters directly.
    backend = OpenRouterBackend.__new__(OpenRouterBackend)
    backend._stats_tokens = 3000
    backend._stats_retries = 2
    backend._stats_cache_hits = 5

    tokens, retries, cache_hits = backend.pop_call_stats()
    assert tokens == 3000
    assert retries == 2
    assert cache_hits == 5
    # Pop is destructive: a second drain yields zeros.
    assert backend.pop_call_stats() == (0, 0, 0)


async def test_proc_manager_start_resets_metrics(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ProcManager.start calls proc_metrics.reset_sync for the spawned proc."""
    from core import proc_manager as pm

    resets: list[tuple[str, float | None]] = []

    def _capture(name: str, *, started_at: float | None = None) -> None:
        resets.append((name, started_at))

    monkeypatch.setattr(proc_metrics, "reset_sync", _capture)

    # Fake Popen so we don't actually spawn a child.
    class _FakePopen:
        def __init__(self, argv: list[str], **_: Any) -> None:
            self.args = argv
            self.pid = 1234
            self.stdout = None
            self.returncode = None

        def poll(self) -> int | None:
            return None

    monkeypatch.setattr(pm.subprocess, "Popen", _FakePopen)
    # Stub the reader thread so start() returns immediately.
    monkeypatch.setattr(
        pm.threading,
        "Thread",
        lambda **_: type(
            "T",
            (),
            {"start": lambda self: None},
        )(),
    )

    mgr = pm.ProcManager()
    mgr.start("score", ["--batch-size", "10"])
    assert resets, "reset_sync was not called by ProcManager.start"
    name, started_at = resets[-1]
    assert name == "score"
    assert started_at is not None
    assert started_at > 0
