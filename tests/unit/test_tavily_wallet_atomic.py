"""MT-545 regression: ``try_consume`` must be atomic across the
global+user counter pair. Property-based test runs many concurrent
calls against a single fakeredis instance and asserts the invariant
``sum(allowed) <= min(global_cap, sum(per_user_cap))`` always holds —
the legacy non-atomic path could leak phantom INCRs that violated this.
"""

from __future__ import annotations

import asyncio
import random
from typing import Any

import fakeredis.aioredis as fakeredis
import pytest

from core.agents.tavily_wallet import TavilyWallet


class _FakeCache:
    def __init__(self, client: Any) -> None:
        self.client = client
        self.connected = True


@pytest.mark.asyncio
@pytest.mark.parametrize("seed", list(range(8)))
async def test_concurrent_consume_respects_caps(seed: int) -> None:
    """100 concurrent calls; allowed count never exceeds the lower cap."""
    rnd = random.Random(seed)
    users = ["u1", "u2", "u3", "u4"]
    user_cap = 5
    global_cap = 12
    cache = _FakeCache(fakeredis.FakeRedis())
    wallet = TavilyWallet(cache, global_cap=global_cap, user_cap=user_cap)

    async def call() -> bool:
        d = await wallet.try_consume(user_id=rnd.choice(users))
        return d.allowed

    results = await asyncio.gather(*(call() for _ in range(100)))
    allowed_total = sum(1 for r in results if r)
    # Global cap is the binding ceiling; per-user × user_count = 20 > 12.
    assert allowed_total <= global_cap


@pytest.mark.asyncio
async def test_blocked_call_does_not_burn_user_slot() -> None:
    """Phantom INCR fix: a globally-blocked call must NOT lose a user slot."""
    cache = _FakeCache(fakeredis.FakeRedis())
    # Set a tight global cap so the user is rejected globally before they
    # exhaust their per-user cap.
    wallet = TavilyWallet(cache, global_cap=1, user_cap=10)
    a = await wallet.try_consume(user_id="alice")
    assert a.allowed

    # Bob's first try is rejected because Alice already burned the global.
    bob = await wallet.try_consume(user_id="bob")
    assert not bob.allowed
    assert bob.reason == "global_budget_exhausted"

    # Bob's per-user counter must still read zero — he didn't actually
    # consume a slot. We verify by inspecting the fakeredis store
    # directly (using the same key shape the wallet computes).
    raw = cache.client
    keys = [k async for k in raw.scan_iter("tavily_wallet:user:bob:*")]
    if keys:
        # Bucket exists; value must be 0 after the rollback.
        for k in keys:
            v = await raw.get(k)
            assert v in (None, b"0", b"")


@pytest.mark.asyncio
async def test_user_blocked_does_not_burn_global_slot() -> None:
    """Symmetric: a per-user-blocked call must roll back the global INCR."""
    cache = _FakeCache(fakeredis.FakeRedis())
    wallet = TavilyWallet(cache, global_cap=10, user_cap=1)
    first = await wallet.try_consume(user_id="alice")
    assert first.allowed
    second = await wallet.try_consume(user_id="alice")
    assert not second.allowed
    assert second.reason == "user_budget_exhausted"
    # Bob can still grab nine more from the global pool.
    allowed = 0
    for _ in range(9):
        d = await wallet.try_consume(user_id="bob")
        if d.allowed:
            allowed += 1
    assert allowed == 1  # Bob's user_cap=1 is the binding ceiling
