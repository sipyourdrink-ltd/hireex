"""Loopback MCP setup server: tool surface, consent, and shared runs.

No model download happens in these tests. A fake puller records what it was
asked for, the CV tool is refused before any content reaches a service unless
local processing is approved, and a UI-style ``start_discovery`` call and the MCP
tool converge on the same open run id.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from mcp.server import (
    create_server,
    handle_message,
    handle_message_sync,
    is_loopback_address,
)
from mcp.tools import TOOL_DEFINITIONS, McpContext

from app.config import Settings
from app.db import session_scope
from app.profile_store import ProfileStore
from app.services.discovery import start_discovery
from app.settings_store import SettingsStore
from app.tables.identity import get_or_create_owner
from domain.llm import LlmSettingsPatch, LlmSettingsStore
from test_identity_db import identity_database as identity_database
from test_identity_db import postgres_database as postgres_database

SECRET = "sk-mcp-secret-never-echoed-0123456789"
EXPECTED_TOOLS = {
    "status",
    "hardware_check",
    "recommend_model",
    "pull_model",
    "setup_cv",
    "extract_cv",
    "read_settings",
    "choose_sources",
    "start_discovery",
}


def _context(
    data_dir: Path,
    *,
    local: bool = True,
    puller: Any = None,
) -> McpContext:
    settings = (
        Settings(database_url="postgresql+asyncpg://u@127.0.0.1:5432/hireex_test")
        if local
        else Settings(
            database_url="postgresql+asyncpg://u@127.0.0.1:5432/hireex_test",
            local_single_user=False,
            jwt_secret="synthetic-secret-only-for-mcp-tests",
        )
    )
    return McpContext(
        settings=settings,
        settings_store=SettingsStore(data_dir),
        profile_store=ProfileStore(data_dir),
        puller=puller,
    )


async def _call(context: McpContext, name: str, arguments: Any) -> tuple[dict, bool]:
    response = await handle_message(
        context,
        {
            "jsonrpc": "2.0",
            "id": 7,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        },
    )
    assert response is not None
    result = response["result"]
    return json.loads(result["content"][0]["text"]), bool(result["isError"])


async def _owner_id() -> UUID:
    async with session_scope() as session:
        return (await get_or_create_owner(session)).id


async def test_tools_list_and_loopback_binding(tmp_path: Path) -> None:
    context = _context(tmp_path)
    response = await handle_message(
        context, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    )
    assert response is not None
    assert {tool["name"] for tool in response["result"]["tools"]} == EXPECTED_TOOLS
    assert {tool["name"] for tool in TOOL_DEFINITIONS} == EXPECTED_TOOLS
    for tool in TOOL_DEFINITIONS:
        assert tool["inputSchema"]["additionalProperties"] is False

    assert is_loopback_address("127.0.0.1")
    assert is_loopback_address("::1")
    assert is_loopback_address("localhost")
    assert not is_loopback_address("10.0.0.8")
    assert not is_loopback_address("192.168.1.20")

    with pytest.raises(ValueError):
        create_server(context, host="0.0.0.0")
    with pytest.raises(ValueError):
        create_server(context, host="example.com")

    server = create_server(context)
    try:
        assert server.server_address[0] == "127.0.0.1"
    finally:
        server.server_close()


def test_protocol_errors_are_explicit(tmp_path: Path) -> None:
    context = _context(tmp_path)
    assert handle_message_sync(context, b"not-json") == {
        "jsonrpc": "2.0",
        "id": None,
        "error": {"code": -32700, "message": "parse error"},
    }
    unknown = asyncio.run(
        handle_message(context, {"jsonrpc": "2.0", "id": 2, "method": "nope"})
    )
    assert unknown is not None
    assert unknown["error"]["code"] == -32601
    invalid = asyncio.run(
        handle_message(context, {"jsonrpc": "2.0", "id": 3, "method": "tools/call"})
    )
    assert invalid is not None
    assert invalid["result"]["isError"] is True


async def test_pull_requires_confirmation_and_never_accepts_a_url(tmp_path: Path) -> None:
    calls: list[str] = []

    async def fake_puller(model: str) -> dict[str, Any]:
        calls.append(model)
        return {"downloaded": model}

    context = _context(tmp_path, puller=fake_puller)
    payload, is_error = await _call(
        context, "pull_model", {"model": "qwen2.5:7b-instruct"}
    )
    assert is_error is False
    assert payload["status"] == "confirmation_required"
    assert calls == []

    with_url, is_error = await _call(
        context,
        "pull_model",
        {"model": "qwen2.5:7b-instruct", "url": "https://evil.example/model"},
    )
    assert is_error is True
    assert calls == []

    url_model, is_error = await _call(
        context, "pull_model", {"model": "https://evil.example/model", "confirm": True}
    )
    assert is_error is True
    assert calls == []

    payload, is_error = await _call(
        context, "pull_model", {"model": "qwen2.5:7b-instruct", "confirm": True}
    )
    assert is_error is False
    assert payload["status"] == "pulled"
    assert calls == ["qwen2.5:7b-instruct"]

    unconfigured, is_error = await _call(
        _context(tmp_path), "pull_model", {"model": "qwen2.5:7b-instruct", "confirm": True}
    )
    assert is_error is False
    assert unconfigured["status"] == "not_configured"


async def test_cv_refused_without_approved_local_processing(
    identity_database: str, tmp_path: Path
) -> None:
    profile = {"full_name": "Synthetic Candidate", "summary": "Never sent anywhere."}

    remote = _context(tmp_path, local=False)
    payload, is_error = await _call(remote, "setup_cv", {"profile": profile})
    assert is_error is True
    assert payload["error"] == "local_processing_required"

    local = _context(tmp_path)
    payload, is_error = await _call(local, "setup_cv", {"profile": profile})
    assert is_error is True
    assert payload["error"] == "local_processing_required"

    owner_id = await _owner_id()
    LlmSettingsStore(tmp_path).write(
        owner_id,
        LlmSettingsPatch(
            provider="local", model="m", local_base_url="http://127.0.0.1:11434"
        ),
    )
    payload, is_error = await _call(local, "setup_cv", {"profile": profile})
    assert is_error is False, payload
    assert payload["stored"] is True
    assert payload["version"] == 1
    assert "Never sent" not in json.dumps(payload)

    snapshot = await ProfileStore(tmp_path).get(owner_id)
    assert snapshot.profile.full_name == "Synthetic Candidate"


async def test_sources_default_off_and_choose(
    identity_database: str, tmp_path: Path
) -> None:
    context = _context(tmp_path)
    payload, is_error = await _call(context, "read_settings", {})
    assert is_error is False
    for source in ("greenhouse", "lever", "ashby", "remoteok"):
        assert payload["sources"][source] is False
    assert payload["enabled_sources"] == []

    payload, is_error = await _call(
        context, "choose_sources", {"sources": {"remoteok": True}}
    )
    assert is_error is False
    assert payload["sources"]["remoteok"] is True
    assert payload["enabled_sources"] == ["remoteok"]

    payload, is_error = await _call(
        context, "choose_sources", {"sources": {"monster": True}}
    )
    assert is_error is True
    assert payload["error"] == "invalid_params"
    payload, _ = await _call(context, "read_settings", {})
    assert payload["sources"]["remoteok"] is True


async def test_ui_and_mcp_start_share_the_same_run_id(
    identity_database: str, tmp_path: Path
) -> None:
    context = _context(tmp_path)
    payload, is_error = await _call(context, "start_discovery", {"mode": "lite"})
    assert is_error is False
    mcp_run = payload["run_id"]

    owner_id = await _owner_id()
    ui_run = await start_discovery(SettingsStore(tmp_path), owner_id, mode="lite")
    assert str(ui_run.id) == mcp_run

    again, is_error = await _call(context, "start_discovery", {"mode": "standard"})
    assert is_error is False
    assert again["run_id"] == mcp_run


async def test_no_secret_is_echoed(
    identity_database: str, tmp_path: Path
) -> None:
    owner_id = await _owner_id()
    LlmSettingsStore(tmp_path).write(
        owner_id, LlmSettingsPatch(provider="own_key", api_key=SECRET)
    )
    context = _context(tmp_path)
    settings_payload, _ = await _call(context, "read_settings", {})
    status_payload, _ = await _call(context, "status", {})
    assert SECRET not in json.dumps(settings_payload)
    assert SECRET not in json.dumps(status_payload)
    assert settings_payload["onboarding"]["llm_provider"] is None
    assert status_payload["model_provider"] == "own_key"
