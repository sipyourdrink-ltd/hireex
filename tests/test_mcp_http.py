"""Loopback MCP tools against the real app over ASGI transport.

TDD for the production MCP path: the app under test is a real
:func:`app.main.create_app` built with local single-user settings, the model
seams are fakes that never touch a network or a real CV, and the tools run
through the production ``mcp.__main__._context`` wiring with an ASGI
transport injected. A missing app server is an honest ``app_not_running``
error, never a faked "ready".
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
import mcp.__main__ as mcp_main
import mcp.tools as tools
import pytest
from mcp.client import HireexApiClient, validate_api_url
from mcp.tools import McpContext, ToolError

from app.config import Settings
from app.db import session_scope
from app.main import create_app
from app.settings_store import OnboardingPatch, SettingsPatch, SettingsStore
from app.tables.identity import get_or_create_owner
from domain.llm import LlmSettingsPatch, LlmSettingsStore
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

    async def fake_pull_runner(model: str) -> dict[str, Any]:
        return {"ok": True, "status": "pulled", "model": model}

    app.state.local_pull_runner = fake_pull_runner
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
    assert recommended["model"].startswith("qwen2.5:")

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
