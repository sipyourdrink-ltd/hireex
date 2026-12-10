"""Unit tests for A-05 TickBudget + Redis TokenBucket.

Covers the six blueprint scenarios: token ceiling → per-kind pause,
wall-clock expiry → global deny, HTTP ceiling, Lua token-bucket
refill, pause/resume round-trip, and asyncio.gather concurrency.
"""

from __future__ import annotations

import asyncio
import time

import fakeredis.aioredis as fakeredis_aio
import pytest

from core.agents.budgets import TokenBucket, make_tick_budget
from core.agents.config import AgentBudgets
from core.agents.scheduler import TaskKind

pytestmark = pytest.mark.asyncio


@pytest.fixture
async def fake_redis() -> fakeredis_aio.FakeRedis:
    """Return a per-test fakeredis client, flushed on teardown."""
    client = fakeredis_aio.FakeRedis()
    await client.flushall()
    try:
        yield client
    finally:
        await client.aclose()


@pytest.fixture
def daemon_cfg() -> AgentBudgets:
    """Default daemon budgets from the pydantic defaults."""
    return AgentBudgets()


async def test_token_charging_pauses_kind(daemon_cfg: AgentBudgets) -> None:
    """Sixth 1000-token charge on a 5000 budget pauses the kind."""
    b = make_tick_budget("daemon", daemon_cfg)

    for _ in range(5):
        assert await b.charge_tokens(1000, kind=TaskKind.FIRE_QUERY) is True

    assert await b.charge_tokens(1000, kind=TaskKind.FIRE_QUERY) is False
    assert TaskKind.FIRE_QUERY in b.paused_kinds
    assert b.tokens_remaining == 0
    assert b.allow(TaskKind.FIRE_QUERY) is False
    # Pause is per-kind; shared-pool exhaustion also denies other kinds
    # via the tokens_remaining==0 check — so assert independence by
    # verifying FIRE_QUERY is paused but POLL_ATS is not in the set.
    assert TaskKind.POLL_ATS not in b.paused_kinds


async def test_wall_clock_expiry(daemon_cfg: AgentBudgets) -> None:
    """After wall expiry, ``allow`` returns False for every kind."""
    cfg = daemon_cfg.model_copy(update={"tick_wall_seconds": 0})
    b = make_tick_budget("daemon", cfg)
    # Force the deadline into the past to defeat any scheduling jitter.
    b.wall_deadline_ts = time.monotonic() - 0.01

    await asyncio.sleep(0.05)
    assert b.time_remaining() < 0
    for kind in TaskKind:
        assert b.allow(kind) is False, kind


async def test_http_ceiling(daemon_cfg: AgentBudgets) -> None:
    """``charge_http`` returns False once the counter hits zero."""
    b = make_tick_budget("daemon", daemon_cfg)
    b.http_remaining = 2
    b.bucket = None  # skip bucket layer so counter alone decides

    assert await b.charge_http(host="example.com") is True
    assert await b.charge_http(host="example.com") is True
    assert await b.charge_http(host="example.com") is False
    assert b.http_remaining == 0


async def test_token_bucket_refill(fake_redis: fakeredis_aio.FakeRedis) -> None:
    """Empty the bucket, wait, then see one token refilled."""
    bucket = TokenBucket(capacity=5, refill_per_second=1.0, client=fake_redis)

    for _ in range(5):
        assert await bucket.acquire("test:bucket") is True
    assert await bucket.acquire("test:bucket") is False

    await asyncio.sleep(1.1)
    assert await bucket.acquire("test:bucket") is True


async def test_pause_resume(daemon_cfg: AgentBudgets) -> None:
    """``pause_kind`` + ``resume_all`` toggles ``allow`` back on."""
    b = make_tick_budget("daemon", daemon_cfg)

    b.pause_kind(TaskKind.FIRE_QUERY, reason="test")
    assert TaskKind.FIRE_QUERY in b.paused_kinds
    assert b.allow(TaskKind.FIRE_QUERY) is False

    b.resume_all()
    assert b.paused_kinds == set()
    assert b.allow(TaskKind.FIRE_QUERY) is True


async def test_concurrent_charge_tokens(daemon_cfg: AgentBudgets) -> None:
    """``asyncio.gather`` never produces a negative counter."""
    cfg = daemon_cfg.model_copy(update={"tick_token_ceiling": 1000})
    b = make_tick_budget("daemon", cfg)

    kinds = [
        TaskKind.FIRE_QUERY,
        TaskKind.POLL_ATS,
        TaskKind.PROBE_CAREERS_PAGE,
        TaskKind.RECOVERY_PROBE,
    ]
    # 40 charges of 10 tokens each (400 total demand vs 1000 budget)
    # would all succeed — push past the ceiling instead.
    coros = [b.charge_tokens(10, kind=kinds[i % 4]) for i in range(200)]
    results = await asyncio.gather(*coros)

    successes = sum(1 for r in results if r)
    assert b.tokens_remaining >= 0
    assert successes * 10 + b.tokens_remaining == 1000
    # At least one kind must have hit the ceiling (200 * 10 > 1000).
    assert len(b.paused_kinds) >= 1
    for kind in b.paused_kinds:
        assert kind in kinds


# --------------------------------------------------------------------------- #
# MT-593 — per-tenant ratelimit bucket isolation
# --------------------------------------------------------------------------- #


class _RecordingBucket:
    """``TokenBucket``-shaped stub that records every key the budget queries.

    Used by MT-593 fairness tests so we can assert the budget passes a
    tenant-scoped key into ``acquire`` instead of the legacy global one.
    """

    def __init__(self) -> None:
        self.calls: list[str] = []

    async def acquire(
        self,
        key: str,
        capacity: int | None = None,
        refill_per_second: float | None = None,
    ) -> bool:
        self.calls.append(key)
        return True


async def test_charge_http_namespaces_keys_per_tenant(
    daemon_cfg: AgentBudgets,
) -> None:
    """MT-593: bucket key includes ``user_id`` so tenants don't share a bucket.

    Pre-fix, every coordinator hammered the same
    ``agent:ratelimit:domain:<host>`` slot — tenant A's burst silently
    drained tenant B's allowance on the same upstream. Now the key
    template is ``agent:ratelimit:user:<uid>:domain:<host>`` and
    ``agent:ratelimit:user:<uid>:global``.
    """
    bucket = _RecordingBucket()

    b_alice = make_tick_budget("daemon", daemon_cfg, user_id="alice@example.com")
    b_alice.bucket = bucket  # type: ignore[assignment]
    assert await b_alice.charge_http(host="careers.brkthr.com") is True

    b_bob = make_tick_budget("daemon", daemon_cfg, user_id="bob@example.com")
    b_bob.bucket = bucket  # type: ignore[assignment]
    assert await b_bob.charge_http(host="careers.brkthr.com") is True

    # Each charge fires two acquires: global + per-domain.
    assert len(bucket.calls) == 4
    assert bucket.calls[0] == "agent:ratelimit:user:alice@example.com:global"
    assert (
        bucket.calls[1]
        == "agent:ratelimit:user:alice@example.com:domain:careers.brkthr.com"
    )
    assert bucket.calls[2] == "agent:ratelimit:user:bob@example.com:global"
    assert (
        bucket.calls[3]
        == "agent:ratelimit:user:bob@example.com:domain:careers.brkthr.com"
    )
    # Disjoint key sets — neither tenant ever touched the other's bucket.
    assert "alice" not in bucket.calls[2]
    assert "alice" not in bucket.calls[3]
    assert "bob" not in bucket.calls[0]
    assert "bob" not in bucket.calls[1]


async def test_charge_http_falls_back_to_legacy_keys_without_user_id(
    daemon_cfg: AgentBudgets,
) -> None:
    """Legacy single-tenant boot path keeps the unscoped key shape.

    The boot probe runs before any user is bound; preserving the old
    ``agent:ratelimit:domain:<host>`` and ``agent:ratelimit:global`` keys
    keeps the existing telemetry / dashboards readable.
    """
    bucket = _RecordingBucket()
    b = make_tick_budget("daemon", daemon_cfg)
    b.bucket = bucket  # type: ignore[assignment]

    assert await b.charge_http(host="api.tavily.com") is True
    assert bucket.calls == [
        "agent:ratelimit:global",
        "agent:ratelimit:domain:api.tavily.com",
    ]
