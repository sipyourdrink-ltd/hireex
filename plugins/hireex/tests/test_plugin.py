"""Real stdio launcher checks, independent of an installed Claude client."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import signal
import sys
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from plugins.hireex.tests.support import FixtureRegistry, document, fixture_scores

from app.db import session_scope
from app.services.discovery import DiscoveryService
from app.settings_store import SettingsPatch, SettingsStore
from app.tables.identity import get_or_create_owner
from domain.llm import LlmSettingsPatch, LlmSettingsStore
from test_identity_db import identity_database as identity_database
from test_identity_db import postgres_database as postgres_database

ROOT = Path(__file__).resolve().parents[3]
PLUGIN = ROOT / "plugins/hireex"
LAUNCHER = PLUGIN / "scripts/launch.py"


def _env(data_dir: Path, database_url: str | None = None) -> dict[str, str]:
    # Only the disposable test DSN enters the child, never ambient provider keys.
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(data_dir),
        "LANG": "C.UTF-8",
        "HIREEX_APP_ROOT": str(ROOT),
        "HIREEX_DATA_DIR": str(data_dir / "users"),
    }
    if database_url is not None:
        env["HIREEX_DATABASE_URL"] = database_url
    return env


async def _start(
    data_dir: Path, database_url: str, *, launcher: Path = LAUNCHER
) -> asyncio.subprocess.Process:
    return await asyncio.create_subprocess_exec(
        sys.executable, str(launcher),
        cwd=data_dir, env=_env(data_dir, database_url),
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )


async def _request(
    process: asyncio.subprocess.Process, method: str, params: dict[str, Any] | None = None
) -> dict[str, Any]:
    assert process.stdin is not None and process.stdout is not None
    process.stdin.write(
        (json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}})
         + "\n").encode()
    )
    await process.stdin.drain()
    line = await asyncio.wait_for(process.stdout.readline(), 15)
    assert line, "launcher exited before a JSON-RPC response"
    answer = json.loads(line)
    assert answer["jsonrpc"] == "2.0" and answer["id"] == 1
    return answer["result"]


async def _call(
    process: asyncio.subprocess.Process, name: str, args: dict[str, Any] | None = None
) -> dict[str, Any]:
    result = await _request(process, "tools/call", {"name": name, "arguments": args or {}})
    assert not result["isError"], result
    return json.loads(result["content"][0]["text"])


async def _stop(process: asyncio.subprocess.Process, *, sig: int | None = None) -> None:
    if sig is None:
        assert process.stdin is not None
        process.stdin.close()
    else:
        process.send_signal(sig)
    await asyncio.wait_for(process.wait(), 10)
    assert process.returncode == 0
    assert process.stdout is not None and process.stderr is not None
    assert await process.stdout.read() == b""
    assert await process.stderr.read() == b""


async def test_cached_plugin_real_stdio_workflow_and_restart(
    identity_database: str, tmp_path: Path
) -> None:
    cached = tmp_path / "plugin cache" / "hireex 0.1.1"
    shutil.copytree(PLUGIN, cached, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    data_dir = tmp_path / "isolated data"
    data_dir.mkdir()
    store = SettingsStore(data_dir / "users")
    registry = FixtureRegistry()
    engine = DiscoveryService(store, registry_factory=lambda _maximum: registry)
    process = await _start(data_dir, identity_database, launcher=cached / "scripts/launch.py")
    try:
        init = await _request(process, "initialize", {
            "protocolVersion": "2024-11-05", "capabilities": {},
            "clientInfo": {"name": "hireex-synthetic-test", "version": "1"},
        })
        assert init["serverInfo"]["name"] == "hireex-setup"
        assert process.stdin is not None
        process.stdin.write(b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
        await process.stdin.drain()
        listed = await _request(process, "tools/list")
        tool_names = [tool["name"] for tool in listed["tools"]]
        assert len(tool_names) == len(set(tool_names))
        assert set(tool_names) == {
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
            "check_job",
        }
        example = json.loads((ROOT / "docs/examples/job-check.json").read_text())
        checked = await _call(process, "check_job", example)
        assert checked["canonical_url"] == example["canonical_url"]
        assert len(checked["sources"]) == 9
        assert (await _call(process, "status"))["database"] == "ok"
        assert (await _call(process, "read_settings"))["enabled_sources"] == []
        assert (await _call(process, "read_shortlist"))["state"] == "empty"
        async with session_scope() as session:
            owner_id = (await get_or_create_owner(session)).id
        LlmSettingsStore(store.data_dir).write(
            owner_id, LlmSettingsPatch(
                provider="local", model="fixture-local",
                local_base_url="http://127.0.0.1:11434",
            )
        )
        assert (await _call(process, "setup_cv", {"profile": document()["profile"]}))["stored"]
        await _call(process, "choose_sources", {"sources": {"remoteok": True}})
        run = await _call(process, "start_discovery")
        assert run["status"] == "queued"
        assert registry.requests == []
        assert (await _call(process, "read_history"))["items"][0]["status"] == "queued"
        outcome = await engine.execute(owner_id, UUID(run["run_id"]))
        assert outcome.executed and outcome.accepted == 4
        await fixture_scores(owner_id)
        await store.update(owner_id, SettingsPatch(blocked_companies=["Blocked Fixture"]))
        result = await _call(process, "read_shortlist", {"page_size": 2})
        assert [item["score"] for item in result["items"]] == [87.5, 71.25]
        assert result["total"] == 3 and result["next_page"] == 2
        brief = await _call(process, "find_jobs_to_review", {"work_type": "remote"})
        assert brief["examined"] == 3
        assert brief["next_action"] == {
            "kind": "verify_location", "job_id": result["items"][0]["id"],
        }
        assert (await _call(process, "read_history"))["items"][0]["status"] == "completed"
        await _stop(process)
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
    # New process uses the same real data and has no dependency on its cwd.
    restarted = await _start(data_dir, identity_database, launcher=cached / "scripts/launch.py")
    try:
        await _request(restarted, "initialize")
        assert (await _call(restarted, "read_shortlist", {"page_size": 2})) == result
        assert (await _call(restarted, "find_jobs_to_review", {"work_type": "remote"})) == brief
        assert (await _call(restarted, "status"))["latest_run"]["run_id"] == run["run_id"]
        await _stop(restarted, sig=signal.SIGTERM)
    finally:
        if restarted.returncode is None:
            restarted.kill()
            await restarted.wait()


@pytest.mark.parametrize("problem", ["root", "data_dir", "remote", "environment", "dependencies"])
async def test_launcher_reports_missing_prerequisites_without_stdout(
    tmp_path: Path, problem: str
) -> None:
    env = _env(tmp_path)
    if problem == "root":
        env.pop("HIREEX_APP_ROOT")
    elif problem == "data_dir":
        env.pop("HIREEX_DATA_DIR")
    elif problem == "remote":
        env["HIREEX_LOCAL_SINGLE_USER"] = "false"
        env["HIREEX_JWT_SECRET"] = "synthetic-configuration-never-printed"
    else:
        fake = tmp_path / "incomplete install"
        for relative in ("app/config.py", "mcp/server.py", "mcp/tools.py", "pyproject.toml"):
            target = fake / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("")
        env["HIREEX_APP_ROOT"] = str(fake)
        if problem == "dependencies":
            (fake / "mcp/server.py").write_text("raise ImportError('synthetic missing dependency')")
            binary = fake / ".venv/bin/python"
            binary.parent.mkdir(parents=True)
            binary.symlink_to(sys.executable)
    process = await asyncio.create_subprocess_exec(
        sys.executable, str(LAUNCHER), cwd=tmp_path, env=env,
        stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    out, err = await asyncio.wait_for(process.communicate(), 15)
    assert process.returncode == 2
    assert out == b""
    assert err.startswith(b"Hireex MCP: ")
    assert b"Traceback" not in err and b"synthetic-configuration-never-printed" not in err


def test_package_paths_and_transport_contract() -> None:
    manifest = json.loads((PLUGIN / ".claude-plugin/plugin.json").read_text())
    config = json.loads((PLUGIN / ".mcp.json").read_text())
    assert manifest["name"] == "hireex" and manifest["version"] == "0.1.1"
    transport = config["mcpServers"]["hireex"]
    assert transport == {
        "type": "stdio", "command": "python3",
        "args": ["$" "{CLAUDE_PLUGIN_ROOT}/scripts/launch.py"],
    }
    assert (PLUGIN / "skills/job-search/SKILL.md").is_file()
    assert not (PLUGIN / "bin").exists()
