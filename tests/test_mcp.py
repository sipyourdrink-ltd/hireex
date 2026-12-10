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
from plugins.hireex.tests.support import FixtureRegistry, document, fixture_scores, score

from app.config import Settings
from app.db import close_database, configure_database, session_scope
from app.profile_store import ProfileStore
from app.services.discovery import DiscoveryService, start_discovery
from app.settings_store import SettingsPatch, SettingsStore
from app.tables.identity import User, get_or_create_owner
from app.tables.jobs import UserJobStateRow
from domain.llm import LlmSettingsPatch, LlmSettingsStore
from domain.sources.registry import AdapterEntry, register_adapter, unregister_adapter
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
    "find_jobs_to_review",
    "read_shortlist",
    "read_history",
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


async def test_registered_source_direct_read_choose_and_status(
    identity_database: str, tmp_path: Path
) -> None:
    name = "mcp_direct_fixture"
    register_adapter(AdapterEntry(name=name, label="Synthetic MCP source", factory=lambda _: None))
    context = _context(tmp_path)
    try:
        initial, failed = await _call(context, "read_settings", {})
        assert not failed and initial["sources"][name] is False
        selected, failed = await _call(context, "choose_sources", {"sources": {name: True}})
        assert not failed and selected["enabled_sources"] == [name]
        status, failed = await _call(context, "status", {})
        assert not failed and status["enabled_sources"] == [name]
        read, failed = await _call(context, "read_settings", {})
        assert not failed and read["sources"][name] is True
        disabled, failed = await _call(context, "choose_sources", {"sources": {name: False}})
        assert not failed and disabled["enabled_sources"] == []
    finally:
        unregister_adapter(name)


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



@pytest.mark.parametrize("tool", ["read_shortlist", "read_history"])
@pytest.mark.parametrize(
    "arguments",
    [
        {"user_id": "00000000-0000-0000-0000-000000000001"},
        {"path": "/tmp/foreign-profile"},
        {"url": "https://example.invalid"},
        {"credential": "synthetic-value"},
        {"page": 0},
        {"page": 10001},
        {"page_size": 51},
        {"page_size": True},
        {"page": "1"},
    ],
)
async def test_read_results_reject_unbounded_or_foreign_arguments(
    tmp_path: Path, tool: str, arguments: dict[str, Any]
) -> None:
    payload, is_error = await _call(_context(tmp_path), tool, arguments)
    assert is_error is True
    assert payload["error"] == "invalid_params"
    assert "synthetic-value" not in json.dumps(payload)


@pytest.mark.parametrize("tool", ["read_shortlist", "read_history"])
async def test_read_results_keep_local_mode_and_safe_unavailable_state(
    tmp_path: Path, tool: str
) -> None:
    denied, failed = await _call(_context(tmp_path, local=False), tool, {})
    assert failed and denied["error"] == "local_mode_required"
    missing, failed = await _call(_context(tmp_path), tool, {})
    assert failed and missing["error"] == "results_unavailable"


async def test_profile_discovery_persistence_shortlist_and_owner_isolation(
    identity_database: str, tmp_path: Path
) -> None:
    owner_id = await _owner_id()
    async with session_scope() as session:
        other = User()
        session.add(other)
        await session.flush()
        other_id = other.id

    # The test setup may migrate, but all application work uses its real runtime role.
    await close_database()
    configure_database(identity_database, runtime_role="hireex_app")
    context = _context(tmp_path)
    registry = FixtureRegistry()
    context.discovery = DiscoveryService(
        context.settings_store, registry_factory=lambda _maximum: registry
    )
    LlmSettingsStore(tmp_path).write(
        owner_id,
        LlmSettingsPatch(
            provider="local", model="fixture-local", local_base_url="http://127.0.0.1:11434"
        ),
    )
    empty, failed = await _call(context, "read_shortlist", {})
    assert not failed and empty["state"] == "empty" and empty["total"] == 0
    history, failed = await _call(context, "read_history", {})
    assert not failed and history["state"] == "empty"

    stored, failed = await _call(context, "setup_cv", {"profile": document()["profile"]})
    assert not failed and stored == {"ok": True, "version": 1, "stored": True}
    assert (await context.profile_store.get(owner_id)).profile.full_name == "Synthetic Candidate"
    chosen, failed = await _call(context, "choose_sources", {"sources": {"remoteok": True}})
    assert not failed and chosen["enabled_sources"] == ["remoteok"]
    queued, failed = await _call(context, "start_discovery", {})
    assert not failed and queued["status"] == "queued"
    again, failed = await _call(context, "start_discovery", {})
    assert not failed and again["run_id"] == queued["run_id"]
    assert registry.requests == []  # The MCP start preserves queue-only semantics.

    foreign_run = await context.discovery.start(other_id, mode="lite")
    outcome = await context.discovery.execute(owner_id, UUID(queued["run_id"]))
    assert outcome.executed and outcome.run.status == "completed"
    assert outcome.accepted == 4 and len(outcome.posting_ids) == 4
    assert len(registry.requests) == 1
    ids = await fixture_scores(owner_id)
    await score(other_id, ids["hx02-unscored"], 100)
    async with session_scope(user_id=other_id) as session:
        session.add(
            UserJobStateRow(
                user_id=other_id, posting_id=ids["hx02-platform"],
                action="rejected", archived=True,
            )
        )
    await context.settings_store.update(
        owner_id, SettingsPatch(blocked_companies=["Blocked Fixture"])
    )
    first, failed = await _call(context, "read_shortlist", {"page_size": 2})
    assert not failed, first
    assert first["total"] == 3 and first["has_next"] and first["next_page"] == 2
    assert [item["company"] for item in first["items"]] == [
        "Example Platform", "Example Agents"
    ]
    assert [item["score"] for item in first["items"]] == [87.5, 71.25]
    assert first["items"][0]["action"] == "open"  # Other owner's pivot is invisible.
    second, failed = await _call(context, "read_shortlist", {"page": 2, "page_size": 2})
    assert not failed and second["next_page"] is None and not second["has_next"]
    assert second["items"][0]["company"] == "Example Backend"
    assert second["items"][0]["score"] is None  # Other owner's score is invisible.
    assert second["items"][0]["raw_score"] is None
    brief, failed = await _call(context, "find_jobs_to_review", {})
    assert not failed, brief
    assert brief["examined"] == brief["total"] == 3
    assert [item["id"] for item in brief["items"]] == [
        item["id"] for item in first["items"] + second["items"]
    ]
    assert [item["score"] for item in brief["items"]] == [87.5, 71.25, None]
    repeat, _ = await _call(context, "read_shortlist", {"page_size": 2})
    assert repeat == first
    absent, failed = await _call(context, "read_shortlist", {"page": 3, "page_size": 2})
    assert not failed and absent["state"] == "empty" and absent["total"] == 3

    history, failed = await _call(context, "read_history", {"page_size": 1})
    assert not failed and history["total"] == 1
    assert history["items"][0]["id"] == queued["run_id"]
    assert history["items"][0]["status"] == "completed"
    serialized = json.dumps([first, second, history])
    assert str(foreign_run.id) not in serialized and str(other_id) not in serialized
    assert "Synthetic Candidate" not in serialized
    assert "description" not in first["items"][0] and "user_id" not in history["items"][0]
    assert await context.discovery.get_run(owner_id, foreign_run.id) is None
