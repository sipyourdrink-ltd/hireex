"""Every local model call sends a context window (``options.num_ctx``).

Ollama's OpenAI-compatible endpoint has no per-request context size, so
local calls use the native ``/api/chat``. Offline: Ollama is a mock that
records each request body.
"""

from __future__ import annotations

import json
from typing import Any

import httpx
from pydantic import BaseModel
import pytest
import respx

from core.config import get_settings
from core.llm import local
from core.llm.backends import openrouter as ormod
from core.posting_fields import model_client

USER = "00000000-0000-0000-0000-0000000000aa"


class _Out(BaseModel):
    ok: bool


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(local.LOCAL_NUM_CTX_ENV, raising=False)
    monkeypatch.delenv(local.LOCAL_BASE_URL_ENV, raising=False)
    from core.cache import redis_helper

    async def _miss(*_a: Any, **_k: Any) -> None:
        return None

    monkeypatch.setattr(redis_helper.cache, "get_llm_response", _miss, raising=False)
    monkeypatch.setattr(redis_helper.cache, "set_llm_response", _miss, raising=False)


def _row(monkeypatch: pytest.MonkeyPatch, row: dict[str, Any]) -> None:
    monkeypatch.setattr(ormod, "load_user_settings", lambda *_a, **_k: dict(row))


class _Ollama:
    """Records requests; answers like Ollama's native chat endpoint."""

    def __init__(self, content: str = '{"ok": true}') -> None:
        self.bodies: list[dict[str, Any]] = []
        self.urls: list[str] = []
        self.content = content

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.urls.append(str(request.url))
        self.bodies.append(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "model": "m",
                "message": {"role": "assistant", "content": self.content},
                "done": True,
                "done_reason": "stop",
                "prompt_eval_count": 7,
                "eval_count": 3,
            },
        )


@pytest.mark.parametrize(
    ("raw", "expected"),
    [(None, 8192), ("16384", 16384), ("512", 2048), ("999999", 131072), ("lots", 8192)],
)
def test_local_num_ctx_setting(
    monkeypatch: pytest.MonkeyPatch, raw: str | None, expected: int
) -> None:
    if raw is not None:
        monkeypatch.setenv(local.LOCAL_NUM_CTX_ENV, raw)
    assert local.local_num_ctx() == expected


def test_openai_shape_maps_native_answers() -> None:
    shaped = local.openai_shape(
        {
            "model": "m",
            "message": {"role": "assistant", "content": "hi"},
            "prompt_eval_count": 2,
            "eval_count": 1,
        }
    )
    assert shaped["choices"][0]["message"]["content"] == "hi"
    assert shaped["usage"] == {
        "prompt_tokens": 2,
        "completion_tokens": 1,
        "total_tokens": 3,
    }
    assert local.openai_shape({"error": "model not found"}) == {
        "error": {"message": "model not found"}
    }
    assert local.openai_shape({"model": "m"})["choices"] == []


@pytest.mark.asyncio
async def test_model_picked_in_settings_gets_num_ctx_on_every_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The model a user picks in settings (no hireex- variant needed).
    _row(monkeypatch, {"backend": "ollama", "llm_local_model": "ministral-3:3b"})
    monkeypatch.setenv(local.LOCAL_NUM_CTX_ENV, "12288")
    rec = _Ollama()
    backend = ormod.OpenRouterBackend(
        get_settings(),
        client=httpx.AsyncClient(transport=httpx.MockTransport(rec)),
        user_id=USER,
    )
    assert (await backend.complete(prompt="score", response_model=_Out)).ok is True
    text, model_used, _ = await backend.complete_text_chain(
        prompt="profile", chain=("x",)
    )
    assert json.loads(text) == {"ok": True}
    assert model_used == "ministral-3:3b"
    assert rec.urls == ["http://localhost:11434/api/chat"] * 2
    structured, plain = rec.bodies
    assert structured["options"] == {"num_ctx": 12288, "temperature": 0.1}
    assert structured["format"] == "json"
    assert structured["stream"] is False
    assert structured["messages"] == [{"role": "user", "content": "score"}]
    assert plain["options"]["num_ctx"] == 12288
    assert "num_predict" in plain["options"]
    assert "format" not in plain
    assert backend.pop_last_call_meta()[:2] == (7, 3)
    await backend.aclose()


@pytest.mark.asyncio
async def test_own_key_mode_request_is_unchanged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _row(
        monkeypatch,
        {
            "backend": "openrouter",
            "openrouter_api_key": "sk-or-own",
            "model_default": "vendor/m",
            "model_fallback": "vendor/m",
            "base_url": "https://provider.example.com/api/v1",
        },
    )
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200, json={"choices": [{"message": {"content": '{"ok": true}'}}]}
        )

    backend = ormod.OpenRouterBackend(
        get_settings(),
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        user_id=USER,
    )
    await backend.complete(prompt="p", response_model=_Out)
    assert str(seen[0].url) == "https://provider.example.com/api/v1/chat/completions"
    body = json.loads(seen[0].content)
    assert body["response_format"] == {"type": "json_object"}
    assert "options" not in body
    await backend.aclose()


@pytest.mark.asyncio
async def test_model_test_sends_num_ctx() -> None:
    rec = _Ollama("OK")
    async with httpx.AsyncClient(transport=httpx.MockTransport(rec)) as client:
        ok, _ = await local.check_local_model(
            "http://localhost:11434/v1", "ministral-3:3b", client=client
        )
    assert ok is True
    assert rec.urls == ["http://localhost:11434/api/chat"]
    assert rec.bodies[0]["options"]["num_ctx"] == 8192


@pytest.mark.asyncio
async def test_posting_fields_local_call_sends_num_ctx() -> None:
    selection = model_client.UserModelSelection(
        mode="local",
        base_url="http://localhost:11434/v1",
        model="ministral-3:3b",
        api_key=None,
    )
    request = model_client.ModelCallRequest(
        system_prompt="Extract fields.",
        posting_text="A posting.",
        model="ministral-3:3b",
    )
    content = json.dumps(
        {"fields": {"title": "Engineer"}, "evidence": {"title": "Engineer"}}
    )
    with respx.mock(assert_all_called=True) as router:
        route = router.post("http://localhost:11434/api/chat").mock(
            return_value=httpx.Response(
                200,
                json={
                    "model": "ministral-3:3b",
                    "message": {"role": "assistant", "content": content},
                    "prompt_eval_count": 5,
                    "eval_count": 4,
                },
            )
        )
        response = await model_client.invoke_user_model(selection, request)
    body = json.loads(route.calls[0].request.content)
    assert body["options"] == {"num_ctx": 8192, "temperature": 0}
    assert body["format"] == "json"
    assert response.fields == {"title": "Engineer"}
    assert response.tokens_used == 9
