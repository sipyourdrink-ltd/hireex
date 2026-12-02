"""Unit tests for :class:`core.sources.linkedin.AsyncTokenBucket`."""

from __future__ import annotations

import asyncio

import pytest

from core.sources.linkedin.rate_limiter import AsyncTokenBucket


class _FakeClock:
    """Deterministic replacement for ``time.monotonic``."""

    def __init__(self, start: float = 0.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _FakeClock:
    fake = _FakeClock()
    import core.sources.linkedin.rate_limiter as rl

    monkeypatch.setattr(rl.time, "monotonic", fake)
    return fake


@pytest.fixture
def no_real_sleep(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Record ``asyncio.sleep`` calls without blocking the loop."""
    recorded: list[float] = []

    async def fake_sleep(delay: float) -> None:
        recorded.append(delay)

    import core.sources.linkedin.rate_limiter as rl

    monkeypatch.setattr(rl.asyncio, "sleep", fake_sleep)
    return recorded


def test_rejects_non_positive_rate() -> None:
    with pytest.raises(ValueError):
        AsyncTokenBucket(per_minute=0)
    with pytest.raises(ValueError):
        AsyncTokenBucket(per_minute=-5)


async def test_starts_full(clock: _FakeClock) -> None:
    bucket = AsyncTokenBucket(per_minute=30)
    assert bucket.tokens == 30.0


async def test_consumes_one_token_per_acquire(
    clock: _FakeClock,
    no_real_sleep: list[float],
) -> None:
    bucket = AsyncTokenBucket(per_minute=30)
    await bucket.acquire()
    assert bucket.tokens == pytest.approx(29.0)
    assert no_real_sleep == []


async def test_blocks_when_empty(
    clock: _FakeClock,
    no_real_sleep: list[float],
) -> None:
    bucket = AsyncTokenBucket(per_minute=60)
    # Drain the bucket in one tight loop; clock stays put, no refill.
    for _ in range(60):
        await bucket.acquire()
    # Next acquire must trigger sleep of exactly (1 / (60/60)) = 1 second.
    await bucket.acquire()
    assert no_real_sleep == [pytest.approx(1.0)]


async def test_refills_over_time(
    clock: _FakeClock,
    no_real_sleep: list[float],
) -> None:
    bucket = AsyncTokenBucket(per_minute=60)
    for _ in range(60):
        await bucket.acquire()
    # Advance 10 s → +10 tokens; the next acquire should NOT sleep.
    clock.advance(10.0)
    await bucket.acquire()
    assert no_real_sleep == []
    assert bucket.tokens == pytest.approx(9.0)


async def test_refill_is_capped_at_max(clock: _FakeClock) -> None:
    bucket = AsyncTokenBucket(per_minute=30)
    await bucket.acquire()
    clock.advance(3600.0)  # way past a full refill
    await bucket.acquire()
    assert bucket.tokens <= 30.0


async def test_concurrent_acquires_are_serialised(
    clock: _FakeClock,
    no_real_sleep: list[float],
) -> None:
    bucket = AsyncTokenBucket(per_minute=30)
    await asyncio.gather(*(bucket.acquire() for _ in range(5)))
    # Five unblocked acquires consumed five tokens.
    assert bucket.tokens == pytest.approx(25.0)
    assert no_real_sleep == []
