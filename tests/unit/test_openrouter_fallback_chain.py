"""Unit tests for the OpenRouter N-tier fallback chain (ticket A-02).

Exercises ``OpenRouterBackend.complete_chain`` under six scenarios:

1. First tier returns 500, second tier succeeds.
2. Every tier returns 500 → :class:`AllTiersExhausted`.
3. Cache hit on tier 1 short-circuits all wire calls and honours chain
   order (per-tier cache slots).
4. Malformed JSON at tier 1 advances to tier 2 after the retry budget
   is spent (``ValidationError`` is in ``_RETRYABLE``).
5. Default chain from settings matches the five-model list from
   ``config/settings.toml``.
6. Integration-style five-tier walk: four 5xx tiers then a successful
   tier 5.

All HTTP traffic is mocked via ``respx``. The Redis cache is replaced
with an in-memory dict-backed fake via ``monkeypatch`` on
``core.cache.redis_helper.cache``.
"""

from __future__ import annotations

from collections.abc import Callable
from hashlib import sha256
import json
from typing import Any

import httpx
from pydantic import BaseModel
import pytest
import respx

from core.cache import redis_helper
from core.config import Settings, _clear_user_caches, get_settings
from core.llm.backends import openrouter as backend_mod
from core.llm.backends.openrouter import (
    AllTiersExhausted,
    OpenRouterBackend,
)

# User-less backend mechanics: run as an opted-in CLI command (review).
pytestmark = pytest.mark.usefixtures("operator_cli")

_DEFAULT_CHAIN: tuple[str, ...] = (
    "openai/gpt-oss-120b:free",
    "inclusionai/ling-2.6-1t:free",
    "tencent/hy3-preview:free",
    "nvidia/nemotron-3-super-120b-a12b:free",
    "z-ai/glm-4.5-air:free",
)


class _Echo(BaseModel):
    """Trivial response model so respx payloads stay small."""

    ok: bool


# --------------------------------------------------------------------------- #
# Fixtures
# --------------------------------------------------------------------------- #


class _FakeCache:
    """Dict-backed stand-in for ``core.cache.redis_helper.cache``.

    Matches the two methods ``OpenRouterBackend._call`` touches:
    ``get_llm_response(key)`` and ``set_llm_response(key, value)``.
    """

    def __init__(self) -> None:
        self.store: dict[str, str] = {}
        self.sets: list[tuple[str, str]] = []

    async def get_llm_response(self, key: str) -> str | None:
        return self.store.get(key)

    async def set_llm_response(self, key: str, value: str) -> None:
        self.store[key] = value
        self.sets.append((key, value))


def _cache_key(model: str, prompt: str) -> str:
    """Mirror the cache-key construction in ``OpenRouterBackend._call``."""

    return "llm:resp:" + sha256(f"{model}|{prompt}".encode()).hexdigest()[:32]


def _ok_body(payload: dict[str, Any]) -> dict[str, Any]:
    return {"choices": [{"message": {"content": json.dumps(payload)}}]}


def _raw_body(content: str) -> dict[str, Any]:
    return {"choices": [{"message": {"content": content}}]}


@pytest.fixture(autouse=True)
def _neutralize_user_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stop ``config/user_settings.json`` from overriding test-scoped models.

    The production code reads user_settings.json in ``OpenRouterBackend``
    to allow the UI to pin models at runtime; in tests we want the
    settings-level defaults to show through unchanged.
    """

    monkeypatch.setattr(
        backend_mod,
        "load_user_settings",
        lambda: {},
    )


@pytest.fixture
def fake_cache(monkeypatch: pytest.MonkeyPatch) -> _FakeCache:
    """Replace the Redis helper module-level cache with a dict-backed fake.

    ``_call`` does a lazy import (``from core.cache.redis_helper import
    cache as _redis_cache``), so we patch the attribute on that module.
    """

    fake = _FakeCache()
    monkeypatch.setattr(redis_helper, "cache", fake)
    return fake


@pytest.fixture
def settings(monkeypatch: pytest.MonkeyPatch) -> Settings:
    """Fresh ``Settings`` with an injected OpenRouter API key.

    Bypasses the ``@lru_cache`` on ``get_settings`` by constructing a
    ``Settings`` directly.
    """

    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.setenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1")
    return Settings()


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #


def _make_side_effect(
    per_model: dict[str, list[httpx.Response]],
) -> Callable[[httpx.Request], httpx.Response]:
    """Return a respx side_effect that dispatches per ``model`` in the body.

    Each call consumes the next response queued for the requested model;
    a missing model raises ``AssertionError`` so tests fail loudly.
    """

    queues = {k: list(v) for k, v in per_model.items()}

    def _dispatch(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        model = body["model"]
        queue = queues.get(model)
        assert queue, f"no queued response for model={model!r}"
        return queue.pop(0)

    return _dispatch


# --------------------------------------------------------------------------- #
# Tests
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
@respx.mock
async def test_tier1_fails_tier2_succeeds(
    settings: Settings,
    fake_cache: _FakeCache,
) -> None:
    """Tier 1 500 → retry → 500 → advance; tier 2 returns valid JSON."""

    chain = ("tier-one", "tier-two")
    side = _make_side_effect(
        {
            "tier-one": [httpx.Response(500), httpx.Response(500)],
            "tier-two": [httpx.Response(200, json=_ok_body({"ok": True}))],
        },
    )
    route = respx.post(
        "https://openrouter.ai/api/v1/chat/completions",
    ).mock(side_effect=side)

    backend = OpenRouterBackend(settings, ordered_chain=chain)
    try:
        out = await backend.complete_chain(prompt="p", response_model=_Echo)
    finally:
        await backend.aclose()

    assert out.ok is True
    # Tier 1: 2 attempts (tenacity stop_after_attempt(2)); tier 2: 1 call.
    assert route.call_count == 3
    models_hit = [json.loads(call.request.content)["model"] for call in route.calls]
    assert models_hit == ["tier-one", "tier-one", "tier-two"]
    # Only tier 2 wrote to cache (tier 1 never parsed a successful body).
    assert len(fake_cache.sets) == 1
    tier2_key = _cache_key("tier-two", "p")
    assert fake_cache.sets[0][0] == tier2_key


@pytest.mark.asyncio
@respx.mock
async def test_all_five_tiers_exhausted(
    settings: Settings,
    fake_cache: _FakeCache,
) -> None:
    """Every tier returns 500 → ``AllTiersExhausted`` with 5 entries."""

    side = _make_side_effect(
        {model: [httpx.Response(500)] * 2 for model in _DEFAULT_CHAIN},
    )
    route = respx.post(
        "https://openrouter.ai/api/v1/chat/completions",
    ).mock(side_effect=side)

    backend = OpenRouterBackend(settings, ordered_chain=_DEFAULT_CHAIN)
    try:
        with pytest.raises(AllTiersExhausted) as excinfo:
            await backend.complete_chain(prompt="p", response_model=_Echo)
    finally:
        await backend.aclose()

    attempts = excinfo.value.attempts
    assert len(attempts) == 5
    assert [tier for tier, _, _ in attempts] == [0, 1, 2, 3, 4]
    assert [model for _, model, _ in attempts] == list(_DEFAULT_CHAIN)
    for _, _, exc in attempts:
        assert isinstance(exc, httpx.HTTPStatusError)
        assert exc.response.status_code == 500
    # 5 tiers x 2 attempts each.
    assert route.call_count == 10
    assert fake_cache.sets == []


@pytest.mark.asyncio
@respx.mock
async def test_cache_hit_tier1_short_circuits_wire(
    settings: Settings,
    fake_cache: _FakeCache,
) -> None:
    """Tier 1 cache hit returns immediately — no HTTP, no tier 2.

    Pre-seeds tier 1's (model, prompt) slot with a distinct payload from
    tier 2; asserts we get tier 1's value back, proving both the ordering
    invariant and the per-tier cache slot wiring.
    """

    chain = ("tier-one", "tier-two")
    prompt = "p"
    fake_cache.store[_cache_key("tier-one", prompt)] = json.dumps(
        {"ok": True},
    )
    fake_cache.store[_cache_key("tier-two", prompt)] = json.dumps(
        {"ok": False},
    )
    route = respx.post(
        "https://openrouter.ai/api/v1/chat/completions",
    ).mock(return_value=httpx.Response(500))

    backend = OpenRouterBackend(settings, ordered_chain=chain)
    try:
        out = await backend.complete_chain(
            prompt=prompt,
            response_model=_Echo,
        )
    finally:
        await backend.aclose()

    assert out.ok is True
    assert route.call_count == 0
    # Cache hit path must not write back.
    assert fake_cache.sets == []


@pytest.mark.asyncio
@respx.mock
async def test_malformed_json_tier1_advances_to_tier2(
    settings: Settings,
    fake_cache: _FakeCache,
) -> None:
    """Tier 1 returns HTTP 200 with an inner content that fails validation.

    Inside ``_call``, ``_Echo.model_validate_json("not json")`` raises
    ``ValidationError`` which is in ``_RETRYABLE``. Tenacity retries
    once, tier 1 gives up after 2 attempts, chain advances to tier 2.
    """

    chain = ("tier-one", "tier-two")
    side = _make_side_effect(
        {
            "tier-one": [
                httpx.Response(200, json=_raw_body("not json")),
                httpx.Response(200, json=_raw_body("still not json")),
            ],
            "tier-two": [
                httpx.Response(200, json=_ok_body({"ok": True})),
            ],
        },
    )
    route = respx.post(
        "https://openrouter.ai/api/v1/chat/completions",
    ).mock(side_effect=side)

    backend = OpenRouterBackend(settings, ordered_chain=chain)
    try:
        out = await backend.complete_chain(prompt="p", response_model=_Echo)
    finally:
        await backend.aclose()

    assert out.ok is True
    # 2 tier-1 attempts + 1 tier-2 success.
    assert route.call_count == 3
    models_hit = [json.loads(call.request.content)["model"] for call in route.calls]
    assert models_hit == ["tier-one", "tier-one", "tier-two"]
    assert [k for k, _ in fake_cache.sets] == [_cache_key("tier-two", "p")]


def test_default_chain_matches_settings_toml() -> None:
    """The shipped ``settings.toml`` must name the canonical 5 models in order."""

    _clear_user_caches()
    try:
        cfg = get_settings()
    finally:
        _clear_user_caches()
    assert cfg.agent.llm.fallback_chain == list(_DEFAULT_CHAIN)


@pytest.mark.asyncio
@respx.mock
async def test_five_tier_integration_last_tier_wins(
    settings: Settings,
    fake_cache: _FakeCache,
) -> None:
    """Default-chain backend: tiers 1-4 fail with 500, tier 5 succeeds."""

    per_model = {
        model: [httpx.Response(500), httpx.Response(500)]
        for model in _DEFAULT_CHAIN[:-1]
    }
    per_model[_DEFAULT_CHAIN[-1]] = [
        httpx.Response(200, json=_ok_body({"ok": True})),
    ]
    side = _make_side_effect(per_model)
    route = respx.post(
        "https://openrouter.ai/api/v1/chat/completions",
    ).mock(side_effect=side)

    # No ``ordered_chain`` kwarg — backend reads from settings.
    settings.agent.llm.fallback_chain = list(_DEFAULT_CHAIN)
    backend = OpenRouterBackend(settings)
    try:
        out = await backend.complete_chain(prompt="p", response_model=_Echo)
    finally:
        await backend.aclose()

    assert out.ok is True
    # 4 failing tiers x 2 attempts + 1 successful tier-5 call.
    assert route.call_count == 9
    last_model = json.loads(route.calls[-1].request.content)["model"]
    assert last_model == _DEFAULT_CHAIN[-1]
    # Single cache write on tier-5's key.
    assert [k for k, _ in fake_cache.sets] == [
        _cache_key(_DEFAULT_CHAIN[-1], "p"),
    ]
