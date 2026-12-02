"""Unit tests for the T-507 ``@instrument`` Redis-hash decorator.

Every test stubs ``core.agents.tool_metrics._cache.client`` with an
in-memory Redis-shaped fake so the decorator's Redis paths are exercised
without a live Redis server.
"""

from __future__ import annotations

from typing import Any

import pytest

from core.agents import tool_metrics as tm
from core.agents.tool_metrics import instrument, read_metrics, reset_metrics

pytestmark = pytest.mark.asyncio


class _FakeRedis:
    """Minimal in-memory Redis stub covering HINCRBY / HSET / LPUSH / LTRIM."""

    def __init__(self) -> None:
        self.hashes: dict[str, dict[str, str]] = {}
        self.lists: dict[str, list[str]] = {}

    async def hincrby(self, key: str, field: str, inc: int) -> int:
        bucket = self.hashes.setdefault(key, {})
        val = int(bucket.get(field, "0")) + int(inc)
        bucket[field] = str(val)
        return val

    async def hset(
        self,
        key: str,
        field: str | None = None,
        value: str | None = None,
        **pairs: Any,
    ) -> int:
        bucket = self.hashes.setdefault(key, {})
        if field is not None and value is not None:
            bucket[field] = str(value)
        for k, v in pairs.items():
            bucket[k] = str(v)
        return 1

    async def hgetall(self, key: str) -> dict[bytes, bytes]:
        return {k.encode(): v.encode() for k, v in self.hashes.get(key, {}).items()}

    async def lpush(self, key: str, *values: Any) -> int:
        lst = self.lists.setdefault(key, [])
        for v in values:
            lst.insert(0, str(v))
        return len(lst)

    async def ltrim(self, key: str, start: int, end: int) -> None:
        lst = self.lists.get(key)
        if not lst:
            return
        # Redis LTRIM inclusive on both ends.
        self.lists[key] = lst[start : end + 1]

    async def lrange(self, key: str, start: int, end: int) -> list[bytes]:
        lst = self.lists.get(key, [])
        return [v.encode() for v in lst[start : end + 1]]

    async def delete(self, *keys: str) -> int:
        removed = 0
        for key in keys:
            if key in self.hashes:
                del self.hashes[key]
                removed += 1
            if key in self.lists:
                del self.lists[key]
                removed += 1
        return removed


@pytest.fixture
def fake_redis(monkeypatch: pytest.MonkeyPatch) -> _FakeRedis:
    """Point the tool-metrics module at an in-memory Redis-shaped fake."""
    client = _FakeRedis()
    monkeypatch.setattr(tm._cache, "client", client)
    return client


async def test_instrument_records_call_on_success(
    fake_redis: _FakeRedis,
) -> None:
    """A successful call increments ``calls`` + writes ``last_called_at``."""

    @instrument("unit.tool")
    async def run() -> list[str]:
        return ["a", "b", "c"]

    await run()

    metrics = await read_metrics("unit.tool")
    assert metrics["calls"] == 1
    # ``tokens_out`` hint inferred from the list length.
    assert metrics["tokens_out"] == 3
    assert "last_called_at" in metrics
    # Latency window is populated; p50 should be a non-negative int.
    assert metrics.get("latency_ms_p50", 0) >= 0
    # Error counter is absent until the first raise.
    assert "errors" not in metrics


async def test_instrument_records_error(
    fake_redis: _FakeRedis,
) -> None:
    """A raised exception increments ``errors`` and re-raises."""

    @instrument("unit.tool_err")
    async def boom() -> None:
        raise RuntimeError("upstream dead")

    with pytest.raises(RuntimeError):
        await boom()

    metrics = await read_metrics("unit.tool_err")
    assert metrics["errors"] == 1
    # No ``calls`` increment on the error path.
    assert metrics.get("calls", 0) == 0


async def test_instrument_handles_missing_redis(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A ``None`` Redis client degrades to a no-op — never raises."""
    monkeypatch.setattr(tm._cache, "client", None)

    @instrument("unit.tool_no_redis")
    async def run() -> list[str]:
        return ["a"]

    result = await run()
    assert result == ["a"]

    metrics = await read_metrics("unit.tool_no_redis")
    assert metrics == {}


async def test_reset_metrics_drops_the_hash(
    fake_redis: _FakeRedis,
) -> None:
    """After reset, a subsequent read returns an empty dict."""

    @instrument("unit.tool_reset")
    async def run() -> list[str]:
        return ["a"]

    await run()
    await reset_metrics("unit.tool_reset")
    metrics = await read_metrics("unit.tool_reset")
    assert metrics == {}
