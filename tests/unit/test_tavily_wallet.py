"""MT-254 / MT-545 — global Tavily wallet (Redis-backed daily caps).

Tests the ``try_consume`` decision matrix using ``fakeredis`` so the
Lua-script atomic gate (MT-545) runs through the same code path as
production.
"""

from __future__ import annotations

import asyncio
from typing import Any

import fakeredis.aioredis as fakeredis
import pytest

from core.agents.tavily_wallet import TavilyWallet, WalletDecision


class _FakeCache:
    """Minimal cache wrapper that exposes ``client`` + ``connected``."""

    def __init__(self, client: Any) -> None:
        self.client = client
        self.connected = True


@pytest.fixture
def wallet() -> TavilyWallet:
    cache = _FakeCache(fakeredis.FakeRedis())
    return TavilyWallet(cache, global_cap=4, user_cap=2)


def _run(coro: Any) -> Any:
    return asyncio.get_event_loop().run_until_complete(coro)


def test_first_consume_allowed(wallet: TavilyWallet) -> None:
    decision = _run(wallet.try_consume(user_id="alice"))
    assert decision.allowed
    assert decision.reason == "ok"


def test_user_cap_blocks_third_consume(wallet: TavilyWallet) -> None:
    """Per-user cap of 2 blocks Alice's third call within the day."""
    _run(wallet.try_consume(user_id="alice"))
    _run(wallet.try_consume(user_id="alice"))
    blocked = _run(wallet.try_consume(user_id="alice"))
    assert not blocked.allowed
    assert blocked.reason == "user_budget_exhausted"


def test_other_user_still_consumes_after_alice_burns_her_cap(
    wallet: TavilyWallet,
) -> None:
    """Per-user cap protects the global pool; Bob can still call."""
    _run(wallet.try_consume(user_id="alice"))
    _run(wallet.try_consume(user_id="alice"))
    _run(wallet.try_consume(user_id="alice"))  # rejected
    bob = _run(wallet.try_consume(user_id="bob"))
    assert bob.allowed


def test_global_cap_blocks_after_pool_exhaustion() -> None:
    """Once the global pool is empty, every user's call is rejected."""
    cache = _FakeCache(fakeredis.FakeRedis())
    wallet = TavilyWallet(cache, global_cap=2, user_cap=10)
    _run(wallet.try_consume(user_id="alice"))
    _run(wallet.try_consume(user_id="bob"))
    blocked = _run(wallet.try_consume(user_id="charlie"))
    assert not blocked.allowed
    assert blocked.reason == "global_budget_exhausted"


def test_unavailable_redis_falls_through_allowed() -> None:
    """Redis being down must NOT block the agent — degrade gracefully."""

    class _DeadCache:
        client = None
        connected = False

    wallet = TavilyWallet(_DeadCache(), global_cap=1, user_cap=1)
    decision = _run(wallet.try_consume(user_id="alice"))
    assert decision.allowed
    assert decision.reason == "redis_unavailable"


def test_decision_dataclass_shape() -> None:
    """``WalletDecision`` round-trips like a dataclass."""
    d = WalletDecision(allowed=True, reason="ok")
    assert d.allowed
    assert d.reason == "ok"
    assert d.global_remaining is None
    assert d.user_remaining is None
