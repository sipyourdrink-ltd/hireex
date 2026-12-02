"""MT-563: ``complete_text_chain`` honours the chain-budget cap.

The MT-86 budget guard was wired into ``complete_chain`` (JSON-coercing
path) but not into ``complete_text_chain`` (raw text path). Without the
cap, a flaky paid chain (Sonnet 502 → Haiku 502 → GPT-5-mini 200) walked
all tiers — every retryable failure costing 2 wire attempts each — and
billed the master key for the full multiplier. This test pins the
budget behaviour at the text-chain seam.
"""

from __future__ import annotations

from collections.abc import Callable
import json
from typing import Any

import httpx
import pytest
import respx

from core.cache import redis_helper
from core.config import Settings
from core.llm.backends import openrouter as backend_mod
from core.llm.backends.openrouter import (
    AllTiersExhausted,
    OpenRouterBackend,
)


@pytest.fixture(autouse=True)
def _neutralize_user_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(backend_mod, "load_user_settings", lambda *a, **kw: {})


class _FakeCache:
    def __init__(self) -> None:
        self.store: dict[str, str] = {}

    async def get_llm_response(self, key: str) -> str | None:
        return self.store.get(key)

    async def set_llm_response(self, key: str, value: str) -> None:
        self.store[key] = value


@pytest.fixture
def fake_cache(monkeypatch: pytest.MonkeyPatch) -> _FakeCache:
    fake = _FakeCache()
    monkeypatch.setattr(redis_helper, "cache", fake)
    return fake


@pytest.fixture
def settings(monkeypatch: pytest.MonkeyPatch) -> Settings:
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.setenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1")
    return Settings()


def _make_side_effect(
    per_model: dict[str, list[httpx.Response]],
) -> Callable[[httpx.Request], httpx.Response]:
    queues = {k: list(v) for k, v in per_model.items()}

    def _dispatch(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        model = body["model"]
        queue = queues.get(model)
        assert queue, f"no queued response for model={model!r}"
        return queue.pop(0)

    return _dispatch


def _text_body(content: str) -> dict[str, Any]:
    return {
        "choices": [{"message": {"content": content}}],
        "usage": {"total_tokens": 1},
    }


@pytest.mark.asyncio
@respx.mock
async def test_text_chain_budget_short_circuits_before_doomed_tier(
    settings: Settings,
    fake_cache: _FakeCache,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Once cumulative spent >= cap, the next paid tier is skipped.

    Chain: claude-sonnet-4.6 (rack 0.45¢) → claude-haiku-4.5 (0.12¢) →
    gpt-5-mini (0.05¢). Cap = 1¢. Tier 1 fails (2 attempts ≈ 0.9¢) and
    the cumulative-spent + tier 2 rack would push over 1¢, so we bail
    with ``AllTiersExhausted`` instead of billing two more wire calls.
    """
    chain = (
        "anthropic/claude-sonnet-4.6",
        "anthropic/claude-haiku-4.5",
        "openai/gpt-5-mini",
    )
    side = _make_side_effect(
        {
            chain[0]: [httpx.Response(500), httpx.Response(500)],
            chain[1]: [httpx.Response(200, json=_text_body("ok"))],
            chain[2]: [httpx.Response(200, json=_text_body("ok"))],
        },
    )
    route = respx.post(
        "https://openrouter.ai/api/v1/chat/completions",
    ).mock(side_effect=side)

    # Pin the budget cap at 1¢ so the test is deterministic. The
    # backend reads ``get_settings()`` (singleton), so we patch that
    # singleton's openrouter sub-config rather than the local Settings.
    from core import config as _cfg

    monkeypatch.setattr(
        _cfg.get_settings().openrouter,
        "fallback_chain_max_billable_cents",
        1,
    )

    backend = OpenRouterBackend(settings, ordered_chain=chain)
    try:
        with pytest.raises(AllTiersExhausted):
            await backend.complete_text_chain(
                prompt="p",
                chain=chain,
                max_tokens=1,
            )
    finally:
        await backend.aclose()

    # Tier 1 wired 2 attempts; tier 2 + tier 3 must NOT have been hit.
    hit_models = [json.loads(c.request.content)["model"] for c in route.calls]
    assert hit_models == [chain[0], chain[0]]


@pytest.mark.asyncio
@respx.mock
async def test_text_chain_budget_allows_walk_when_cap_is_high(
    settings: Settings,
    fake_cache: _FakeCache,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Tuning the cap up restores the legacy walk-all-tiers behaviour.

    A high cap (100¢) lets the chain walk every paid tier; the test
    pins that the budget guard does not regress the existing
    happy-path retry behaviour.
    """
    chain = (
        "anthropic/claude-sonnet-4.6",
        "anthropic/claude-haiku-4.5",
    )
    side = _make_side_effect(
        {
            chain[0]: [httpx.Response(500), httpx.Response(500)],
            chain[1]: [httpx.Response(200, json=_text_body("hello"))],
        },
    )
    route = respx.post(
        "https://openrouter.ai/api/v1/chat/completions",
    ).mock(side_effect=side)

    from core import config as _cfg

    monkeypatch.setattr(
        _cfg.get_settings().openrouter,
        "fallback_chain_max_billable_cents",
        100,
    )

    backend = OpenRouterBackend(settings, ordered_chain=chain)
    try:
        content, model_used, _ = await backend.complete_text_chain(
            prompt="p",
            chain=chain,
            max_tokens=1,
        )
    finally:
        await backend.aclose()

    assert content == "hello"
    assert model_used == chain[1]
    # Tier 1: 2 attempts; tier 2: 1 attempt.
    assert route.call_count == 3
