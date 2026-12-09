"""``/api/local-models/*``: the integration contract for an external UI client.

Offline: the settings store is an in-memory dict and Ollama is an
``httpx.MockTransport``. Status makes no request unless the mode is local.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Iterator
import json
from typing import Any
from uuid import uuid4

import httpx
import pytest

from api.dependencies import get_db
from api.deps.auth import get_current_user
from api.main import app
from api.routes import settings_llm
from core.db.models import User
from core.llm import local

BASE = "http://localhost:11434"
OWN_KEY = "sk-or-canary-contract-4e1d"
MODELS_BODY = {"data": [{"id": "llama3.2:latest"}, {"id": "qwen2.5:7b"}]}


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """One in-memory ``user_settings`` row."""
    from core import settings_store

    row: dict[str, Any] = dict(settings_store._DEFAULTS)
    monkeypatch.setattr(settings_llm, "load_user_settings", lambda *_a: dict(row))
    monkeypatch.delenv(local.LOCAL_BASE_URL_ENV, raising=False)
    return row


@pytest.fixture
def ollama(monkeypatch: pytest.MonkeyPatch) -> Callable[..., list[str]]:
    """Mock Ollama; returns the list of URLs requested."""
    seen: list[str] = []

    def install(
        *,
        reachable: bool = True,
        chat_status: int = 200,
    ) -> list[str]:
        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(f"{request.method} {request.url}")
            if not reachable:
                raise httpx.ConnectError("refused", request=request)
            if request.url.path.endswith("/v1/models"):
                return httpx.Response(200, json=MODELS_BODY)
            if chat_status != 200:
                return httpx.Response(chat_status, json={"error": "model not found"})
            # Ollama's native chat answer (local calls use /api/chat).
            assert request.url.path == "/api/chat"
            assert json.loads(request.content)["options"]["num_ctx"] == 8192
            return httpx.Response(
                200, json={"message": {"role": "assistant", "content": "OK"}}
            )

        monkeypatch.setattr(
            local,
            "_client",
            lambda timeout: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        )
        return seen

    return install


async def _call(method: str, path: str, **kwargs: Any) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost:8080") as client:
        return await client.request(method, path, **kwargs)


# --------------------------------------------------------------------------- #
# status
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_status_none_makes_no_request(
    store: dict[str, Any], ollama: Callable[..., list[str]]
) -> None:
    seen = ollama()
    resp = await _call("GET", "/api/local-models/status")
    assert resp.status_code == 200, resp.text
    assert resp.json() == {
        "mode": "none",
        "available": False,
        "base_url": None,
        "model": None,
        "reachable": None,
        "message": "AI features are off: choose a local model or add your own key.",
    }
    assert seen == []


@pytest.mark.asyncio
async def test_status_own_key_makes_no_request_and_hides_the_key(
    store: dict[str, Any], ollama: Callable[..., list[str]]
) -> None:
    store.update({"backend": "openrouter", "openrouter_api_key": OWN_KEY})
    seen = ollama()
    resp = await _call("GET", "/api/local-models/status")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["mode"] == "own_key"
    assert body["available"] is True
    assert body["reachable"] is None
    assert OWN_KEY not in resp.text
    assert seen == []


@pytest.mark.asyncio
async def test_status_local_reachable(
    store: dict[str, Any], ollama: Callable[..., list[str]]
) -> None:
    store.update(
        {"backend": "ollama", "llm_local_base_url": BASE, "llm_local_model": "llama3.2"}
    )
    seen = ollama()
    resp = await _call("GET", "/api/local-models/status")
    assert resp.status_code == 200, resp.text
    assert resp.json() == {
        "mode": "local",
        "available": True,
        "base_url": BASE,
        "model": "llama3.2",
        "reachable": True,
        "message": "llama3.2 is ready.",
    }
    assert seen == [f"GET {BASE}/v1/models"]


@pytest.mark.asyncio
async def test_status_local_model_missing_on_server(
    store: dict[str, Any], ollama: Callable[..., list[str]]
) -> None:
    store.update(
        {"backend": "ollama", "llm_local_base_url": BASE, "llm_local_model": "mistral"}
    )
    ollama()
    body = (await _call("GET", "/api/local-models/status")).json()
    assert body["reachable"] is True
    assert body["available"] is False
    assert "mistral is not on this Ollama server" in body["message"]


@pytest.mark.asyncio
async def test_status_local_unreachable(
    store: dict[str, Any], ollama: Callable[..., list[str]]
) -> None:
    store.update(
        {"backend": "ollama", "llm_local_base_url": BASE, "llm_local_model": "llama3.2"}
    )
    seen = ollama(reachable=False)
    resp = await _call("GET", "/api/local-models/status")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["mode"] == "local"
    assert body["available"] is False
    assert body["reachable"] is False
    assert body["base_url"] == BASE
    assert "Cannot reach" in body["message"]
    assert seen == [f"GET {BASE}/v1/models"]


# --------------------------------------------------------------------------- #
# test
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_test_ok_with_saved_values(
    store: dict[str, Any], ollama: Callable[..., list[str]]
) -> None:
    store.update(
        {"backend": "ollama", "llm_local_base_url": BASE, "llm_local_model": "llama3.2"}
    )
    seen = ollama()
    resp = await _call(
        "POST", "/api/local-models/test", json={"base_url": None, "model": None}
    )
    assert resp.status_code == 200, resp.text
    assert resp.json() == {
        "ok": True,
        "message": "llama3.2 answered.",
        "models": ["llama3.2:latest", "qwen2.5:7b"],
    }
    assert seen == [f"GET {BASE}/v1/models", f"POST {BASE}/api/chat"]


@pytest.mark.asyncio
async def test_test_fail_on_model_error(
    store: dict[str, Any], ollama: Callable[..., list[str]]
) -> None:
    ollama(chat_status=404)
    resp = await _call(
        "POST",
        "/api/local-models/test",
        json={"base_url": "http://localhost:11434/v1/", "model": "nope"},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json() == {
        "ok": False,
        "message": "nope failed: HTTP 404.",
        "models": ["llama3.2:latest", "qwen2.5:7b"],
    }


@pytest.mark.asyncio
async def test_test_fail_when_unreachable(
    store: dict[str, Any], ollama: Callable[..., list[str]]
) -> None:
    seen = ollama(reachable=False)
    resp = await _call(
        "POST", "/api/local-models/test", json={"base_url": BASE, "model": "llama3.2"}
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is False
    assert body["models"] == []
    assert "Cannot reach" in body["message"]
    # No prompt is sent to a server that did not answer the model list.
    assert seen == [f"GET {BASE}/v1/models"]


@pytest.mark.asyncio
async def test_test_without_model_does_not_prompt(
    store: dict[str, Any], ollama: Callable[..., list[str]]
) -> None:
    seen = ollama()
    resp = await _call("POST", "/api/local-models/test", json={})
    assert resp.status_code == 200, resp.text
    assert resp.json()["ok"] is False
    assert resp.json()["message"] == "Choose a model first."
    assert seen == [f"GET {BASE}/v1/models"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad",
    ["ftp://localhost:11434", "http://user:pw@localhost:11434", "http://h/?q=1"],
)
async def test_test_rejects_invalid_address_like_the_settings_routes(
    store: dict[str, Any], ollama: Callable[..., list[str]], bad: str
) -> None:
    seen = ollama()
    resp = await _call(
        "POST", "/api/local-models/test", json={"base_url": bad, "model": "m"}
    )
    assert resp.status_code == 422, resp.text
    assert resp.json()["detail"]["kind"] == "invalid_base_url"
    same = await _call("GET", "/settings/llm/local/models", params={"base_url": bad})
    assert same.status_code == 422
    assert seen == []


# --------------------------------------------------------------------------- #
# impersonation
# --------------------------------------------------------------------------- #


@pytest.fixture
def impersonating() -> Iterator[None]:
    def _user() -> User:
        admin = User(id=uuid4(), email="admin@example.com", is_admin=True, plan="pro")
        target = User(id=uuid4(), email="t@example.com", is_admin=False, plan="pro")
        target._real_user = admin  # type: ignore[attr-defined]
        return target

    async def _none() -> AsyncIterator[None]:
        yield None

    app.dependency_overrides[get_current_user] = _user
    app.dependency_overrides[get_db] = _none
    try:
        yield
    finally:
        app.dependency_overrides.pop(get_db, None)


@pytest.mark.asyncio
async def test_test_returns_403_while_impersonating(
    store: dict[str, Any],
    ollama: Callable[..., list[str]],
    impersonating: None,
) -> None:
    store.update(
        {"backend": "ollama", "llm_local_base_url": BASE, "llm_local_model": "llama3.2"}
    )
    seen = ollama()
    resp = await _call(
        "POST", "/api/local-models/test", json={"base_url": None, "model": None}
    )
    assert resp.status_code == 403, resp.text
    assert resp.json()["detail"]["kind"] == "llm_blocked_during_impersonation"
    assert seen == []


def test_contract_paths_are_mounted_with_the_settings_auth() -> None:
    """Both paths exist at their exact location and require the session user."""
    routes = {
        (route.path, method): route
        for route in app.routes
        for method in getattr(route, "methods", ()) or ()
    }
    for key in (
        ("/api/local-models/status", "GET"),
        ("/api/local-models/test", "POST"),
        ("/settings/llm", "GET"),
    ):
        assert key in routes, key
    status_deps = {
        dep.call
        for dep in routes[("/api/local-models/status", "GET")].dependant.dependencies
    }
    settings_deps = {
        dep.call for dep in routes[("/settings/llm", "GET")].dependant.dependencies
    }
    assert get_current_user in status_deps
    assert get_current_user in settings_deps
