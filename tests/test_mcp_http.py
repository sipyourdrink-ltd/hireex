"""Loopback MCP tools against the real app over ASGI transport.

TDD for the production MCP path: the app under test is a real
:func:`app.main.create_app` built with local single-user settings, the model
seams are fakes that never touch a network or a real CV, and the tools run
through the production ``mcp.__main__._context`` wiring with an ASGI
transport injected. A missing app server is an honest ``app_not_running``
error, never a faked "ready".
"""

from __future__ import annotations

import asyncio
import io
import json
import threading
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
import mcp.__main__ as mcp_main
import mcp.tools as tools
import pytest
from mcp.client import AppApiError, HireexApiClient, validate_api_url
from mcp.server import create_server, run_stdio
from mcp.tools import McpContext, ToolError

from app.config import Settings
from app.db import session_scope
from app.main import create_app
from app.settings_store import OnboardingPatch, SettingsPatch, SettingsStore, UserSettings
from app.tables.identity import get_or_create_owner
from domain.llm import LlmSettingsPatch, LlmSettingsStore
from domain.sources.registry import AdapterEntry, register_adapter, unregister_adapter
from test_identity_db import identity_database as identity_database
from test_identity_db import postgres_database as postgres_database

SAMPLE_TEXT = (
    "Synthetic Candidate\nSenior engineer, 42 Fake Street, Synthville.\nSkills: Python, Testing."
)
SAMPLE_PROFILE = {
    "full_name": "Synthetic Candidate",
    "headline": "Senior engineer",
    "skills": ["Python", "Testing"],
    "summary": "Synthetic CV fixture.",
}


class FakeCompleter:
    """Fake ``DocumentExtractor``: the onboarding route's model boundary."""

    def __init__(self) -> None:
        self.requests: list[Any] = []

    async def extract(self, request: Any) -> dict[str, Any]:
        self.requests.append(request)
        return dict(SAMPLE_PROFILE)


@pytest.fixture
async def http_app(identity_database: str, tmp_path: Path) -> AsyncIterator[Any]:
    """A real local single-user app; extraction/pull use fakes, no network."""

    data_dir = tmp_path / "users"
    app = create_app(
        Settings(database_url=identity_database, data_dir=data_dir),
        require_web=False,
    )

    def ollama(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": []})
        assert request.url.path == "/api/pull"
        return httpx.Response(200, json={"status": "success"})

    app.state.llm_transport = httpx.MockTransport(ollama)
    app.state.onboarding_extractor = FakeCompleter()
    async with session_scope() as session:
        owner_id = (await get_or_create_owner(session)).id
    LlmSettingsStore(data_dir).write(
        owner_id,
        LlmSettingsPatch(
            provider="local",
            model="qwen2.5:3b-instruct",
            local_base_url="http://127.0.0.1:11434",
        ),
    )
    await SettingsStore(data_dir).update(
        owner_id,
        SettingsPatch(
            onboarding=OnboardingPatch(
                llm_provider="ollama", llm_model="qwen2.5:3b-instruct"
            )
        ),
    )
    app.state.test_owner_id = owner_id
    # Lifespan boot would mark readiness after its DB verification; ASGI
    # transport does not run lifespan, so the fixture applies the same fact.
    readiness = app.state.readiness
    readiness.migrations = True
    readiness.database = True
    readiness.static_verified = True
    yield app


def _context_for(app: Any, cv_root: Path | None = None) -> McpContext:
    """Production context shape: validated loopback client over ASGI."""

    return McpContext(
        client=HireexApiClient(
            "http://127.0.0.1:8080/api",
            transport=httpx.ASGITransport(app=app),  # type: ignore[arg-type]
        ),
        cv_allowed_root=cv_root,
    )


@pytest.fixture
def main_context(http_app: Any) -> Any:
    def _build(transport: object | None = None) -> McpContext:
        if transport is None:
            transport = httpx.ASGITransport(app=http_app)  # type: ignore[arg-type]
        return mcp_main._context(transport=transport)

    return _build


# --------------------------------------------------------------------------- #
# client validation
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("http://127.0.0.1:8080/api", "http://127.0.0.1:8080/api"),
        ("http://127.0.0.1:8080/api/", "http://127.0.0.1:8080/api"),
        ("http://127.0.0.1:8080", "http://127.0.0.1:8080/api"),
        ("http://localhost:9090/api", "http://localhost:9090/api"),
        ("http://[::1]:8080/api", "http://[::1]:8080/api"),
    ],
)
def test_validate_api_url_accepts_loopback(raw: str, expected: str) -> None:
    assert validate_api_url(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "http://192.168.1.20:8080/api",
        "http://10.0.0.8/api",
        "https://127.0.0.1:8080/api",
        "http://u:p@127.0.0.1:8080/api",
        "http://127.0.0.1:8080/api?x=1",
        "ftp://127.0.0.1/api",
        "http://example.com:8080/api",
        "",
    ],
)
def test_validate_api_url_rejects_non_loopback(raw: str) -> None:
    with pytest.raises(ValueError, match="HIREEX_MCP_API_URL"):
        validate_api_url(raw)


def test_main_context_is_client_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HIREEX_MCP_API_URL", "http://127.0.0.1:8080/api")
    monkeypatch.delenv("HIREEX_MCP_CV_ROOT", raising=False)
    context = mcp_main._context()
    assert context.client is not None
    assert context.client.base_url == "http://127.0.0.1:8080/api"
    assert context.settings is None
    assert context.settings_store is None
    assert context.profile_store is None
    assert context.puller is None


# --------------------------------------------------------------------------- #
# tools through the production wiring
# --------------------------------------------------------------------------- #


async def test_dynamic_source_settings_and_selection_use_live_registry() -> None:
    name = "mcp_dynamic_fixture"
    register_adapter(AdapterEntry(name=name, label="Synthetic MCP source", factory=lambda _: None))
    sources = {name: False, "remoteok": False}
    changes: list[dict[str, Any]] = []

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/settings":
            if request.method == "PUT":
                patch = json.loads(request.content)
                changes.append(patch)
                sources.update(patch["sources"])
            return httpx.Response(200, json={"sources": sources})
        if request.url.path == "/api/setup/status":
            return httpx.Response(200, json={
                "ready": True, "llm": {},
                "sources": [{"id": key, "enabled": value} for key, value in sources.items()],
            })
        if request.url.path == "/api/healthz":
            return httpx.Response(200, json={"checks": {"database": True}})
        assert request.url.path == "/api/discovery/runs"
        return httpx.Response(200, json={"items": []})

    client = HireexApiClient("http://localhost:8080", transport=httpx.MockTransport(respond))
    context = McpContext(client=client)
    try:
        direct = UserSettings.model_validate({"sources": {name: True}})
        assert tools._settings_view(direct)["enabled_sources"] == [name]
        assert (await tools.call_tool(context, "read_settings", {}))["enabled_sources"] == []
        chosen = await tools.call_tool(context, "choose_sources", {"sources": {name: True}})
        assert chosen["enabled_sources"] == [name]
        assert (await tools.call_tool(context, "read_settings", {}))["enabled_sources"] == [name]
        assert (await tools.call_tool(context, "status", {}))["enabled_sources"] == [name]
        disabled = await tools.call_tool(context, "choose_sources", {"sources": {name: False}})
        assert disabled["enabled_sources"] == []
        assert changes == [{"sources": {name: True}}, {"sources": {name: False}}]
    finally:
        await client.close()
        unregister_adapter(name)


@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.parametrize("through_app", [False, True])
async def test_unknown_source_is_refused_before_any_store_or_app_call(
    enabled: bool, through_app: bool
) -> None:
    requests: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(500)

    client = HireexApiClient("http://localhost:8080", transport=httpx.MockTransport(respond))
    context = McpContext(client=client if through_app else None)
    try:
        with pytest.raises(ToolError) as caught:
            await tools.call_tool(
                context, "choose_sources", {"sources": {"not_registered": enabled}}
            )
        assert caught.value.code == "invalid_params"
        assert requests == []
    finally:
        await client.close()


async def test_status_read_and_choose_through_app(http_app: Any) -> None:
    context = _context_for(http_app)
    status = await tools.call_tool(context, "status", {})
    assert status["mode"] == "local"
    assert status["model_configured"] is True
    assert status["model_provider"] == "ollama"
    assert status["ready"] is True

    read = await tools.call_tool(context, "read_settings", {})
    assert read["sources"]["remoteok"] is False
    assert read["enabled_sources"] == []

    chosen = await tools.call_tool(context, "choose_sources", {"sources": {"remoteok": True}})
    assert chosen["sources"]["remoteok"] is True
    assert chosen["enabled_sources"] == ["remoteok"]

    status = await tools.call_tool(context, "status", {})
    assert status["enabled_sources"] == ["remoteok"]

    with pytest.raises(ToolError) as caught:
        await tools.call_tool(context, "choose_sources", {"sources": {"monster": True}})
    assert caught.value.code == "invalid_params"


async def test_queue_and_saved_scope(http_app: Any, tmp_path: Path) -> None:
    from test_mcp import _context

    await http_app.state.settings_store.update(
        http_app.state.test_owner_id, SettingsPatch(auto_pipeline=False)
    )
    http = _context_for(http_app)
    direct = _context(tmp_path / "users")
    try:
        first = await tools.call_tool(http, "start_discovery", {})
        again = await tools.call_tool(direct, "start_discovery", {})
        assert first == again == {
            "run_id": str(UUID(first["run_id"])),
            "status": "queued",
            "mode": "lite",
            "next_step": "check_auto_pipeline",
        }
        for context in (direct, http):
            page = await tools.call_tool(context, "read_shortlist", {})
            assert page["items"] == []
            assert (page["scope"], page["run_id"]) == ("all_saved", None)
    finally:
        await http.client.close()


async def test_existing_active_run_points_to_history() -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"id": "existing", "status": "active"})

    client = HireexApiClient("http://localhost:8080", transport=httpx.MockTransport(respond))
    try:
        run = await tools.call_tool(McpContext(client=client), "start_discovery", {})
        assert run["status"] == "active"
        assert run["next_step"] == "check_run_history"
    finally:
        await client.close()


async def test_queued_history_offers_same_run_after_one_minute(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from datetime import UTC, datetime, timedelta
    from unittest.mock import Mock

    updated = datetime(2026, 12, 8, 12, tzinfo=UTC)
    clock = Mock(wraps=datetime)
    monkeypatch.setattr(tools, "datetime", clock)
    queued = {"id": "same-run", "status": "queued", "updated_at": updated.isoformat()}
    completed = dict(queued, id="earlier", status="completed")

    def respond(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={
            "items": [queued, completed], "page": 1, "page_size": 2, "total": 2,
        })

    client = HireexApiClient("http://localhost:8080", transport=httpx.MockTransport(respond))
    context = McpContext(client=client)
    try:
        clock.now.return_value = updated + timedelta(seconds=59)
        before = await tools.call_tool(context, "read_history", {"page_size": 2})
        assert before["items"] == [queued, completed]
        clock.now.return_value = updated + timedelta(minutes=1)
        after = await tools.call_tool(context, "read_history", {"page_size": 2})
        assert after["items"] == [
            dict(queued, progress="uncertain", next_step="open_same_run_in_app"),
            completed,
        ]
    finally:
        await client.close()


async def test_start_discovery_through_app(http_app: Any) -> None:
    context = _context_for(http_app)
    run = await tools.call_tool(context, "start_discovery", {"mode": "lite"})
    assert run["mode"] == "lite"
    assert run["status"] in {"queued", "active"}
    UUID(run["run_id"])

    status = await tools.call_tool(context, "status", {})
    assert status["latest_run"] is not None
    assert status["latest_run"]["run_id"] == run["run_id"]


async def test_setup_cv_and_extract_cv_text_through_app(http_app: Any) -> None:
    context = _context_for(http_app)
    result = await tools.call_tool(context, "extract_cv", {"text": SAMPLE_TEXT})
    assert result["ok"] is True
    assert result["provider"] == "local"
    assert result["stored"] is False
    assert result["profile"]["full_name"] == "Synthetic Candidate"
    # Raw CV text never comes back; only the sanitized profile shape does.
    assert SAMPLE_TEXT not in json.dumps(result)
    assert "Fake Street" not in json.dumps(result)

    stored = await tools.call_tool(context, "setup_cv", {"profile": result["profile"]})
    assert stored == {"ok": True, "version": 1, "stored": True}

    with pytest.raises(ToolError) as caught:
        await tools.call_tool(
            context, "setup_cv", {"profile": result["profile"], "expected_version": 0}
        )
    assert caught.value.code == "version_conflict"


async def test_extract_cv_path_through_app(http_app: Any, tmp_path: Path) -> None:
    root = tmp_path / "cvs"
    root.mkdir()
    (root / "cv.txt").write_text(SAMPLE_TEXT, encoding="utf-8")
    context = _context_for(http_app, cv_root=root)
    result = await tools.call_tool(context, "extract_cv", {"path": "cv.txt"})
    assert result["ok"] is True
    assert result["files"] == [
        {"name": "cv.txt", "media_type": "text/plain", "size": len(SAMPLE_TEXT.encode())}
    ]
    assert SAMPLE_TEXT not in json.dumps(result)

    with pytest.raises(ToolError) as caught:
        await tools.call_tool(context, "extract_cv", {"path": "../cv.txt"})
    assert caught.value.code == "invalid_params"


async def test_hardware_recommend_pull_through_app(http_app: Any) -> None:
    context = _context_for(http_app)
    hardware = await tools.call_tool(context, "hardware_check", {})
    assert "cpu_count" in hardware

    recommended = await tools.call_tool(context, "recommend_model", {})
    assert recommended["model"] in {"qwen2.5:1.5b-instruct", "qwen3:4b-instruct"}

    needs_confirm = await tools.call_tool(context, "pull_model", {"model": "qwen2.5:3b-instruct"})
    assert needs_confirm["status"] == "confirmation_required"

    pulled = await tools.call_tool(
        context, "pull_model", {"model": "qwen2.5:3b-instruct", "confirm": True}
    )
    assert pulled["ok"] is True
    assert pulled["status"] == "pulled"


async def test_production_main_context_wiring(http_app: Any, main_context: Any) -> None:
    context = main_context()
    status = await tools.call_tool(context, "status", {})
    assert status["mode"] == "local"
    read = await tools.call_tool(context, "read_settings", {})
    assert "sources" in read


async def test_missing_app_is_honest_not_running() -> None:
    context = McpContext(client=HireexApiClient("http://127.0.0.1:9/api"))
    for name, args in (
        ("status", {}),
        ("read_settings", {}),
        ("setup_cv", {"profile": {"full_name": "Synthetic Candidate"}}),
    ):
        with pytest.raises(ToolError) as caught:
            await tools.call_tool(context, name, args)
        assert caught.value.code == "app_not_running"
    await context.client.close()


async def test_remote_provider_consent_gate(http_app: Any, tmp_path: Path) -> None:
    owner_id = http_app.state.test_owner_id
    LlmSettingsStore(tmp_path / "users").write(
        owner_id, LlmSettingsPatch(provider="own_key", model="m", api_key="synthetic-key")
    )
    context = _context_for(http_app)
    with pytest.raises(ToolError) as caught:
        await tools.call_tool(context, "extract_cv", {"text": SAMPLE_TEXT})
    assert caught.value.code == "remote_cv_consent_required"


def _extraction_outcome(profile: dict[str, Any]) -> dict[str, Any]:
    return {
        "initialized": False,
        "ready": False,
        "needs_onboarding": True,
        "sample_data": False,
        "sample_profile": None,
        "draft": {
            "extraction_status": "ok",
            "extracted": profile,
            "errors": [],
            "files": [],
        },
        "recovery": [],
        "profile": None,
        "profile_version": None,
        "settings": None,
    }


async def test_extract_forwards_confirm_remote_cv() -> None:
    """The client always forwards confirm_remote_cv with the onboarding call."""

    bodies: list[dict[str, Any]] = []

    class RecordingTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            bodies.append(json.loads((await request.aread()) or b"{}"))
            if request.url.path == "/api/llm/settings":
                return httpx.Response(
                    200,
                    json={
                        "provider": "own_key",
                        "model": "m",
                        "local_base_url": None,
                        "custom_base_url": None,
                        "num_ctx": 8192,
                        "reasoning": "off",
                        "api_key_configured": True,
                        "updated_at": None,
                    },
                    request=request,
                )
            if request.url.path == "/api/onboarding/extract":
                return httpx.Response(
                    200, json=_extraction_outcome(SAMPLE_PROFILE), request=request
                )
            return httpx.Response(404, json={}, request=request)

    context = McpContext(
        client=HireexApiClient(
            "http://127.0.0.1:8080/api", transport=RecordingTransport()
        )
    )
    result = await tools.call_tool(
        context, "extract_cv", {"text": SAMPLE_TEXT, "confirm_remote_cv": True}
    )
    assert result["ok"] is True
    assert result["profile"]["full_name"] == "Synthetic Candidate"
    extract_body = next(
        body for body in bodies if "text" in body or "files" in body
    )
    assert extract_body["confirm_remote_cv"] is True
    await context.client.close()


async def test_extract_sends_confirm_remote_cv_false_by_default() -> None:
    bodies: list[dict[str, Any]] = []

    class RecordingTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            bodies.append(json.loads((await request.aread()) or b"{}"))
            if request.url.path == "/api/llm/settings":
                return httpx.Response(
                    200,
                    json={
                        "provider": "local",
                        "model": "m",
                        "local_base_url": "http://127.0.0.1:11434",
                        "custom_base_url": None,
                        "num_ctx": 8192,
                        "reasoning": "off",
                        "api_key_configured": False,
                        "updated_at": None,
                    },
                    request=request,
                )
            return httpx.Response(
                200, json=_extraction_outcome(SAMPLE_PROFILE), request=request
            )

    context = McpContext(
        client=HireexApiClient("http://127.0.0.1:8080/api", transport=RecordingTransport())
    )
    await tools.call_tool(context, "extract_cv", {"text": SAMPLE_TEXT})
    extract_body = next(body for body in bodies if "text" in body or "files" in body)
    assert extract_body["confirm_remote_cv"] is False
    await context.client.close()


async def test_health_uses_the_real_readiness_route(http_app: Any) -> None:
    client = HireexApiClient(
        "http://127.0.0.1:8080/api",
        transport=httpx.ASGITransport(app=http_app),  # type: ignore[arg-type]
    )
    result = await client.health()
    assert result["ready"] is True
    assert result["checks"]["database"] is True
    await client.close()


async def test_missing_health_checks_are_not_reported_as_database_ok() -> None:
    async def responder(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/setup/status":
            return httpx.Response(
                200,
                json={"ready": False, "llm": {}, "sources": []},
                request=request,
            )
        return httpx.Response(200, json={"status": "not_ready"}, request=request)

    context = McpContext(
        client=HireexApiClient(
            "http://127.0.0.1:8080/api",
            transport=httpx.MockTransport(responder),
        )
    )
    result = await tools.call_tool(context, "status", {})
    assert result["database"] == "unavailable"
    assert result["ready"] is False
    await context.client.close()


async def test_client_retains_bounded_timeouts_and_pull_connect_limit() -> None:
    seen: list[dict[str, float]] = []

    def responder(request: httpx.Request) -> httpx.Response:
        seen.append(request.extensions["timeout"])
        return httpx.Response(200, json={})

    client = HireexApiClient("http://localhost:8080", transport=httpx.MockTransport(responder))
    try:
        await client.request("GET", "/healthz")
        await client.request("GET", "/healthz", timeout=None)
        await client.request("POST", "/llm/local/pull", timeout=310.0)
        for timeout in (0.0, -1.0, float("inf"), float("nan"), 311.0):
            with pytest.raises(ValueError, match="timeout"):
                await client.request("GET", "/healthz", timeout=timeout)
    finally:
        await client.close()
    assert seen[:2] == [{"connect": 3.0, "read": 10.0, "write": 10.0, "pool": 10.0}] * 2
    assert seen[2] == {"connect": 3.0, "read": 310.0, "write": 310.0, "pool": 310.0}


async def test_pull_and_recommend_use_saved_endpoint_without_saving_settings() -> None:
    calls: list[tuple[str, str, dict[str, Any]]] = []
    endpoint = "http://127.0.0.1:12345"
    model = "custom/model:synthetic"

    def responder(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content or b"{}")
        calls.append((request.method, request.url.path, body))
        if request.url.path == "/api/llm/settings":
            return httpx.Response(200, json={"provider": "local", "local_base_url": endpoint})
        if request.url.path == "/api/llm/local/options":
            assert dict(request.url.params) == {"base_url": endpoint}
            return httpx.Response(200, json={
                "recommended_model": model,
                "models": [{"id": model, "installed": True}],
                "server_memory_gb": 7.7, "reachable": True,
            })
        assert request.url.path == "/api/llm/local/pull"
        assert body == {"base_url": endpoint, "model": model, "consent": True}
        return httpx.Response(200, json={"ok": True, "model": model})

    client = HireexApiClient("http://localhost:8080", transport=httpx.MockTransport(responder))
    context = McpContext(client=client)
    try:
        refused = await tools.call_tool(context, "pull_model", {"model": model})
        assert refused["status"] == "confirmation_required"
        assert calls == []
        with pytest.raises(ValueError, match="confirmation"):
            await client.pull_model(model, False)
        assert calls == []
        recommendation = await tools.call_tool(context, "recommend_model", {})
        assert recommendation["model"] == model
        assert recommendation["requires_pull"] is False
        assert recommendation["requires_confirmation"] is False
        pulled = await tools.call_tool(context, "pull_model", {"model": model, "confirm": True})
        assert pulled["status"] == "pulled"
        assert pulled["ok"] is True
    finally:
        await client.close()
    assert [method for method, _, _ in calls] == ["GET", "GET", "GET", "POST"]
    assert sum(path == "/api/llm/local/pull" for _, path, _ in calls) == 1


@pytest.mark.parametrize("provider", [
    "own_key", "openai_compatible", "anthropic_compatible", "huggingface", "cloudflare_workers_ai",
])
async def test_every_remote_provider_requires_explicit_cv_consent(provider: str) -> None:
    sent: list[dict[str, Any]] = []

    def responder(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/llm/settings":
            return httpx.Response(200, json={"provider": provider, "model": "synthetic"})
        assert request.url.path == "/api/onboarding/extract"
        sent.append(json.loads(request.content))
        return httpx.Response(200, json=_extraction_outcome(SAMPLE_PROFILE))

    client = HireexApiClient("http://localhost:8080", transport=httpx.MockTransport(responder))
    context = McpContext(client=client)
    try:
        with pytest.raises(ToolError) as caught:
            await tools.call_tool(context, "extract_cv", {"text": SAMPLE_TEXT})
        assert caught.value.code == "remote_cv_consent_required"
        assert sent == []
        result = await tools.call_tool(context, "extract_cv", {
            "text": SAMPLE_TEXT, "confirm_remote_cv": True,
        })
        assert result["provider"] == provider
        assert sent == [{"text": SAMPLE_TEXT, "confirm_remote_cv": True}]
    finally:
        await client.close()


async def test_apple_profile_commit_uses_local_processing_contract() -> None:
    sent: list[dict[str, Any]] = []

    def responder(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/llm/settings":
            return httpx.Response(200, json={"provider": "apple_local"})
        assert request.url.path == "/api/profile/import/commit"
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"version": 1})

    client = HireexApiClient("http://localhost:8080", transport=httpx.MockTransport(responder))
    try:
        result = await tools.call_tool(McpContext(client=client), "setup_cv", {
            "profile": SAMPLE_PROFILE, "expected_version": 0,
        })
        assert result == {"ok": True, "version": 1, "stored": True}
        assert sent == [{"profile": SAMPLE_PROFILE, "expected_version": 0}]
    finally:
        await client.close()


async def test_http_saved_results_use_owner_routes_and_bounded_projection() -> None:
    seen: list[httpx.Request] = []

    def responder(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        assert request.method == "GET"
        assert "user_id" not in request.url.params
        assert request.url.params["page"] == "2"
        assert request.url.params["page_size"] == "1"
        if request.url.path == "/api/jobs":
            assert request.url.params["q"] == "python & user_id=foreign"
            assert request.url.params["action"] == "open"
            assert request.url.params["archived"] == "false"
            assert request.url.params["sort"] == "adjusted"
            item = {"id": "job-2", "title": "Synthetic job", "score": None}
        else:
            assert request.url.path == "/api/discovery/runs"
            item = {"id": "run-2", "status": "queued"}
        return httpx.Response(200, json={
            "items": [dict(item, description="private", user_id="foreign", profile="secret")],
            "page": 2, "page_size": 1, "total": 3,
        })

    client = HireexApiClient("http://localhost:8080", transport=httpx.MockTransport(responder))
    context = McpContext(client=client)
    try:
        jobs = await tools.call_tool(context, "read_shortlist", {
            "page": 2, "page_size": 1, "q": "python & user_id=foreign",
        })
        assert jobs["items"] == [{"id": "job-2", "title": "Synthetic job", "score": None}]
        history = await tools.call_tool(context, "read_history", {"page": 2, "page_size": 1})
        assert history["items"] == [{"id": "run-2", "status": "queued"}]
        for result in (jobs, history):
            assert result["schema_version"] == 1
            assert result["next_page"] == 3
            assert result["total"] == 3
    finally:
        await client.close()
    assert len(seen) == 2


@pytest.mark.parametrize("payload", [
    {"items": [{}, {}], "total": 2, "page": 1, "page_size": 1},
    {"items": [], "total": True, "page": 1, "page_size": 1},
    {"items": [], "total": 0, "page": 2, "page_size": 1},
])
async def test_http_results_refuse_invalid_or_oversized_pages(payload: dict[str, Any]) -> None:
    client = HireexApiClient("http://localhost:8080", transport=httpx.MockTransport(
        lambda request: httpx.Response(200, json=payload)
    ))
    try:
        with pytest.raises(ToolError) as caught:
            await tools.call_tool(McpContext(client=client), "read_history", {"page_size": 1})
        assert caught.value.code == "results_unavailable"
    finally:
        await client.close()


class LoopRecordingTransport(httpx.AsyncBaseTransport):
    def __init__(self) -> None:
        self.request_loops: list[asyncio.AbstractEventLoop] = []
        self.close_loops: list[asyncio.AbstractEventLoop] = []

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.request_loops.append(asyncio.get_running_loop())
        return httpx.Response(200, json={"sources": {}}, request=request)

    async def aclose(self) -> None:
        self.close_loops.append(asyncio.get_running_loop())


def _read_settings_message(identifier: int) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": identifier, "method": "tools/call",
            "params": {"name": "read_settings", "arguments": {}}}


@pytest.mark.parametrize("interrupted", [False, True])
def test_stdio_reuses_and_closes_the_clients_owning_loop(
    monkeypatch: pytest.MonkeyPatch, interrupted: bool
) -> None:
    transport = LoopRecordingTransport()
    context = McpContext(client=HireexApiClient("http://localhost:8080", transport=transport))

    class Input:
        @property
        def buffer(self) -> Any:
            for identifier in (1, 2):
                yield (json.dumps(_read_settings_message(identifier)) + "\n").encode()
            if interrupted:
                raise KeyboardInterrupt

    output = io.StringIO()
    monkeypatch.setattr("sys.stdin", Input())
    monkeypatch.setattr("sys.stdout", output)
    if interrupted:
        with pytest.raises(KeyboardInterrupt):
            run_stdio(context)
    else:
        run_stdio(context)
    responses = [json.loads(line) for line in output.getvalue().splitlines()]
    assert [response["id"] for response in responses] == [1, 2]
    assert all(response["result"]["isError"] is False for response in responses)
    assert len(transport.request_loops) == 2
    assert transport.request_loops[0] is transport.request_loops[1]
    assert transport.close_loops == transport.request_loops[:1]
    assert transport.close_loops[0].is_closed()


def test_http_reuses_and_closes_the_clients_owning_loop() -> None:
    transport = LoopRecordingTransport()
    context = McpContext(client=HireexApiClient("http://localhost:8080", transport=transport))
    server = create_server(context)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        with httpx.Client(trust_env=False, timeout=5) as caller:
            for identifier in (1, 2, 3):
                response = caller.post(
                    f"http://127.0.0.1:{server.server_port}/mcp",
                    json=_read_settings_message(identifier),
                )
                assert response.status_code == 200
                assert response.json()["result"]["isError"] is False
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
    assert not thread.is_alive()
    assert len(transport.request_loops) == 3
    assert all(loop is transport.request_loops[0] for loop in transport.request_loops)
    assert transport.close_loops == transport.request_loops[:1]
    assert transport.close_loops[0].is_closed()


async def test_app_errors_never_echo_response_secrets() -> None:
    client = HireexApiClient("http://localhost:8080", transport=httpx.MockTransport(
        lambda request: httpx.Response(500, json={"detail": "synthetic-secret-value"})
    ))
    try:
        with pytest.raises(AppApiError) as caught:
            await client.read_settings()
        assert caught.value.code == "app_error"
        assert "synthetic-secret-value" not in str(caught.value)
    finally:
        await client.close()


async def test_saved_claim_reopened_role_preserves_owner_history_in_both_transports(
    http_app: Any, tmp_path: Path
) -> None:
    from dataclasses import replace
    from datetime import UTC, datetime, timedelta

    from app.services.ingest import IngestRun, IngestService
    from test_discovery import _new_user
    from test_ingest import _raw
    from test_mcp import _context

    owner = http_app.state.test_owner_id
    other = await _new_user()
    service = IngestService(http_app.state.settings_store)
    start = datetime.now(UTC) - timedelta(hours=4)
    closed = _raw(
        source="lever", url="https://jobs.lever.co/test/history",
        description="Status: closed", collected_at=start,
    )
    posting = (await service.ingest(owner, [closed], IngestRun(start))).postings[0].posting_id
    http = _context_for(http_app)
    direct = _context(tmp_path / "users")
    target = {"posting_id": str(posting)}
    try:
        original = await tools.call_tool(http, "check_job", target)
        key = next(
            row["claim_fingerprint"] for row in original["sources"] if row["field"] == "status"
        )
        updates = [(1, other, "Status: closed"), (2, owner, "Status: closed"),
                   (3, owner, "Status: open")]
        for hours, user, description in updates:
            observed = start + timedelta(hours=hours)
            snapshot = replace(closed, description=description, collected_at=observed)
            await service.ingest(user, [snapshot], IngestRun(observed))
        for context in (direct, http):
            current = await tools.call_tool(context, "check_job", target)
            assert current["status"] == "open"
            assert [r["value"] for r in current["sources"] if r["field"] == "status"] == ["open"]
            historic = await tools.call_tool(
                context, "check_job", {**target, "claim_fingerprint": key}
            )
            assert historic["recognized"] and historic["resolved_value"] == "open"
            assert historic["last_checked"] == (start + timedelta(hours=2)).isoformat()
            assert [r["freshness"] for r in historic["sources"]] == ["superseded", "superseded"]
            assert {r["claim_fingerprint"] for r in historic["sources"]} == {key}
            missing = await tools.call_tool(context, "check_job", {
                **target, "claim_fingerprint": "claim_" + "f" * 64,
            })
            assert not missing["recognized"] and missing["sources"] == []
    finally:
        await http.client.close()


async def test_review_exact_employer_precedes_paging_and_respects_blocks(
    http_app: Any, tmp_path: Path
) -> None:
    """A named employer can be hidden by title hits and longer company names."""
    from datetime import UTC, datetime

    from plugins.hireex.tests.support import score

    from app.tables.jobs import upsert_posting
    from domain.jobs import normalize_posting
    from test_job_query import _posting
    from test_mcp import _context

    owner = http_app.state.test_owner_id
    distractors = [
        ("Atlas Labs", f"Analyst {i}") if i % 2 == 0 else ("Other", f"Atlas Analyst {i}")
        for i in range(51)
    ]
    ids = []
    async with session_scope() as session:
        for i, (company, title) in enumerate([*distractors, ("Atlas", "Platform Engineer")]):
            payload = _posting(
                source="greenhouse", source_job_id=f"review-employer-{i}",
                title=title, company=company, location="Remote", work_type="remote",
                posted_at=None, collected_at=datetime(2026, 12, 10, tzinfo=UTC),
            )
            ids.append((await upsert_posting(session, normalize_posting(payload))).id)
    # Leave the exact match unscored so every distractor outranks it.
    for posting_id in ids[:-1]:
        await score(owner, posting_id, 91)

    http = _context_for(http_app)

    async def review(**params: str) -> dict[str, Any]:
        via_http = await tools.call_tool(http, "find_jobs_to_review", params)
        direct = await tools.call_tool(
            _context(tmp_path / "users"), "find_jobs_to_review", params
        )
        assert direct == via_http
        return via_http

    try:
        broad = await review(q="Atlas")
        assert (broad["total"], broad["examined"], broad["remaining"]) == (52, 50, 2)
        assert len(broad["items"]) == 3
        assert all(row["company"] != "Atlas" for row in broad["items"])

        exact = await review(company="  aTLaS  ")
        assert (exact["total"], exact["examined"], exact["remaining"]) == (1, 1, 0)
        assert [row["id"] for row in exact["items"]] == [str(ids[-1])]
        assert exact["next_action"]["job_id"] == str(ids[-1])
        assert (await review(company="Atlas", q="Platform")) == exact
        assert (await review(company="Atlas", q="Analyst"))["total"] == 0

        labs = await review(company="atlas   LABS")
        assert labs["total"] == 26
        assert all(row["company"] == "Atlas Labs" for row in labs["items"])

        await http_app.state.settings_store.update(
            owner, SettingsPatch(blocked_companies=["Atlas"])
        )
        blocked = await review(company="Atlas")
        assert blocked["total"] == 0 and blocked["items"] == []
        assert (await review(company="Atlas Labs"))["total"] == 26
    finally:
        await http.client.close()


async def test_run_shortlist_parity_retries_and_owner_isolation(
    http_app: Any, identity_database: str, tmp_path: Path
) -> None:
    from datetime import UTC, datetime, timedelta

    from plugins.hireex.tests.support import score
    from sqlalchemy import select
    from sqlalchemy.exc import IntegrityError

    from app.db import close_database, configure_database
    from app.services.discovery import DiscoveryService
    from app.services.ingest import IngestRun, IngestService
    from app.tables.discovery import RunPostingRow, activate_run, fail_run
    from app.tables.jobs import JobPostingRow
    from domain.sources import SourceFailure
    from test_discovery import FakeClock, FakeRegistry, _new_user, _raw
    from test_mcp import _context

    owner = http_app.state.test_owner_id
    other = await _new_user()
    await close_database()
    configure_database(identity_database, runtime_role="hireex_app")
    store = http_app.state.settings_store
    await store.update(owner, SettingsPatch(sources={"remoteok": True}))
    registry = FakeRegistry(FakeClock())
    discovery = DiscoveryService(store, registry_factory=lambda _: registry, ingest_batch=1)
    http = _context_for(http_app)

    async def read(run_id: UUID | None = None, **params: Any) -> dict[str, Any]:
        if run_id:
            params["run_id"] = str(run_id)
        # A fresh MCP context has no memory of the discovery execution.
        direct = await tools.call_tool(_context(tmp_path / "users"), "read_shortlist", params)
        via_http = await tools.call_tool(http, "read_shortlist", params)
        assert direct == via_http
        return direct

    try:
        old = _raw("older-97", "remoteok")
        recurring = _raw("seen-again", "remoteok")
        registry.plan[("remoteok", None)] = [old, recurring]
        earlier = await discovery.start(owner, mode="lite")
        outcome = await discovery.execute(owner, earlier.id)
        role_args = {"posting_id": str(outcome.posting_ids[0])}
        direct_card = await tools.call_tool(_context(tmp_path / "users"), "check_job", role_args)
        api_card = await tools.call_tool(http, "check_job", role_args)
        assert direct_card["sources"] == api_card["sources"]
        assert direct_card["fingerprint"] == api_card["fingerprint"]
        assert api_card["status"] == "unknown" and "user_id" not in json.dumps(api_card)
        await score(owner, outcome.posting_ids[0], 97)
        await score(owner, outcome.posting_ids[1], 61)
        saved = await read()
        assert saved["items"]
        assert (saved["scope"], saved["run_id"]) == ("all_saved", None)

        current = await discovery.start(owner, mode="lite")
        disabled = await read(current.id)
        assert disabled["state"] == "automation_disabled" and disabled["items"] == []
        await store.update(owner, SettingsPatch(auto_pipeline=True))
        queued = await read(current.id)
        assert (queued["state"], queued["total"], queued["items"]) == ("queued", 0, [])
        registry.plan[("remoteok", None)] = []
        await discovery.execute(owner, current.id)
        empty = await read(current.id)
        assert empty["state"] == "empty" and empty["run"]["observed_count"] == 0
        assert (await read())["items"][0]["score"] == 97

        partial = await discovery.start(owner, mode="lite")
        fresh = _raw("new", "remoteok")
        registry.plan[("remoteok", None)] = [
            recurring,
            fresh,
            recurring,
            SourceFailure("remoteok", "temporary failure"),
        ]
        await discovery.execute(owner, partial.id)
        # Replaying an ingestion batch after commit converges on the same membership.
        await IngestService(store).ingest(
            owner, [recurring, fresh], IngestRun(datetime.now(UTC), discovery_run_id=partial.id)
        )
        first = await read(partial.id, page_size=1)
        assert (first["state"], first["total"], first["run"]["observed_count"]) == ("partial", 2, 2)
        assert first["has_next"] and first["run"]["has_failures"]
        assert (first["items"][0]["score"], first["items"][0]["score_origin"]) == (61, "reused")
        assert first["items"][0]["score_updated_at"]
        second = await read(partial.id, page_size=1, page=2)
        assert second["items"][0]["score_origin"] == "unscored" and not second["has_next"]
        filtered = await read(partial.id, q="older-97")
        assert filtered["total"] == 0 and filtered["state"] == "partial"

        foreign = await discovery.start(other, mode="lite")
        for context in (http, _context(tmp_path / "users")):
            with pytest.raises(ToolError) as caught:
                await tools.call_tool(context, "read_shortlist", {"run_id": str(foreign.id)})
            assert caught.value.code == "run_not_found"
        # A mismatched run is rejected by the composite FK, rolling back the canonical upsert.
        with pytest.raises(IntegrityError):
            await IngestService(store).ingest(
                owner,
                [_raw("foreign-write", "remoteok")],
                IngestRun(datetime.now(UTC), discovery_run_id=foreign.id),
            )
        async with session_scope(user_id=owner) as session:
            assert not await session.scalar(
                select(JobPostingRow.id).where(
                    JobPostingRow.source_job_id == "discovery-foreign-write"
                )
            )
        async with session_scope(user_id=other) as session:
            assert not await session.scalar(select(RunPostingRow.posting_id))

        stalled = await discovery.start(owner, mode="lite")
        past = datetime.now(UTC) - timedelta(minutes=10)
        async with session_scope(user_id=owner) as session:
            await activate_run(session, owner, stalled.id, now=past, lease_seconds=5)
        stale = await read(stalled.id)
        assert stale["state"] == "stalled" and stale["run"]["heartbeat_at"]
        async with session_scope(user_id=owner) as session:
            await fail_run(session, owner, stalled.id, reason="worker failed")
        assert (await read(stalled.id))["state"] == "failed"
        assert (await read(earlier.id))["items"][0]["score"] == 97
        api = await http.client.request("GET", f"/jobs?run_id={current.id}")
        assert (api["state"], api["scope"], api["run"]) == ("empty", "run", empty["run"])
    finally:
        await http.client.close()


@pytest.mark.parametrize("wrong_scope", [True, False])
async def test_selected_run_rejects_unscoped_or_mislabeled_server_pages(wrong_scope: bool) -> None:
    requested = "11111111-1111-1111-1111-111111111111"
    other = "22222222-2222-2222-2222-222222222222"
    response = {
        "items": [{"id": "prior", "score": 97}],
        "total": 1,
        "page": 1,
        "page_size": 10,
        "scope": "saved" if wrong_scope else "run",
        "run": {
            "id": requested if wrong_scope else other,
            "status": "queued",
            "state": "queued",
            "observed_count": 0,
            "has_failures": False,
            "automation_enabled": True,
            "membership_tracked": True,
            "heartbeat_at": None,
            "lease_expires_at": None,
        },
    }
    client = HireexApiClient(
        "http://localhost",
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=response)),
    )
    try:
        with pytest.raises(ToolError) as caught:
            await tools.call_tool(
                McpContext(client=client), "read_shortlist", {"run_id": requested}
            )
        assert caught.value.code == "results_unavailable"
    finally:
        await client.close()
