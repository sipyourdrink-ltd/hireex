"""MT-890: ``complete()`` honours ``fallback_chain_max_billable_cents``.

Pre-MT-890 the 2-tier ``complete()`` path had no budget guard: on a 5xx
storm the primary's 2 tenacity attempts plus the fallback's 2 attempts
yielded 4 paid wire calls per logical request with no early exit.

These tests pin that the budget cap is checked before the fallback is
attempted, mirroring the ``complete_chain`` / ``complete_text_chain``
contract already covered by ``test_openrouter_fallback_chain.py`` and
``test_openrouter_text_chain_budget.py``.
"""

from __future__ import annotations

from collections.abc import Callable
import json
from typing import Any

import httpx
from pydantic import BaseModel
import pytest
import respx

from core.cache import redis_helper
from core.config import Settings
from core.llm.backends import openrouter as backend_mod
from core.llm.backends.openrouter import OpenRouterBackend


class _Echo(BaseModel):
    ok: bool


class _FakeCache:
    async def get_llm_response(self, key: str) -> str | None:
        return None

    async def set_llm_response(self, key: str, value: str) -> None:
        pass


@pytest.fixture(autouse=True)
def _neutralize_user_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(backend_mod, "load_user_settings", lambda *a, **kw: {})


@pytest.fixture(autouse=True)
def _neutralize_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(redis_helper, "cache", _FakeCache())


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


def _ok_body(payload: dict[str, Any]) -> dict[str, Any]:
    return {"choices": [{"message": {"content": json.dumps(payload)}}]}


@pytest.mark.asyncio
@respx.mock
async def test_complete_budget_cap_skips_fallback(
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Primary rack x 2 + fallback rack > cap -- fallback is never attempted.

    Sonnet (0.45¢) primary burns 2 attempts = 0.9¢ ≈ 1¢ rounded.
    Cap is set to 1¢.  Haiku fallback (0.12¢) would push to 1.12¢,
    which exceeds the cap — so ``complete()`` must re-raise the original
    exception without touching the fallback model.
    """
    primary = "anthropic/claude-sonnet-4.6"
    fallback = "anthropic/claude-haiku-4.5"

    side = _make_side_effect(
        {
            primary: [httpx.Response(502), httpx.Response(502)],
            fallback: [httpx.Response(200, json=_ok_body({"ok": True}))],
        },
    )
    route = respx.post(
        "https://openrouter.ai/api/v1/chat/completions",
    ).mock(side_effect=side)

    from core import config as _cfg

    monkeypatch.setattr(
        _cfg.get_settings().openrouter,
        "fallback_chain_max_billable_cents",
        1,
    )

    backend = OpenRouterBackend(
        settings,
        model_default=primary,
        model_fallback=fallback,
    )
    try:
        with pytest.raises(httpx.HTTPStatusError):
            await backend.complete(prompt="p", response_model=_Echo)
    finally:
        await backend.aclose()

    # Only the two primary attempts should have fired; fallback untouched.
    models_hit = [json.loads(c.request.content)["model"] for c in route.calls]
    assert models_hit == [primary, primary]


@pytest.mark.asyncio
@respx.mock
async def test_complete_budget_cap_allows_fallback_when_cap_high(
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """High cap (100¢) lets the fallback tier fire as before.

    Regression guard: the budget check must not regress the normal
    primary-fails → fallback-succeeds happy path.
    """
    primary = "anthropic/claude-sonnet-4.6"
    fallback = "anthropic/claude-haiku-4.5"

    side = _make_side_effect(
        {
            primary: [httpx.Response(502), httpx.Response(502)],
            fallback: [httpx.Response(200, json=_ok_body({"ok": True}))],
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

    backend = OpenRouterBackend(
        settings,
        model_default=primary,
        model_fallback=fallback,
    )
    try:
        result = await backend.complete(prompt="p", response_model=_Echo)
    finally:
        await backend.aclose()

    assert result.ok is True
    models_hit = [json.loads(c.request.content)["model"] for c in route.calls]
    assert models_hit == [primary, primary, fallback]


@pytest.mark.asyncio
@respx.mock
async def test_complete_free_models_always_allow_fallback(
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Free-tier models (rack=0) never hit the budget cap.

    Both tiers have 0¢ rack rate; even a 1¢ cap must not block
    the fallback since 0 + 0 = 0 ≤ 1.
    """
    primary = "openai/gpt-oss-120b:free"
    fallback = "tencent/hy3-preview:free"

    side = _make_side_effect(
        {
            primary: [httpx.Response(502), httpx.Response(502)],
            fallback: [httpx.Response(200, json=_ok_body({"ok": True}))],
        },
    )
    respx.post(
        "https://openrouter.ai/api/v1/chat/completions",
    ).mock(side_effect=side)

    from core import config as _cfg

    monkeypatch.setattr(
        _cfg.get_settings().openrouter,
        "fallback_chain_max_billable_cents",
        1,
    )

    backend = OpenRouterBackend(
        settings,
        model_default=primary,
        model_fallback=fallback,
    )
    try:
        result = await backend.complete(prompt="p", response_model=_Echo)
    finally:
        await backend.aclose()

    assert result.ok is True
