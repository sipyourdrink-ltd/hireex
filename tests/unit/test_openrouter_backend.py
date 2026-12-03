"""Unit tests for ``OpenRouterBackend``.

Covers the three paths that matter:

1. happy path — primary model returns valid JSON.
2. primary HTTP 5xx exhausts retries -> fallback model succeeds.
3. primary returns unparseable content (``ValidationError``, not retried
   on the same model) -> fallback model succeeds.

All HTTP traffic is mocked via ``respx``.
"""

from __future__ import annotations

import json

import httpx
from pydantic import BaseModel
import pytest
import respx

from core.config import Settings
from core.llm.backends import openrouter as backend_mod
from core.llm.backends.openrouter import OpenRouterBackend

# User-less backend mechanics: run as an opted-in CLI command (review).
pytestmark = pytest.mark.usefixtures("operator_cli")


class _FooOut(BaseModel):
    match_score: int
    reasoning: str


@pytest.fixture(autouse=True)
def _neutralize_user_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the settings-store defaults from overriding the test models.

    A backend built without a user reads ``load_user_settings()``, which
    returns the store defaults (including ``model_default``); these tests
    pin the models through ``OPENROUTER_MODEL_*`` instead.
    """
    monkeypatch.setattr(backend_mod, "load_user_settings", lambda: {})


class _FreshLLMCache:
    """Per-test, dict-backed stand-in for the shared Redis response cache."""

    def __init__(self) -> None:
        self.store: dict[str, str] = {}

    async def get_llm_response(self, key: str) -> str | None:
        return self.store.get(key)

    async def set_llm_response(self, key: str, value: str) -> None:
        self.store[key] = value


@pytest.fixture(autouse=True)
def _isolated_llm_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test reuses prompt "x"; a shared Redis would serve one test's
    cached body to the next (the fallback answer of the 5xx test)."""
    from core.cache import redis_helper

    monkeypatch.setattr(redis_helper, "cache", _FreshLLMCache())


@pytest.fixture
def settings(monkeypatch: pytest.MonkeyPatch) -> Settings:
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-v1-test")
    monkeypatch.setenv("OPENROUTER_MODEL_DEFAULT", "primary")
    monkeypatch.setenv("OPENROUTER_MODEL_FALLBACK", "fallback")
    monkeypatch.setenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1")
    # Bypass the @lru_cache so each test sees a fresh Settings instance.
    return Settings()


@pytest.mark.asyncio
@respx.mock
async def test_primary_happy_path(settings: Settings) -> None:
    route = respx.post("https://openrouter.ai/api/v1/chat/completions").mock(
        return_value=httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {"match_score": 91, "reasoning": "fit"}
                            )
                        }
                    },
                ],
            },
        ),
    )
    backend = OpenRouterBackend(settings)
    try:
        out = await backend.complete(prompt="x", response_model=_FooOut)
        assert out.match_score == 91
        assert out.reasoning == "fit"
        assert route.called
        sent = json.loads(route.calls[0].request.content)
        assert sent["model"] == "primary"
        assert sent["response_format"] == {"type": "json_object"}
    finally:
        await backend.aclose()


@pytest.mark.asyncio
@respx.mock
async def test_falls_back_on_primary_5xx(settings: Settings) -> None:
    route = respx.post("https://openrouter.ai/api/v1/chat/completions").mock(
        side_effect=[
            httpx.Response(503),
            httpx.Response(503),
            httpx.Response(503),
            httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(
                                    {"match_score": 80, "reasoning": "fb"}
                                ),
                            },
                        },
                    ],
                },
            ),
        ],
    )
    backend = OpenRouterBackend(settings)
    try:
        out = await backend.complete(prompt="x", response_model=_FooOut)
        assert out.match_score == 80
        # Two attempts on the primary (stop_after_attempt(2)), then the
        # fallback retries one 5xx and succeeds.
        assert route.call_count == 4
        first_sent = json.loads(route.calls[0].request.content)
        fallback_sent = json.loads(route.calls[-1].request.content)
        assert first_sent["model"] == "primary"
        assert fallback_sent["model"] == "fallback"
    finally:
        await backend.aclose()


@pytest.mark.asyncio
@respx.mock
async def test_falls_back_on_pydantic_validation(settings: Settings) -> None:
    route = respx.post("https://openrouter.ai/api/v1/chat/completions").mock(
        side_effect=[
            httpx.Response(
                200, json={"choices": [{"message": {"content": "not-json"}}]}
            ),
            httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(
                                    {"match_score": 50, "reasoning": "fb"}
                                ),
                            },
                        },
                    ],
                },
            ),
        ],
    )
    backend = OpenRouterBackend(settings)
    try:
        out = await backend.complete(prompt="x", response_model=_FooOut)
        assert out.match_score == 50
        # One primary call (a broken body is not retried), one fallback call.
        assert route.call_count == 2
        models = [json.loads(c.request.content)["model"] for c in route.calls]
        assert models == ["primary", "fallback"]
    finally:
        await backend.aclose()
