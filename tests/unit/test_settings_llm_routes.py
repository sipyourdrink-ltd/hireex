"""``/settings/llm`` and ``/settings/keys`` routes, offline.

The settings store is an in-memory dict; the Ollama server is an
``httpx.MockTransport``. Keys are write-only: no response may carry them.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import httpx
import pytest

from api.main import app
from api.routes import settings as settings_routes, settings_llm
from core.llm import local

OWN_KEY = "sk-or-canary-7f3a"
TAVILY_KEY = "tvly-canary-91c2"


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """One in-memory ``user_settings`` row with COALESCE-style saves."""
    from core import settings_store

    row: dict[str, Any] = dict(settings_store._DEFAULTS)

    def _load(user_id: object | None = None) -> dict[str, Any]:
        return dict(row)

    def _save(user_id: object, data: dict[str, Any]) -> None:
        row.update({key: value for key, value in data.items() if value is not None})

    for module in (settings_llm, settings_routes):
        monkeypatch.setattr(module, "load_user_settings", _load)
        monkeypatch.setattr(module, "save_user_settings", _save)
    return row


@pytest.fixture
def ollama(
    monkeypatch: pytest.MonkeyPatch,
) -> Callable[[Callable[[httpx.Request], httpx.Response]], None]:
    """Route the probe helpers through a mock transport."""

    def install(handler: Callable[[httpx.Request], httpx.Response]) -> None:
        monkeypatch.setattr(
            local,
            "_client",
            lambda timeout: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        )

    return install


async def _call(method: str, path: str, **kwargs: Any) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://localhost:8080"
    ) as client:
        return await client.request(method, path, **kwargs)


@pytest.mark.asyncio
async def test_default_is_off_with_default_local_address(
    store: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(local.LOCAL_BASE_URL_ENV, raising=False)
    resp = await _call("GET", "/settings/llm")
    assert resp.status_code == 200
    assert resp.json() == {
        "mode": "none",
        "local": {
            "base_url": "http://localhost:11434",
            "model": None,
            "base_url_editable": False,
        },
        "own_key": {"key_set": False},
    }


@pytest.fixture
def lite(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Single-user lite mode: the user may set the Ollama address."""
    from core.config import _SETTINGS_CACHE

    monkeypatch.setenv("HIREEX_AUTH__LOCAL_SINGLE_USER", "true")
    monkeypatch.setenv("HIREEX_AUTH__COOKIE_SECURE", "false")
    _SETTINGS_CACHE.clear()
    yield
    _SETTINGS_CACHE.clear()


@pytest.mark.asyncio
async def test_multi_user_users_choose_a_model_only(
    store: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Outside lite mode only the operator sets the Ollama address (review)."""
    monkeypatch.setenv(local.LOCAL_BASE_URL_ENV, "http://ollama.internal:11434")
    other = await _call(
        "PUT",
        "/settings/llm",
        json={"mode": "local", "local": {"base_url": "http://10.0.0.5:11434"}},
    )
    assert other.status_code == 403
    assert other.json()["detail"]["kind"] == "local_base_url_operator_only"
    assert not store.get("llm_local_base_url")
    probe = await _call(
        "GET", "/settings/llm/local/models", params={"base_url": "http://10.0.0.5"}
    )
    assert probe.status_code == 403
    ok = await _call(
        "PUT", "/settings/llm", json={"mode": "local", "local": {"model": "llama3.2"}}
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["local"] == {
        "base_url": "http://ollama.internal:11434",
        "model": "llama3.2",
        "base_url_editable": False,
    }
    # A value stored earlier (e.g. before this rule) is ignored.
    store["llm_local_base_url"] = "http://10.0.0.5:11434"
    view = await _call("GET", "/settings/llm")
    assert view.json()["local"]["base_url"] == "http://ollama.internal:11434"


@pytest.mark.asyncio
async def test_own_key_mode_needs_a_key(store: dict[str, Any]) -> None:
    resp = await _call("PUT", "/settings/llm", json={"mode": "own_key"})
    assert resp.status_code == 422
    assert resp.json()["detail"]["kind"] == "llm_key_missing"


@pytest.mark.asyncio
async def test_key_is_write_only(store: dict[str, Any]) -> None:
    resp = await _call(
        "PUT", "/settings/llm", json={"mode": "own_key", "own_key": {"key": OWN_KEY}}
    )
    assert resp.status_code == 200
    assert resp.json()["mode"] == "own_key"
    assert resp.json()["own_key"] == {"key_set": True}
    assert store["openrouter_api_key"] == OWN_KEY
    # The key never comes back: not here, not on GET, not on the legacy route.
    assert OWN_KEY not in resp.text
    for path in ("/settings/llm", "/settings", "/settings/keys"):
        got = await _call("GET", path)
        assert got.status_code == 200, path
        assert OWN_KEY not in got.text, path
    legacy = (await _call("GET", "/settings")).json()
    assert legacy["openrouter_api_key"] is None


@pytest.mark.asyncio
async def test_switch_local_and_back_keeps_both_settings(
    store: dict[str, Any], lite: None
) -> None:
    resp = await _call(
        "PUT",
        "/settings/llm",
        json={
            "mode": "local",
            "local": {
                "base_url": "http://host.docker.internal:11434/v1/",
                "model": "llama3.2",
            },
            "own_key": {"key": OWN_KEY},
        },
    )
    assert resp.status_code == 200
    assert resp.json() == {
        "mode": "local",
        "local": {
            "base_url": "http://host.docker.internal:11434",
            "model": "llama3.2",
            "base_url_editable": True,
        },
        "own_key": {"key_set": True},
    }
    assert store["backend"] == "ollama"

    back = await _call("PUT", "/settings/llm", json={"mode": "own_key"})
    assert back.json()["mode"] == "own_key"
    assert back.json()["local"]["model"] == "llama3.2"

    off = await _call("PUT", "/settings/llm", json={"mode": "none"})
    assert off.json()["mode"] == "none"
    assert store["backend"] == "none"


@pytest.mark.asyncio
async def test_local_mode_rejects_non_http_address(store: dict[str, Any]) -> None:
    resp = await _call(
        "PUT",
        "/settings/llm",
        json={"mode": "local", "local": {"base_url": "file:///etc/passwd"}},
    )
    assert resp.status_code == 422
    assert resp.json()["detail"]["kind"] == "invalid_base_url"


@pytest.mark.asyncio
async def test_models_listing(store: dict[str, Any], ollama: Any) -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(
            200, json={"data": [{"id": "llama3.2"}, {"id": "qwen2.5"}]}
        )

    ollama(handler)
    resp = await _call(
        "GET",
        "/settings/llm/local/models",
        params={"base_url": "http://localhost:11434"},
    )
    assert resp.status_code == 200
    assert resp.json() == {"models": ["llama3.2", "qwen2.5"]}
    assert seen == ["http://localhost:11434/v1/models"]


@pytest.mark.asyncio
async def test_models_listing_unreachable_and_invalid(
    store: dict[str, Any], ollama: Any
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    ollama(handler)
    resp = await _call(
        "GET",
        "/settings/llm/local/models",
        params={"base_url": "http://localhost:11434"},
    )
    assert resp.status_code == 502
    assert resp.json()["detail"]["kind"] == "local_model_unreachable"
    assert "Cannot reach" in resp.json()["detail"]["detail"]

    bad = await _call(
        "GET",
        "/settings/llm/local/models",
        params={"base_url": "gopher://localhost:70"},
    )
    assert bad.status_code == 422


@pytest.mark.asyncio
async def test_test_endpoint_ok_and_fail(store: dict[str, Any], ollama: Any) -> None:
    def ok(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "llama3.2"}]})
        assert request.url.path == "/api/chat"
        return httpx.Response(200, json={"message": {"role": "assistant", "content": "OK"}})

    ollama(ok)
    resp = await _call(
        "POST",
        "/settings/llm/local/test",
        json={"base_url": "http://localhost:11434", "model": "llama3.2"},
    )
    assert resp.json() == {"ok": True, "message": "llama3.2 answered."}

    def fail(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    ollama(fail)
    resp = await _call(
        "POST",
        "/settings/llm/local/test",
        json={"base_url": "http://localhost:11434", "model": "llama3.2"},
    )
    assert resp.status_code == 200
    assert resp.json()["ok"] is False
    assert "Cannot reach" in resp.json()["message"]


@pytest.mark.asyncio
async def test_service_keys_shape_and_tavily_notice(store: dict[str, Any]) -> None:
    resp = await _call("GET", "/settings/keys")
    assert resp.json() == {
        "openrouter": {
            "key_set": False,
            "enabled": False,
            "used_for": "AI provider (own key)",
            "notice": None,
        },
        "tavily": {
            "key_set": False,
            "enabled": False,
            "used_for": "web search",
            "notice": settings_llm.TAVILY_NOTICE,
        },
    }
    unacknowledged = await _call(
        "PUT", "/settings/keys/tavily", json={"key": TAVILY_KEY}
    )
    assert unacknowledged.status_code == 422
    assert unacknowledged.json()["detail"]["kind"] == "notice_not_acknowledged"
    assert store.get("tavily_api_key") is None
    put = await _call(
        "PUT",
        "/settings/keys/tavily",
        json={"key": TAVILY_KEY, "notice_acknowledged": True},
    )
    assert put.status_code == 200
    assert put.json()["key_set"] is True
    assert put.json()["enabled"] is True
    assert TAVILY_KEY not in put.text
    assert store["tavily_api_key"] == TAVILY_KEY

    cleared = await _call("PUT", "/settings/keys/tavily", json={"key": ""})
    assert cleared.json()["key_set"] is False
    unknown = await _call("PUT", "/settings/keys/other", json={"key": "x"})
    assert unknown.status_code == 422


def test_openapi_exposes_the_settings_schemas() -> None:
    schemas = app.openapi()["components"]["schemas"]
    for name in (
        "LLMSettings",
        "LLMSettingsUpdate",
        "LocalModels",
        "LocalModelTest",
        "LocalModelTestResult",
        "ServiceKeys",
        "SetupStatus",
    ):
        assert name in schemas, name
    assert schemas["OwnKeyUpdate"]["properties"]["key"]["writeOnly"] is True
    assert "key" not in schemas["OwnKeyStatus"]["properties"]
