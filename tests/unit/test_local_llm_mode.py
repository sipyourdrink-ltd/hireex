"""Local models (Ollama) — backend routing and probe helpers, offline.

Every HTTP call goes through an ``httpx.MockTransport`` that records the
request; nothing leaves the process. In local mode the backend must call
only the user's Ollama address — never another provider — and send no key.
"""

from __future__ import annotations

import json
import socket
from typing import Any
from uuid import uuid4

import httpx
import pytest
from core.config import get_settings
from core.llm import local
from core.llm.backends import openrouter as ormod
from core.llm.errors import UserApiKeyMissingError
from pydantic import BaseModel

USER = uuid4()


class _Out(BaseModel):
    ok: bool


def _chat_ok(content: str) -> dict[str, Any]:
    return {
        "id": "x",
        "choices": [{"message": {"role": "assistant", "content": content}}],
        "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
    }


def _ollama_ok(content: str) -> dict[str, Any]:
    """Ollama's native ``/api/chat`` answer."""
    return {
        "model": "llama3.2",
        "message": {"role": "assistant", "content": content},
        "done": True,
        "prompt_eval_count": 1,
        "eval_count": 1,
    }


class _Recorder:
    """MockTransport handler that records every request."""

    def __init__(self, content: str = '{"ok": true}') -> None:
        self.requests: list[httpx.Request] = []
        self.content = content

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.path == "/api/chat":
            return httpx.Response(200, json=_ollama_ok(self.content))
        return httpx.Response(200, json=_chat_ok(self.content))


def _settings(monkeypatch: pytest.MonkeyPatch, row: dict[str, Any]) -> None:
    def _load(user_id: object | None = None) -> dict[str, Any]:
        base = {
            "backend": "openrouter",
            "model_default": "vendor/remote-model",
            "model_fallback": "vendor/remote-fallback",
            "base_url": "https://provider.example.com/api/v1",
            "openrouter_api_key": None,
        }
        base.update(row)
        return base

    monkeypatch.setattr(ormod, "load_user_settings", _load)


@pytest.fixture(autouse=True)
def _local_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    def resolve(host: str, port: int, *_args: Any, **_kwargs: Any) -> list[Any]:
        assert host == "localhost"
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))]

    monkeypatch.setattr(local.socket, "getaddrinfo", resolve)


@pytest.fixture(autouse=True)
def _no_llm_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the Redis response cache out of the way."""
    from core.cache import redis_helper

    async def _miss(*_a: Any, **_k: Any) -> None:
        return None

    monkeypatch.setattr(redis_helper.cache, "get_llm_response", _miss, raising=False)
    monkeypatch.setattr(redis_helper.cache, "set_llm_response", _miss, raising=False)


LOCAL_ROW = {
    "backend": "ollama",
    "llm_local_base_url": "http://localhost:11434",
    "llm_local_model": "llama3.2",
    # A stored own key must stay unused in local mode.
    "openrouter_api_key": "sk-or-stored",
}


@pytest.mark.asyncio
async def test_local_mode_calls_only_the_local_server(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _settings(monkeypatch, LOCAL_ROW)
    rec = _Recorder()
    client = httpx.AsyncClient(transport=httpx.MockTransport(rec))
    backend = ormod.OpenRouterBackend(
        get_settings(),
        client=client,
        # Overrides a caller might pass must not route the call elsewhere.
        base_url="https://provider.example.com/api/v1",
        model_default="vendor/remote-model",
        model_fallback="vendor/remote-fallback",
        ordered_chain=("vendor/a", "vendor/b"),
        user_id=USER,
    )
    out = await backend.complete(prompt="hi", response_model=_Out)
    assert out.ok is True
    await backend.complete_chain(prompt="hi", response_model=_Out, chain=("vendor/c",))
    text, model_used, _ = await backend.complete_text_chain(
        prompt="hi", chain=("vendor/d",)
    )
    assert model_used == "llama3.2"
    assert json.loads(text) == {"ok": True}

    assert rec.requests, "no request was made"
    for req in rec.requests:
        assert str(req.url) == "http://localhost:11434/api/chat"
        body = json.loads(req.content)
        assert body["model"] == "llama3.2"
        assert body["options"]["num_ctx"] == 8192
        assert body["stream"] is False
        assert "authorization" not in {k.lower() for k in req.headers}
    await backend.aclose()


@pytest.mark.asyncio
async def test_own_key_mode_still_uses_the_own_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _settings(monkeypatch, {"backend": "openrouter", "openrouter_api_key": "sk-or-own"})
    rec = _Recorder()
    client = httpx.AsyncClient(transport=httpx.MockTransport(rec))
    backend = ormod.OpenRouterBackend(get_settings(), client=client, user_id=USER)
    await backend.complete(prompt="hi", response_model=_Out)
    req = rec.requests[0]
    assert req.url.host == "provider.example.com"
    assert req.headers["authorization"] == "Bearer sk-or-own"
    await backend.aclose()


def test_mode_none_switches_ai_off_even_with_a_stored_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _settings(monkeypatch, {"backend": "none", "openrouter_api_key": "sk-or-own"})
    with pytest.raises(UserApiKeyMissingError):
        ormod.OpenRouterBackend(get_settings(), user_id=USER)


def test_local_mode_without_model_is_off(monkeypatch: pytest.MonkeyPatch) -> None:
    _settings(monkeypatch, {"backend": "ollama", "llm_local_model": None})
    with pytest.raises(UserApiKeyMissingError) as excinfo:
        ormod.OpenRouterBackend(get_settings(), user_id=USER)
    assert excinfo.value.local_model_missing is True
    assert "Choose a local model" in str(excinfo.value)


@pytest.mark.parametrize(
    ("row", "mode"),
    [
        ({"backend": "ollama"}, "local"),
        ({"backend": "none", "openrouter_api_key": "k"}, "none"),
        ({"backend": "openrouter", "openrouter_api_key": "k"}, "own_key"),
        ({"backend": "openrouter", "openrouter_api_key": " "}, "none"),
        ({}, "none"),
    ],
)
def test_llm_mode_mapping(row: dict[str, Any], mode: str) -> None:
    assert local.llm_mode(row) == mode


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("http://localhost:11434", "http://localhost:11434"),
        ("http://localhost:11434/", "http://localhost:11434"),
        ("http://host.docker.internal:11434/v1", "http://host.docker.internal:11434"),
        ("https://ollama.example.com/base/v1/", "https://ollama.example.com/base"),
    ],
)
def test_normalize_base_url_accepts_http_and_strips_v1(raw: str, expected: str) -> None:
    assert local.normalize_base_url(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "file:///etc/passwd",
        "ftp://localhost:11434",
        "localhost:11434",
        "http://user:pw@localhost:11434",
        "http://localhost:11434/?x=1",
        "http://",
    ],
)
def test_normalize_base_url_rejects_other_schemes_and_credentials(raw: str) -> None:
    with pytest.raises(local.LocalModelError):
        local.normalize_base_url(raw)


def test_default_base_url_comes_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(local.LOCAL_BASE_URL_ENV, raising=False)
    assert local.default_local_base_url() == "http://localhost:11434"
    monkeypatch.setenv(local.LOCAL_BASE_URL_ENV, "http://host.docker.internal:11434")
    assert local.default_local_base_url() == "http://host.docker.internal:11434"


@pytest.mark.asyncio
async def test_list_local_models_reads_v1_models() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        assert request.headers["host"] == "localhost:11434"
        return httpx.Response(
            200, json={"data": [{"id": "qwen2.5"}, {"id": "llama3.2"}]}
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        models = await local.list_local_models("http://localhost:11434", client=client)
    assert models == ["llama3.2", "qwen2.5"]
    assert seen == ["http://127.0.0.1:11434/v1/models"]


@pytest.mark.asyncio
async def test_list_local_models_unreachable_is_a_clear_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(local.LocalModelError, match="Cannot reach"):
            await local.list_local_models("http://localhost:11434", client=client)


@pytest.mark.asyncio
async def test_list_local_models_does_not_follow_redirects() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        assert request.headers["host"] == "localhost:11434"
        return httpx.Response(
            302, headers={"location": "http://redirect.example.com/v1/models"}
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(local.LocalModelError, match="HTTP 302"):
            await local.list_local_models("http://localhost:11434", client=client)
    assert seen == ["http://127.0.0.1:11434/v1/models"]


@pytest.mark.asyncio
async def test_check_local_model_ok_and_failure() -> None:
    def ok(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/chat"
        body = json.loads(request.content)
        assert body["model"] == "llama3.2"
        assert body["options"] == {"num_ctx": 8192, "num_predict": 8}
        return httpx.Response(200, json=_ollama_ok("OK"))

    async with httpx.AsyncClient(transport=httpx.MockTransport(ok)) as client:
        assert await local.check_local_model(
            "http://localhost:11434", "llama3.2", client=client
        ) == (
            True,
            "llama3.2 answered.",
        )

    def missing(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"error": "model not found"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(missing)) as client:
        ok_flag, message = await local.check_local_model(
            "http://localhost:11434", "nope", client=client
        )
    assert ok_flag is False
    assert "HTTP 404" in message

    bad_ok, bad_msg = await local.check_local_model("file:///x", "llama3.2")
    assert bad_ok is False
    assert "http://" in bad_msg
