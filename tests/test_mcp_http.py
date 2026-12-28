"""Loopback MCP tools against the real app, plus an isolated ASGI review fixture.

TDD for the production MCP path: the app under test is a real
:func:`app.main.create_app` built with local single-user settings, the model
seams are fakes that never touch a network or a real CV, and the tools run
through the production ``mcp.__main__._context`` wiring with an ASGI
transport injected. A missing app server is an honest ``app_not_running``
error, never a faked "ready".
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import threading
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, Mock
from uuid import UUID, uuid4

import httpx
import mcp.__main__ as mcp_main
import mcp.tools as tools
import pytest
from fastapi import Depends, FastAPI
from fastapi.routing import iter_route_contexts
from mcp.client import AppApiError, HireexApiClient, validate_api_url
from mcp.fixture_review import fixture_run_reader
from mcp.remote_review import (
    MAX_BODY_BYTES,
    METADATA_PATH,
    REVIEW_PATH,
    REVIEW_SCOPE,
    ReviewPage,
    VerifiedGrant,
    create_review_app,
)
from mcp.review_protocol import handle_review_stdio
from mcp.server import create_server, run_stdio
from mcp.tools import McpContext, ToolError

from app.config import Settings
from app.db import Database, session_scope
from app.main import create_app
from app.profile_store import ProfileStore
from app.routes.jobs import job_filter
from app.settings_store import OnboardingPatch, SettingsPatch, SettingsStore, UserSettings
from app.tables.discovery import DiscoveryRunRow, RunEventRow, RunNotFound
from app.tables.identity import get_or_create_owner
from app.tables.settings import UserSettingsRow
from domain.job_query import JobFilter, JobItem, JobPage, RunResults
from domain.llm import LlmSettingsPatch, LlmSettingsStore
from domain.sources.registry import AdapterEntry, register_adapter, unregister_adapter
from test_identity_db import APP_ROLE, _create_user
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
                        "updated_at": "2026-12-08T08:00:00Z",
                    },
                    request=request,
                )
            if request.url.path == "/api/settings":
                assert request.url.params["include_cv_target"] == "true"
                return httpx.Response(200, json={
                    "sources": {},
                    "remote_cv_consent_for": {
                        "provider": "own_key", "model": "m", "updated_at": "2026-12-08T08:00:00Z",
                    },
                }, request=request)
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
    settings = await tools.call_tool(context, "read_settings", {})
    assert len(bodies) == 1
    target = settings["remote_cv_consent_for"]
    assert target == {"provider": "own_key", "model": "m", "updated_at": "2026-12-08T08:00:00Z"}
    result = await tools.call_tool(
        context, "extract_cv", {
            "text": SAMPLE_TEXT, "confirm_remote_cv": True, "remote_cv_consent_for": target,
        }
    )
    assert result["ok"] is True
    assert result["profile"]["full_name"] == "Synthetic Candidate"
    extract_body = next(
        body for body in bodies if "text" in body or "files" in body
    )
    assert extract_body["confirm_remote_cv"] is True
    assert extract_body["remote_cv_consent_for"] == target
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
    target = {"provider": provider, "model": "synthetic", "updated_at": "2026-12-08T08:00:00Z"}

    def responder(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/llm/settings":
            return httpx.Response(200, json={
                **target, "local_base_url": None, "num_ctx": 4096, "reasoning": "off",
                "api_key_configured": True,
            })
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
        request = {"text": SAMPLE_TEXT, "confirm_remote_cv": True}
        with pytest.raises(ToolError) as caught:
            await tools.call_tool(context, "extract_cv", request)
        assert caught.value.code == "remote_cv_consent_required"
        with pytest.raises(ToolError) as caught:
            await tools.call_tool(context, "extract_cv", {
                **request, "remote_cv_consent_for": {**target, "model": "other-model"},
            })
        assert caught.value.code == "remote_cv_destination_changed"
        assert sent == []
        confirmed = {**request, "remote_cv_consent_for": target}
        result = await tools.call_tool(context, "extract_cv", confirmed)
        assert result["provider"] == provider
        assert sent == [confirmed]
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


# Isolated ASGI component. This fixture never starts a listener or opens an app database.
_ORIGIN = "https://review.example.test"
_ISSUER = "https://identity.example.test"
_MODERN = "2026-07-28"
_VERSION = "io.modelcontextprotocol/protocolVersion"
_CAPS = "io.modelcontextprotocol/clientCapabilities"


class _SyntheticReview:
    def __init__(self) -> None:
        self.grants = {
            key: VerifiedGrant(
                user_id=UUID(int=i), issuer=_ISSUER, audience=_ORIGIN + REVIEW_PATH,
                expires_at=datetime.now(UTC) + timedelta(minutes=2), revoked=False,
                scopes=frozenset({REVIEW_SCOPE}), review_consent_for=UUID(int=i),
            )
            for i, key in enumerate(("alpha", "bravo"), 1)
        }
        self.checks = 0
        self.reads: list[tuple[UUID, JobFilter]] = []
        self.app = create_review_app(
            origin=_ORIGIN, issuer=_ISSUER, verify=self.verify, read_page=self.read
        )

    async def verify(self, token: str) -> VerifiedGrant | None:
        self.checks += 1
        if token == "offline":
            raise RuntimeError("private-verifier-details")
        return self.grants.get(token)

    async def read(self, user_id: UUID, query: JobFilter) -> ReviewPage:
        self.reads.append((user_id, query))
        await asyncio.sleep(0)
        if query.q == "reader-error":
            raise ToolError("private-reader-code", "private-reader-details")
        row = {
            "id": f"job-{user_id.int}", "title": "Engineer", "company": "Synthetic",
            "work_type": "remote", "source": "fixture", "action": "open", "archived": False,
            "collected_at": "2026-12-01T09:00:00Z", "description": "private-description",
            "url": f"https://jobs.example.test/role/{user_id.int}",
            "profile": "private-profile", "notes": "private-note", "user_id": str(user_id),
        }
        if query.q in ("wrong-row", "wrong-page"):
            row["title"] = query.q  # Satisfy the text filter so only owner checks can reject it.
        if query.q == "wrong-row":
            row["user_id"] = str(UUID(int=2))
        owner = UUID(int=2) if query.q == "wrong-page" else user_id
        rows = [row]
        if query.q == "mixed":
            # A foreign fourth row must invalidate the count too, even outside the three cards.
            rows = [{**row, "title": "Mixed engineer", "id": f"role-{i}"} for i in range(4)]
            rows[-1]["user_id"] = str(UUID(int=2))
        return ReviewPage(owner, {"items": rows, "page": 1, "page_size": 50, "total": len(rows)})

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url=_ORIGIN)


def _remote_call(
    method: str = "tools/call",
    *,
    token: str = "alpha",
    name: str = tools.REVIEW_TOOL,
    version: str = _MODERN,
    **arguments: object,
) -> dict[str, Any]:
    headers = {
        "Accept": "application/json, text/event-stream",
        "Authorization": f"Bearer {token}",
        "MCP-Protocol-Version": version,
        "Mcp-Method": method,
    }
    params: dict[str, Any] = {"_meta": {_VERSION: version, _CAPS: {}}}
    if method == "tools/call":
        headers["Mcp-Name"] = name
        params.update(name=name, arguments=arguments)
    return {
        "headers": headers,
        "json": {"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
    }


async def test_remote_review_requires_a_live_grant_and_publishes_resource_metadata() -> None:
    fixture = _SyntheticReview()
    async with fixture.client() as client:
        metadata = await client.get(METADATA_PATH)
        assert metadata.json() == {
            "resource": _ORIGIN + REVIEW_PATH, "authorization_servers": [_ISSUER],
            "scopes_supported": ["jobs:review"], "bearer_methods_supported": ["header"],
        }
        for method in ("server/discover", "tools/list", "tools/call"):
            request = _remote_call(method)
            del request["headers"]["Authorization"]
            request["headers"]["Cookie"] = "__Host-hireex_session=alpha"
            response = await client.post(REVIEW_PATH, **request)
            assert response.status_code == 401
            assert response.headers["cache-control"] == "no-store"
            challenge = response.headers["www-authenticate"]
            assert f'resource_metadata="{_ORIGIN}{METADATA_PATH}"' in challenge
            assert 'scope="jobs:review"' in challenge
        assert fixture.checks == 0
        assert (await client.post(REVIEW_PATH, **_remote_call(token="unknown"))).status_code == 401
        for method in ("GET", "DELETE"):
            response = await client.request(method, REVIEW_PATH)
            assert response.status_code == 405 and response.headers["allow"] == "POST"
        for path in ("/mcp", "/mcp/demo", "/api/jobs", "/api/privacy/export"):
            assert (await client.post(path)).status_code == 404
    assert not fixture.reads


@pytest.mark.parametrize(
    ("changes", "status"),
    [
        ({"audience": _ORIGIN}, 401),
        ({"issuer": "https://other.example.test"}, 401),
        ({"expires_at": datetime(2000, 1, 1, tzinfo=UTC)}, 401),
        ({"revoked": True}, 401),
        ({"scopes": frozenset({"jobs:write"})}, 403),
        ({"review_consent_for": None}, 403),
        ({"review_consent_for": UUID(int=2)}, 403),
    ],
)
async def test_remote_review_rechecks_access_on_each_request(
    changes: dict[str, Any], status: int
) -> None:
    fixture = _SyntheticReview()
    async with fixture.client() as client:
        assert (await client.post(REVIEW_PATH, **_remote_call())).status_code == 200
        fixture.grants["alpha"] = fixture.grants["alpha"].model_copy(update=changes)
        request = _remote_call()
        request["json"]["params"]["_meta"]["consent"] = True
        response = await client.post(REVIEW_PATH, **request)
        assert response.status_code == status
        if "scopes" in changes:
            assert 'error="insufficient_scope"' in response.headers["www-authenticate"]
        assert len(fixture.reads) == 1 and fixture.checks == 2


async def test_remote_review_isolated_inline_calls_and_bounded_projection() -> None:
    fixture = _SyntheticReview()
    async with fixture.client() as client:
        requests = []
        for token in ("alpha", "bravo"):
            req = _remote_call(token=token, q="Engineer", company="Synthetic", work_type="remote")
            req["headers"].update({"Origin": _ORIGIN, "Mcp-Session-Id": "same"})
            req["json"]["params"]["_meta"]["user_id"] = "ignored"
            requests.append(client.post(REVIEW_PATH, **req))
        responses = await asyncio.gather(*requests)
    assert {uid.int for uid, _ in fixture.reads} == {1, 2}
    for _, query in fixture.reads:
        assert query.q == "Engineer" and query.company_exact == "Synthetic"
        assert (query.action, query.archived, query.page, query.page_size) == ("open", False, 1, 50)
        assert query.closed is False
    for i, response in enumerate(responses, 1):
        assert response.status_code == 200 and "mcp-session-id" not in response.headers
        assert "private-" not in response.text and str(UUID(int=i)) not in response.text
        result = response.json()["result"]
        assert result["resultType"] == "complete" and result["isError"] is False
        brief = result["structuredContent"]
        assert json.loads(result["content"][0]["text"]) == brief
        assert [row["url"] for row in brief["items"]] == [f"https://jobs.example.test/role/{i}"]
        assert brief["next_action"] == {"kind": "verify_location", "job_id": f"job-{i}"}


async def test_remote_review_negotiates_only_modern_requests() -> None:
    fixture = _SyntheticReview()
    async with fixture.client() as client:
        discovery = await client.post(REVIEW_PATH, **_remote_call("server/discover"))
        assert discovery.json()["result"]["supportedVersions"] == [_MODERN]
        listing = await client.post(REVIEW_PATH, **_remote_call("tools/list"))
        tool, = listing.json()["result"]["tools"]
        assert tool["name"] == tools.REVIEW_TOOL and tool["annotations"]["readOnlyHint"]
        for method in ("server/discover", "tools/list", "tools/call"):
            mismatch = await client.post(REVIEW_PATH, **_remote_call(method, version="2099-01-01"))
            assert mismatch.status_code == 400
            assert mismatch.json()["error"]["code"] == -32022
            assert mismatch.json()["error"]["data"] == {
                "requested": "2099-01-01", "supported": [_MODERN],
            }
        legacy = await client.post(REVIEW_PATH, **_remote_call("initialize"))
        assert legacy.status_code == 404 and legacy.json()["error"]["code"] == -32601
        for field in (_CAPS, _VERSION):
            bad = _remote_call()
            del bad["json"]["params"]["_meta"][field]
            incomplete = await client.post(REVIEW_PATH, **bad)
            assert incomplete.status_code == 400 and incomplete.json()["error"]["code"] == -32602
        assert not fixture.reads
        encoded = _remote_call()
        name = base64.b64encode(tools.REVIEW_TOOL.encode()).decode()
        encoded["headers"]["Mcp-Name"] = f"=?base64?{name}?="
        assert (await client.post(REVIEW_PATH, **encoded)).status_code == 200
    assert len(fixture.reads) == 1


@pytest.mark.parametrize(
    ("header", "value", "status"),
    [
        ("Origin", "https://other.example.test", 403),
        ("Origin", "null", 403),
        ("Host", "other.example.test", 403),
        ("Authorization", "Basic alpha", 401),
        ("Authorization", "Bearer alpha, Bearer bravo", 400),
        ("Accept", "application/json", 406),
        ("Accept", "application/json;q=0, text/event-stream", 406),
        ("Content-Length", str(MAX_BODY_BYTES + 1), 413),
        ("Content-Type", "text/plain", 415),
        ("Mcp-Method", None, 400),
        ("Mcp-Method", "tools/list", 400),
        ("Mcp-Name", None, 400),
        ("Mcp-Name", "extract_cv", 400),
        ("Mcp-Name", "=?base64?*?=", 400),
        ("MCP-Protocol-Version", None, 400),
        ("MCP-Protocol-Version", "1999-01-01", 400),
    ],
)
async def test_remote_review_transport_refusals(
    header: str, value: str | None, status: int
) -> None:
    fixture = _SyntheticReview()
    req = _remote_call()
    if value is None:
        del req["headers"][header]
    else:
        req["headers"][header] = value
    async with fixture.client() as client:
        response = await client.post(REVIEW_PATH, **req)
        assert response.status_code == status and response.headers["cache-control"] == "no-store"
        if status == 400 and header == "Authorization":
            assert 'error="invalid_request"' in response.headers["www-authenticate"]
            assert fixture.checks == 0
        elif status == 400:
            assert response.json()["error"]["code"] == -32020
    assert not fixture.reads


async def test_remote_review_rejects_ambiguous_or_oversized_messages() -> None:
    async def chunks() -> AsyncIterator[bytes]:
        yield b" " * MAX_BODY_BYTES
        yield b"x"

    fixture = _SyntheticReview()
    async with fixture.client() as client:
        req = _remote_call()
        headers = {**req["headers"], "Content-Type": "application/json"}
        for data in (b"[{}]", b"{}", b"\xff", b'{"id":1,"id":2}', b'{"id":NaN}'):
            response = await client.post(REVIEW_PATH, headers=headers, content=data)
            assert response.status_code == 400 and "id" not in response.json()
        oversized = await client.post(REVIEW_PATH, headers=headers, content=chunks())
        assert oversized.status_code == 413
        assert (await client.post(REVIEW_PATH + "?q=1", **req)).status_code == 400
        for key in ("Authorization", "Mcp-Name", "Mcp-Method", "MCP-Protocol-Version"):
            duplicated = [*headers.items(), (key.lower(), headers[key])]
            checks = fixture.checks
            reply = await client.post(REVIEW_PATH, headers=duplicated, json=req["json"])
            assert reply.status_code == 400
            if key == "Authorization":
                assert 'error="invalid_request"' in reply.headers["www-authenticate"]
                assert fixture.checks == checks
    assert not fixture.reads


async def test_remote_review_never_dispatches_setup_or_accepts_client_identity() -> None:
    fixture = _SyntheticReview()
    async with fixture.client() as client:
        for tool in tools.TOOL_DEFINITIONS:
            if tool["name"] == tools.REVIEW_TOOL:
                continue
            req = _remote_call(name=tool["name"], confirm_remote_cv=True)
            response = await client.post(REVIEW_PATH, **req)
            assert response.status_code == 400 and response.json()["error"]["code"] == -32602
        for field in ("user_id", "profile", "cv", "path", "confirm_remote_cv", "consent"):
            req = _remote_call(**{field: "private-value"})
            response = await client.post(REVIEW_PATH, **req)
            assert response.json()["result"]["isError"] and "private-value" not in response.text
    assert not fixture.reads


async def test_remote_review_refuses_misbound_pages_and_hides_failures(
    caplog: pytest.LogCaptureFixture,
) -> None:
    fixture = _SyntheticReview()
    async with fixture.client() as client:
        caplog.set_level("DEBUG")
        offline = await client.post(REVIEW_PATH, **_remote_call(token="offline"))
        assert offline.status_code == 503 and "private-" not in offline.text
        for args in (
            {"q": "wrong-page"}, {"q": "wrong-row"}, {"q": "reader-error"},
            {"company": "private-company"}, {"q": "private-query"}, {"q": "mixed"},
        ):
            reply = await client.post(REVIEW_PATH, **_remote_call(**args))
            assert reply.json()["result"]["isError"]
            assert "private-" not in reply.text and "job-1" not in reply.text
    assert "private-" not in caplog.text and "alpha" not in caplog.text


async def test_remote_review_not_mounted_on_hireex_apps(tmp_path: Path) -> None:
    from test_demo_mcp import _default_settings, _demo_settings

    settings = Settings(data_dir=tmp_path / "local")
    # The demo refuses every unlisted write before routing, mounted or not.
    for config, endpoint, refused in (
        (settings, "http://localhost", 404),
        (_default_settings(tmp_path), "https://hireex.ai", 404),
        (_demo_settings(tmp_path), "https://demo.hireex.ai", 403),
    ):
        app = create_app(config, require_web=False)
        assert REVIEW_PATH not in {route.path for route in iter_route_contexts(app.routes)}
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=endpoint
        ) as client:
            assert (await client.post(REVIEW_PATH, **_remote_call())).status_code == refused
            assert (await client.get(METADATA_PATH)).status_code == 404


def test_remote_review_requires_explicit_https_trust_configuration() -> None:
    fixture = _SyntheticReview()
    for origin, issuer in (
        ("http://review.example.test", _ISSUER),
        ("https://review.example.test/subpath", _ISSUER),
        (_ORIGIN, "https://user@identity.example.test"),
        (_ORIGIN, "https://identity.example.test?query=1"),
        (_ORIGIN, "https://identity.example.test#fragment"),
        (_ORIGIN, "http://identity.example.test"),
    ):
        with pytest.raises(ValueError):
            create_review_app(
                origin=origin, issuer=issuer, verify=fixture.verify, read_page=fixture.read
            )


async def test_remote_review_ipv6_origin_and_pre_auth_metadata() -> None:
    # Documentation-only IPv6 address. The ASGI transport never resolves it.
    origin = "https://[2001:db8::7]:9443"
    fixture = _SyntheticReview()
    fixture.grants["alpha"] = fixture.grants["alpha"].model_copy(
        update={"audience": origin + REVIEW_PATH}
    )
    app = create_review_app(
        origin=origin, issuer=_ISSUER, verify=fixture.verify, read_page=fixture.read
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url=origin
    ) as client:
        metadata = await client.get(METADATA_PATH, headers={"Origin": origin})
        assert metadata.status_code == 200 and metadata.json()["resource"] == origin + REVIEW_PATH
        assert metadata.headers["cache-control"] == "no-store"
        denied = await client.post(REVIEW_PATH)
        assert denied.status_code == 401
        assert f'resource_metadata="{origin}{METADATA_PATH}"' in denied.headers["www-authenticate"]
        for invalid in ("https://[2001:db8::7]", "https://[2001:db8::8]:9443"):
            headers = {"Origin": invalid}
            assert (await client.get(METADATA_PATH, headers=headers)).status_code == 403
            assert (await client.post(REVIEW_PATH, headers=headers)).status_code == 403
        assert fixture.checks == 0 and not fixture.reads
        request = _remote_call()
        request["headers"]["Origin"] = origin
        assert (await client.post(REVIEW_PATH, **request)).status_code == 200
        # The other synthetic grant is for the original DNS resource.
        other = await client.post(REVIEW_PATH, **_remote_call(token="bravo"))
        assert other.status_code == 401 and len(fixture.reads) == 1


async def test_remote_review_omits_unreadable_error_ids_and_rejects_notifications() -> None:
    fixture = _SyntheticReview()
    context = McpContext(review_only=True)
    async with fixture.client() as client:
        req = _remote_call()
        headers = {**req["headers"], "Content-Type": "application/json"}
        malformed = await client.post(REVIEW_PATH, headers=headers, content=b'{"id":0,')
        assert malformed.status_code == 400 and malformed.json()["error"]["code"] == -32700
        assert "id" not in malformed.json()

        del req["json"]["id"]
        for fields in ({}, {"id": None}, {"id": False}, {"id": 0.5}, {"id": []}, {"id": {}}):
            message = {**req["json"], **fields}
            response = await client.post(REVIEW_PATH, headers=headers, json=message)
            assert response.status_code == 400
            stdio = await handle_review_stdio(context, message)
            for error in (response.json(), stdio):
                assert error and error["error"]["code"] == -32600 and "id" not in error

        notification = _remote_call("notifications/cancelled")
        del notification["json"]["id"]
        rejected = await client.post(REVIEW_PATH, **notification)
        assert rejected.status_code == 400 and "id" not in rejected.json()
        assert await handle_review_stdio(context, notification["json"]) is None
    assert not fixture.reads


@pytest.mark.parametrize("identifier", [0, "", 17, "review-5"])
async def test_remote_review_preserves_valid_ids_on_malformed_rpc(identifier: int | str) -> None:
    fixture = _SyntheticReview()
    request = _remote_call()
    request["json"].update(id=identifier, jsonrpc="1.0")
    async with fixture.client() as client:
        response = await client.post(REVIEW_PATH, **request)
    assert response.status_code == 400 and not fixture.reads
    stdio = await handle_review_stdio(McpContext(review_only=True), request["json"])
    for error in (response.json(), stdio):
        assert error and error["error"]["code"] == -32600
        assert error["id"] == identifier and type(error["id"]) is type(identifier)


async def test_fixture_review_refuses_unscoped_reads_before_connecting() -> None:
    owner, run = UUID(int=1), UUID(int=2)
    database = Mock(spec=Database, runtime_role=None)
    with pytest.raises(ValueError, match="hireex_app"):
        fixture_run_reader(database=database, approved_runs={owner: run})
    database.runtime_role = "hireex_app"
    read = fixture_run_reader(database=database, approved_runs={owner: run})
    query = JobFilter(action="open", archived=False, closed=False, page_size=50)
    with pytest.raises(ValueError):
        await read(UUID(int=3), query)
    for change in (
        {"page": 2}, {"page_size": 51}, {"action": None}, {"action": "saved"},
        {"archived": True}, {"closed": None}, {"closed": True}, {"sort": "recent"},
        {"blocked_companies": ("Other",)},
    ):
        with pytest.raises(ValueError):
            await read(owner, query.model_copy(update=change))
    database.session_scope.assert_not_called()


def _review_posting(name: str, company: str) -> dict[str, Any]:
    from test_job_query import _posting

    return _posting(
        source="fixture", source_job_id=name, title=f"Engineer {name}", company=company,
        location=None, work_type="remote", posted_at=None, collected_at=datetime.now(UTC),
        description="private-description",
    )


async def test_both_shortlist_readers_filter_before_paging_and_protect_source_details(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    owner = uuid4()
    base = JobItem(
        **_review_posting("external", "Synthetic"), id=uuid4(), action="open",
        archived=False, score=90, raw_score=90, duplicate=None,
    ).model_copy(update={
        "source": "airtable", "url": "https://example.test/roles?view=private",
        "attribution": "Airtable shared view private",
    })
    closed = base.model_copy(update={"id": uuid4(), "closed": True, "score": 99})
    public = base.model_copy(update={
        "id": uuid4(), "source": "greenhouse", "score": 85,
        "url": "https://example.test/roles?id=42&utm_source=private",
        "attribution": "Greenhouse board Synthetic",
    })
    jobs = [closed, base, public] + [
        public.model_copy(update={"id": uuid4(), "score": 70}) for _ in range(48)
    ]

    def page(query: JobFilter) -> JobPage:
        assert query.action == "open" and query.archived is False
        visible = [job for job in jobs if query.closed is None or job.closed == query.closed]
        end = query.offset + query.page_size
        return JobPage(
            state="ok", items=visible[query.offset:end], total=len(visible),
            page=query.page, page_size=query.page_size, has_next=end < len(visible),
        )

    async def read_direct(
        session: Any, *, user_id: UUID, filter: JobFilter, **kwargs: Any,
    ) -> JobPage:
        assert user_id == owner and filter.blocked_companies == ("Blocked", "blocked")
        return page(filter)

    monkeypatch.setattr(tools, "_owner", AsyncMock(return_value=Mock(id=owner)))
    monkeypatch.setattr(tools, "session_scope", MagicMock())
    monkeypatch.setattr(tools, "query_jobs", read_direct)
    settings = Mock(spec=SettingsStore)
    settings.get = AsyncMock(return_value=UserSettings(blocked_companies=["Blocked"]))
    direct = McpContext(
        settings=Settings(), settings_store=settings, profile_store=ProfileStore(tmp_path),
    )
    app = FastAPI()

    @app.get("/api/jobs")
    async def read_loopback(query: JobFilter = Depends(job_filter)) -> JobPage:
        return page(query)

    http = _context_for(app)
    try:
        for name, args in (("read_shortlist", {"page_size": 3}), ("find_jobs_to_review", {})):
            result = await tools.call_tool(direct, name, args)
            assert result == await tools.call_tool(http, name, args)
            assert "private" not in json.dumps(result)
            items = result["items"]
            if name == "read_shortlist":
                assert result["total"] == 51
                assert items[0]["closed"] is True and items[0]["id"] == str(closed.id)
                items = items[1:]
            else:
                assert (result["total"], result["examined"], result["remaining"]) == (50, 50, 0)
                assert result["next_action"]["job_id"] == str(base.id)
            assert items[0]["url"] is None and items[0]["attribution"] == "Airtable shared view"
            assert items[1]["url"] == "https://example.test/roles?id=42"
            assert items[1]["attribution"] == "Greenhouse board Synthetic"
    finally:
        await http.client.close()


async def test_fixture_review_binds_the_query_and_projects_a_shortlist(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user, approved = uuid4(), uuid4()
    mapping = {user: approved}
    db = MagicMock(spec=Database, runtime_role=APP_ROLE)
    session = db.session_scope.return_value.__aenter__.return_value
    session.get = AsyncMock(return_value=UserSettingsRow(
        user_id=user, document={"blocked_companies": ["Blocked"]},
    ))
    run = RunResults(
        id=approved, status="completed", state="ok", membership_tracked=True,
        automation_enabled=False, observed_count=1, has_failures=False,
        heartbeat_at=None, lease_expires_at=None,
    )
    item = JobItem(
        **_review_posting("shared", "Synthetic"), id=uuid4(), action="open",
        archived=False, score=71, raw_score=95, duplicate=None,
    )
    page = JobPage(
        state="ok", scope="run", run=run, page=1, page_size=50, total=1,
        items=[item], has_next=False,
    )
    fetch = AsyncMock(return_value=page)
    monkeypatch.setattr("mcp.fixture_review.query_jobs", fetch)
    read = fixture_run_reader(database=db, approved_runs=mapping)
    mapping.clear()
    query = JobFilter(
        action="open", archived=False, closed=False, page_size=50,
        q="Engineer", company_exact="Synthetic",
    )
    result = await read(user, query)
    db.session_scope.assert_called_once_with(user_id=user)
    session.get.assert_awaited_once_with(UserSettingsRow, user)
    fetch.assert_awaited_once_with(
        session, user_id=user, filter=query.with_blocked(["Blocked"]), run_id=approved,
    )
    assert result.user_id == user and set(result.page) == {"page", "page_size", "total", "items"}
    row, = result.page["items"]
    assert row["id"] == str(item.id) and row["score"] == 71
    assert set(row) == {
        "id", "title", "company", "source", "attribution", "url", "collected_at",
        "location", "work_type", "salary_min", "salary_max", "salary_currency",
        "salary_period", "score", "action", "archived", "closed",
    }
    assert "private-" not in json.dumps(result.page)
    for update in (
        {"id": uuid4()}, {"status": "active"}, {"membership_tracked": False},
        {"state": "partial", "has_failures": True}, {"observed_count": 0},
    ):
        fetch.return_value = page.model_copy(update={"run": run.model_copy(update=update)})
        with pytest.raises(ValueError):
            await read(user, query)
    fetch.reset_mock()
    for unavailable in (
        None, UserSettingsRow(user_id=user, document={}),
        UserSettingsRow(user_id=uuid4(), document={"blocked_companies": []}),
    ):
        session.get.return_value = unavailable
        with pytest.raises(ValueError):
            await read(user, query)
    fetch.assert_not_awaited()


@pytest.fixture
async def review_database(identity_database: str) -> AsyncIterator[Database]:
    from sqlalchemy import text

    runtime = Database(identity_database, runtime_role=APP_ROLE)
    try:
        async with runtime.session_scope() as session:
            assert await session.scalar(text("SELECT current_user")) == APP_ROLE
            assert await session.scalar(text(
                "SELECT NOT (rolsuper OR rolbypassrls) FROM pg_roles WHERE rolname = current_user"
            ))
        yield runtime
    finally:
        await runtime.close()


async def test_fixture_review_database_rejects_unavailable_runs_but_accepts_empty(
    review_database: Database,
) -> None:
    user, other = await _create_user(), await _create_user()
    empty, untracked, active, failed, foreign = (uuid4() for _ in range(5))
    async with session_scope(user_id=other) as session:
        session.add(DiscoveryRunRow(id=foreign, user_id=other, status="completed"))
    async with session_scope(user_id=user) as session:
        session.add_all([
            DiscoveryRunRow(id=empty, user_id=user, status="completed"),
            DiscoveryRunRow(
                id=untracked, user_id=user, status="completed", membership_tracked=False,
            ),
            DiscoveryRunRow(id=active, user_id=user, status="queued"),
            DiscoveryRunRow(id=failed, user_id=user, status="completed"),
        ])
        await session.flush()
        session.add(RunEventRow(
            user_id=user, run_id=failed, sequence=1, kind="transitioned",
            severity="warning", details={"invalid": 1},
        ))

    async def read(run_id: UUID) -> ReviewPage:
        reader = fixture_run_reader(database=review_database, approved_runs={user: run_id})
        query = JobFilter(action="open", archived=False, closed=False, page_size=50)
        return await reader(user, query)

    with pytest.raises(ValueError, match="settings"):
        await read(empty)
    async with session_scope(user_id=user) as session:
        session.add(UserSettingsRow(user_id=user, document={"blocked_companies": []}))
    for unavailable in (foreign, uuid4()):
        with pytest.raises(RunNotFound):
            await read(unavailable)
    for incomplete in (untracked, active, failed):
        with pytest.raises(ValueError, match="Unavailable fixture run"):
            await read(incomplete)
    assert (await read(empty)).page == {"page": 1, "page_size": 50, "total": 0, "items": []}


async def test_fixture_review_database_isolates_counts_cards_and_withdrawal(
    review_database: Database,
) -> None:
    from plugins.hireex.tests.support import score

    from app.tables.discovery import RunPostingRow
    from app.tables.jobs import UserJobStateRow, upsert_posting
    from domain.jobs import normalize_posting

    alpha, bravo = await _create_user(), await _create_user()
    approved = {alpha: uuid4(), bravo: uuid4()}
    historical = uuid4()
    seen_by_both = ["shared", "blocked", "saved", "archived"]
    overflow = [f"outside-{n}" for n in range(51)]
    ids: dict[str, UUID] = {}
    async with session_scope() as session:
        for name in [*seen_by_both, "alpha", "bravo", *overflow]:
            company = "Hidden Labs" if name == "blocked" else "Synthetic"
            posting = normalize_posting(_review_posting(name, company))
            ids[name] = (await upsert_posting(session, posting)).id

    for owner, run_id, names in [
        (alpha, approved[alpha], [*seen_by_both, "alpha"]),
        (alpha, historical, overflow),
        (bravo, approved[bravo], [*seen_by_both, "bravo", *overflow]),
    ]:
        async with session_scope(user_id=owner) as session:
            session.add(DiscoveryRunRow(id=run_id, user_id=owner, status="completed"))
            await session.flush()
            session.add_all([
                RunPostingRow(
                    user_id=owner, run_id=run_id, posting_id=ids[name],
                    observed_at=datetime.now(UTC),
                ) for name in names
            ])
            if run_id == approved[owner]:
                blocked = ["hidden labs"] if owner == alpha else []
                session.add(UserSettingsRow(user_id=owner, document={"blocked_companies": blocked}))
    async with session_scope(user_id=alpha) as session:
        session.add_all([
            UserJobStateRow(user_id=alpha, posting_id=ids["saved"], action="saved"),
            UserJobStateRow(user_id=alpha, posting_id=ids["archived"], archived=True),
        ])
    # The same user's unapproved high scores would crowd out every approved row
    # if run membership were applied after the limit.
    for name in overflow:
        await score(alpha, ids[name], 99)
    for owner, scores in [
        (alpha, {"shared": 92, "alpha": 75}),
        (bravo, {"bravo": 81, "shared": 41, "saved": 30, "archived": 20, "blocked": 10}),
    ]:
        for name, value in scores.items():
            await score(owner, ids[name], value)

    read = fixture_run_reader(database=review_database, approved_runs=approved)
    query = JobFilter(action="open", archived=False, closed=False, page_size=50)
    left, right = await asyncio.gather(read(alpha, query), read(bravo, query))
    assert (left.user_id, right.user_id) == (alpha, bravo)
    assert left.page["total"] == 2
    assert [r["id"] for r in left.page["items"]] == [str(ids[k]) for k in ("shared", "alpha")]
    assert right.page["total"] == 56 and len(right.page["items"]) == 50
    assert [r["id"] for r in right.page["items"][:5]] == [
        str(ids[k]) for k in ("bravo", "shared", "saved", "archived", "blocked")
    ]
    assert str(ids["alpha"]) not in json.dumps(right.page)
    assert "private-" not in json.dumps([left.page, right.page])

    fixture = _SyntheticReview()
    for token, user in (("alpha", alpha), ("bravo", bravo)):
        fixture.grants[token] = fixture.grants[token].model_copy(
            update={"user_id": user, "review_consent_for": user}
        )

    async def counted(user_id: UUID, query: JobFilter) -> ReviewPage:
        fixture.reads.append((user_id, query))
        return await read(user_id, query)

    fixture.app = create_review_app(
        origin=_ORIGIN, issuer=_ISSUER, verify=fixture.verify, read_page=counted,
    )
    async with fixture.client() as client:
        responses = await asyncio.gather(*[
            client.post(REVIEW_PATH, **_remote_call(token=token, q="Engineer"))
            for token in ("alpha", "bravo")
        ])
        for response in responses:
            assert response.status_code == 200 and "private-" not in response.text
            assert all(str(key) not in response.text for key in (*approved, *approved.values()))
        a, b = (response.json()["result"]["structuredContent"] for response in responses)
        assert (a["total"], a["examined"], a["remaining"]) == (2, 2, 0)
        assert (b["total"], b["examined"], b["remaining"]) == (56, 50, 6)
        assert [item["score"] for item in a["items"]] == [92, 75]
        assert [item["score"] for item in b["items"]] == [81, 41, 30]
        assert a["next_action"] == {"kind": "verify_location", "job_id": str(ids["shared"])}
        assert a["items"][0]["url"] == "https://boards.example.test/fixture/shared"
        for token, total in (("alpha", 0), ("bravo", 1)):
            result = await client.post(
                REVIEW_PATH, **_remote_call(token=token, company="hidden labs")
            )
            assert result.json()["result"]["structuredContent"]["total"] == total
        calls = len(fixture.reads)
        masked = await client.post(REVIEW_PATH, **_remote_call(run_id=str(historical)))
        assert masked.json()["result"]["isError"] and len(fixture.reads) == calls
        fixture.grants["alpha"] = fixture.grants["alpha"].model_copy(
            update={"review_consent_for": None}
        )
        denied = await client.post(REVIEW_PATH, **_remote_call())
        assert denied.status_code == 403 and len(fixture.reads) == calls
