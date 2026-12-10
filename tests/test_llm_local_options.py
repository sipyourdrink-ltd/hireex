"""Local model selection uses the draft endpoint without changing saved settings."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI

from app.auth import identity
from app.routes.llm import router
from app.tables.identity import User
from domain.llm import (
    DEFAULT_APPLE_LOCAL_MODEL,
    DEFAULT_OWN_KEY_MODEL,
    LlmSettingsPatch,
    LlmSettingsStore,
    LocalModelClient,
    ModelConfigurationError,
    ModelMessage,
    ModelRequest,
)

PRESETS = {
    "qwen2.5:1.5b-instruct",
    "qwen3:4b-instruct",
    "qwen2.5:7b-instruct",
    "qwen2.5:14b-instruct",
}


def application(tmp_path: Path, transport: httpx.AsyncBaseTransport, *, local: bool = True):
    app = FastAPI()
    app.include_router(router)
    user = User(id=uuid4(), email="local-model-fixture@example.test")
    app.dependency_overrides[identity] = lambda: user
    app.state.settings = SimpleNamespace(local_single_user=local, demo_mode=False)
    app.state.settings_store = SimpleNamespace(data_dir=tmp_path)
    app.state.llm_transport = transport
    app.state.llm_resolver = lambda _host, _port: ["127.0.0.1"]
    return app, user


async def test_options_combine_presets_and_installed_models_from_draft_endpoint(tmp_path):
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(
            200,
            json={
                "models": [
                    {"name": "my-cv-model:latest", "size": 123},
                    {"name": "qwen3:4b-instruct", "size": 2_500_000_000},
                ]
            },
        )

    app, user = application(tmp_path, httpx.MockTransport(respond))
    store = LlmSettingsStore(tmp_path)
    saved = store.write(
        user.id,
        LlmSettingsPatch(
            provider="own_key",
            model=DEFAULT_OWN_KEY_MODEL,
            api_key="fixture-private-key",
        ),
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app), base_url="http://test"
    ) as client:
        result = await client.get(
            "/api/llm/local/options",
            params={
                "base_url": "http://draft-ollama.internal:11435",
            },
        )
    assert result.status_code == 200, result.text
    data = result.json()
    by_id = {item["id"]: item for item in data["models"]}
    assert by_id.keys() >= PRESETS
    assert DEFAULT_OWN_KEY_MODEL not in by_id
    assert by_id["my-cv-model:latest"]["installed"] is True
    assert by_id["qwen3:4b-instruct"]["installed"] is True
    assert len(by_id) == len(data["models"])
    assert data["reachable"] is True
    assert data["recommended_model"] in PRESETS
    assert data["server_memory_gb"] is None or data["server_memory_gb"] > 0
    assert requests[0].url == "http://127.0.0.1:11435/api/tags"
    assert requests[0].headers["host"] == "draft-ollama.internal:11435"
    assert "authorization" not in requests[0].headers
    assert store.read(user.id) == saved
    assert result.headers["cache-control"] == "no-store"


async def test_options_keep_presets_for_default_dualstack_localhost(tmp_path):
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(
            200, json={"models": [{"name": "qwen3:4b-instruct", "size": 2_500_000_000}]}
        )

    app, _ = application(tmp_path, httpx.MockTransport(respond))
    app.state.llm_resolver = lambda _host, _port: ["127.0.0.1", "::1"]
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app), base_url="http://test"
    ) as client:
        result = await client.get("/api/llm/local/options")

    assert result.status_code == 200, result.text
    data = result.json()
    by_id = {item["id"]: item for item in data["models"]}
    assert by_id.keys() >= PRESETS
    assert by_id["qwen3:4b-instruct"]["installed"] is True
    assert data["reachable"] is True
    assert len(requests) == 1
    assert requests[0].url == "http://127.0.0.1:11434/api/tags"
    assert requests[0].headers["host"] == "localhost:11434"


async def test_unreachable_ollama_keeps_choices_and_saved_custom_model(tmp_path):
    def respond(request):
        raise httpx.ConnectError("offline", request=request)

    app, user = application(tmp_path, httpx.MockTransport(respond))
    LlmSettingsStore(tmp_path).write(
        user.id,
        LlmSettingsPatch(
            provider="local",
            model="custom:cv",
            local_base_url="http://127.0.0.1:11434",
        ),
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app), base_url="http://test"
    ) as client:
        result = await client.get("/api/llm/local/options")
    assert result.status_code == 200
    data = result.json()
    assert PRESETS | {"custom:cv"} <= {item["id"] for item in data["models"]}
    assert data["reachable"] is False
    assert data["error"]


async def test_pull_uses_selected_model_and_draft_endpoint_without_persisting(tmp_path):
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(200, json={"status": "success"})

    app, user = application(tmp_path, httpx.MockTransport(respond))
    store = LlmSettingsStore(tmp_path)
    before = store.read(user.id)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app), base_url="http://test"
    ) as client:
        result = await client.post(
            "/api/llm/local/pull",
            json={
                "base_url": "http://draft-ollama.internal:11435",
                "model": "qwen2.5:14b-instruct",
                "consent": True,
            },
        )
    assert result.status_code == 200, result.text
    assert result.json() == {"ok": True, "model": "qwen2.5:14b-instruct"}
    assert requests[0].url == "http://127.0.0.1:11435/api/pull"
    assert json.loads(requests[0].content) == {"model": "qwen2.5:14b-instruct", "stream": False}
    assert store.read(user.id) == before


@pytest.mark.parametrize("consent", [False, None])
async def test_pull_requires_explicit_download_consent(tmp_path, consent):
    requests = []
    app, _ = application(tmp_path, httpx.MockTransport(lambda request: requests.append(request)))
    body = {"base_url": "http://127.0.0.1:11434", "model": "qwen3:4b-instruct"}
    if consent is not None:
        body["consent"] = consent
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app), base_url="http://test"
    ) as client:
        result = await client.post("/api/llm/local/pull", json=body)
    assert result.status_code == 422
    assert not requests


async def test_remote_deployment_does_not_contact_local_model_server(tmp_path):
    requests = []
    app, _ = application(
        tmp_path, httpx.MockTransport(lambda request: requests.append(request)), local=False
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app), base_url="http://test"
    ) as client:
        listed = await client.get("/api/llm/local/options")
        pulled = await client.post(
            "/api/llm/local/pull",
            json={
                "base_url": "http://127.0.0.1:11434",
                "model": "qwen3:4b-instruct",
                "consent": True,
            },
        )
    assert listed.status_code == pulled.status_code == 422
    assert not requests


async def test_pull_failure_is_not_reported_as_success(tmp_path):
    app, _ = application(
        tmp_path,
        httpx.MockTransport(
            lambda request: httpx.Response(200, json={"error": "model not found"}),
        ),
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app), base_url="http://test"
    ) as client:
        result = await client.post(
            "/api/llm/local/pull",
            json={
                "base_url": "http://127.0.0.1:11434",
                "model": "custom:missing",
                "consent": True,
            },
        )
    assert result.status_code == 502


def test_provider_switch_cannot_inherit_another_providers_model(tmp_path):
    store = LlmSettingsStore(tmp_path)
    user = uuid4()
    store.write(user, LlmSettingsPatch(provider="own_key", api_key="fixture-key"))
    with pytest.raises(ModelConfigurationError, match="local model name"):
        store.write(
            user, LlmSettingsPatch(provider="local", local_base_url="http://localhost:11434")
        )
    apple = store.write(user, LlmSettingsPatch(provider="apple_local", model=DEFAULT_OWN_KEY_MODEL))
    assert apple.model == DEFAULT_APPLE_LOCAL_MODEL
    restored = store.write(user, LlmSettingsPatch(provider="own_key"))
    assert restored.model == DEFAULT_OWN_KEY_MODEL
    assert restored.api_key == "fixture-key"


async def test_ollama_json_mode_and_output_budget_reach_the_provider():
    bodies = []

    def respond(request):
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json={"done": True, "message": {"content": '{"fit":1}'}})

    model = LocalModelClient("http://127.0.0.1:11434", transport=httpx.MockTransport(respond))
    await model.complete(
        ModelRequest(
            messages=[ModelMessage(role="user", content="Return JSON")],
            model="qwen3:4b-instruct",
            json_object_mode=True,
            max_output_tokens=128,
        )
    )
    assert bodies[0]["format"] == "json"
    assert bodies[0]["options"]["num_predict"] == 128
