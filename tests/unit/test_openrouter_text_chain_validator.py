"""MT-939: ``complete_text_chain`` walks tiers when the caller's content
validator rejects a tier's HTTP-200 response.

The pre-MT-939 chain only escalated on transport / 5xx / pydantic
errors. A free model that returned prose-only HTTP-200 (no
``<profile_json>`` block) terminated the walk on tier 0 and the user
saw "Try again — free-tier models occasionally drop the wrapper tags".
This test pins the new behaviour: a ``ValueError`` from ``validate``
counts as a tier-fall-through condition, so the chain advances to the
next model and returns the first content that clears the validator.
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

# User-less backend mechanics: run as an opted-in CLI command (review).
pytestmark = pytest.mark.usefixtures("operator_cli")


@pytest.fixture(autouse=True)
def _neutralize_user_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(backend_mod, "load_user_settings", lambda *a, **kw: {})


class _FakeCache:
    """Dict-backed Redis stand-in (text-chain does not cache, but the
    ctor-time import is wired regardless)."""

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


def _profile_block_validator(raw: str) -> None:
    """Mirror ``api.routes.auto_profile._extract_profile_block`` semantics.

    Only checks the wrapper exists; raises :class:`ValueError` when the
    response is prose-only. The real extractor returns the JSON body —
    return value is ignored by the chain walker.
    """
    import re

    tag = re.compile(r"<profile_json>(.+?)</profile_json>", re.DOTALL)
    if tag.search(raw):
        return
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", raw, re.DOTALL)
    if fence:
        return
    trimmed = raw.strip()
    if trimmed.startswith("{") and trimmed.endswith("}"):
        return
    raise ValueError("no profile block")


@pytest.mark.asyncio
@respx.mock
async def test_validator_failure_advances_to_next_tier(
    settings: Settings,
    fake_cache: _FakeCache,
) -> None:
    """First three tiers return prose-only 200s; tier 4 returns wrapped JSON.

    Models 1-3 mimic the broken-nemotron mode: HTTP-200 with text that
    lacks the ``<profile_json>`` wrapper. The validator raises
    ``ValueError`` for each, the chain walks past them, and tier 4
    returns the first response that clears the validator.
    """
    chain = (
        "openai/gpt-oss-120b:free",
        "inclusionai/ling-2.6-1t:free",
        "tencent/hy3-preview:free",
        "nvidia/nemotron-3-super-120b-a12b:free",
        "z-ai/glm-4.5-air:free",
    )
    valid_block = '<profile_json>{"candidateProfile": {}}</profile_json>'
    side = _make_side_effect(
        {
            chain[0]: [httpx.Response(200, json=_text_body("Sure! Here is..."))],
            chain[1]: [httpx.Response(200, json=_text_body("plain prose only"))],
            chain[2]: [httpx.Response(200, json=_text_body("no JSON wrapper"))],
            chain[3]: [httpx.Response(200, json=_text_body(valid_block))],
        },
    )
    route = respx.post(
        "https://openrouter.ai/api/v1/chat/completions",
    ).mock(side_effect=side)

    backend = OpenRouterBackend(settings, ordered_chain=chain)
    try:
        content, model_used, _ = await backend.complete_text_chain(
            prompt="p",
            chain=chain,
            max_tokens=10,
            validate=_profile_block_validator,
        )
    finally:
        await backend.aclose()

    assert "<profile_json>" in content
    assert model_used == chain[3]
    # 1 wire call per tier (no tenacity retries since 200s clear the
    # transport-level retry predicate); 4 tiers consumed before tier 4
    # cleared the validator.
    assert route.call_count == 4
    hit_models = [json.loads(c.request.content)["model"] for c in route.calls]
    assert hit_models == list(chain[:4])


@pytest.mark.asyncio
@respx.mock
async def test_validator_failure_on_every_tier_raises(
    settings: Settings,
    fake_cache: _FakeCache,
) -> None:
    """When every tier returns prose-only, the chain raises ``AllTiersExhausted``."""
    chain = (
        "openai/gpt-oss-120b:free",
        "z-ai/glm-4.5-air:free",
    )
    side = _make_side_effect(
        {
            chain[0]: [httpx.Response(200, json=_text_body("prose"))],
            chain[1]: [httpx.Response(200, json=_text_body("more prose"))],
        },
    )
    respx.post(
        "https://openrouter.ai/api/v1/chat/completions",
    ).mock(side_effect=side)

    backend = OpenRouterBackend(settings, ordered_chain=chain)
    try:
        with pytest.raises(AllTiersExhausted) as excinfo:
            await backend.complete_text_chain(
                prompt="p",
                chain=chain,
                max_tokens=10,
                validate=_profile_block_validator,
            )
    finally:
        await backend.aclose()

    attempts = excinfo.value.attempts
    assert len(attempts) == len(chain)
    # Each attempt's exception is the validator's ``ValueError``, not a
    # transport error.
    for _, _, exc in attempts:
        assert isinstance(exc, ValueError)


@pytest.mark.asyncio
@respx.mock
async def test_validator_skipped_when_not_provided(
    settings: Settings,
    fake_cache: _FakeCache,
) -> None:
    """Pre-MT-939 callers (no ``validate``) keep the legacy walk semantics.

    A successful 200 returns immediately even if the body is prose.
    Pins backwards-compatibility for ``settings.py`` /
    ``archetype_classifier.py`` callers that parse content downstream.
    """
    chain = ("openai/gpt-oss-120b:free",)
    side = _make_side_effect(
        {chain[0]: [httpx.Response(200, json=_text_body("plain prose"))]},
    )
    respx.post(
        "https://openrouter.ai/api/v1/chat/completions",
    ).mock(side_effect=side)

    backend = OpenRouterBackend(settings, ordered_chain=chain)
    try:
        content, _, _ = await backend.complete_text_chain(
            prompt="p",
            chain=chain,
            max_tokens=10,
        )
    finally:
        await backend.aclose()

    assert content == "plain prose"
