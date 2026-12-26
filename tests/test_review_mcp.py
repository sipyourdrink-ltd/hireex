"""Decision path from a connected assistant; no live model or external API."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import httpx
import mcp.__main__ as main
import pytest
from mcp.client import HireexApiClient
from mcp.server import handle_message
from mcp.tools import TOOL_DEFINITIONS, McpContext, ToolError, call_tool

NAME = "find_jobs_to_review"


async def _rpc(ctx: McpContext, method: str, **params: Any) -> dict[str, Any]:
    response = await handle_message(
        ctx, {"jsonrpc": "2.0", "method": method, "id": 8, "params": params}
    )
    assert response and response["id"] == 8 and "error" not in response
    return response["result"]


async def test_review_only_does_not_advertise_or_dispatch_other_tools() -> None:
    ctx = McpContext(review_only=True)
    assert NAME in (await _rpc(ctx, "initialize"))["instructions"]
    listing = (await _rpc(ctx, "tools/list"))["tools"]
    assert [tool["name"] for tool in listing] == [NAME]
    hints = listing[0]["annotations"]
    assert hints["readOnlyHint"] and not hints["openWorldHint"]
    assert not hints["destructiveHint"] and hints["idempotentHint"]
    assert not listing[0]["inputSchema"]["additionalProperties"]
    for tool in TOOL_DEFINITIONS:
        if tool["name"] == NAME:
            continue
        result = await _rpc(ctx, "tools/call", name=tool["name"], arguments={})
        assert result["isError"]
        assert json.loads(result["content"][0]["text"])["error"] == "unknown_tool"
    assert len((await _rpc(McpContext(), "tools/list"))["tools"]) == len(TOOL_DEFINITIONS)


def test_review_cli_keeps_default_setup_separate(monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = McpContext()
    calls: list[bool] = []
    monkeypatch.setattr(main, "_context", lambda: ctx)
    monkeypatch.setattr("mcp.server.run_stdio", lambda c: calls.append(c.review_only))
    for args in (["--review-only"], []):
        monkeypatch.setattr(sys, "argv", ["hireex-mcp", *args])
        assert main.run() == 0
    assert calls == [True, False]


@pytest.mark.parametrize(
    ("platform", "missing", "expect_hint"),
    [("win32", "fcntl", True), ("win32", "other", False), ("linux", "fcntl", False)],
)
def test_cli_import_failure(platform: str, missing: str, expect_hint: bool) -> None:
    # Switch platform only at the failing import. Otherwise asyncio itself
    # tries to load Windows-only dependencies on POSIX before Hireex starts.
    script = """
import builtins
import sys

platform, missing = sys.argv[1:]
sys.argv[1:] = ["--review-only"]
original = builtins.__import__

def simulate(name, globals=None, *args, **kwargs):
    if name == "fcntl" and globals and globals.get("__name__") == "domain.llm":
        sys.platform = platform
        raise ModuleNotFoundError(f"No module named '{missing}'", name=missing)
    return original(name, globals, *args, **kwargs)

builtins.__import__ = simulate
from mcp.__main__ import run
raise SystemExit(run())
"""
    result = subprocess.run(
        [sys.executable, "-c", script, platform, missing],
        cwd=Path(__file__).resolve().parents[1],
        input='{"jsonrpc":"2.0","id":1,"method":"initialize"}\n',
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode != 0
    assert result.stdout == ""
    if expect_hint:
        assert "Traceback" not in result.stderr
        for hint in ("fcntl", "WSL 2", "container", "docs/agent-setup.md"):
            assert hint in result.stderr
    else:
        assert f"ModuleNotFoundError: No module named '{missing}'" in result.stderr
        assert "WSL 2" not in result.stderr


@pytest.mark.parametrize(
    "args",
    [
        {"user_id": 1},
        {"page": 2},
        {"page_size": 500},
        {"work_type": "any"},
        {"cv": "private"},
        {"q": "x" * 201},
        {"q": 2},
        {"company": 2},
        {"company": " "},
        {"company": "A\nB"},
        {"company": "x" * 201},
        {"send": True},
        {"run_id": "R"},
    ],
)
async def test_strict_inputs_before_read(args: dict[str, object]) -> None:
    with pytest.raises(ToolError) as raised:
        await call_tool(McpContext(), NAME, args)
    assert raised.value.code == "invalid_params"


async def test_only_one_bounded_get_and_no_private_fields() -> None:
    requests: list[httpx.Request] = []

    def serve(req: httpx.Request) -> httpx.Response:
        requests.append(req)
        row = {
            "title": "Platform",
            "source": "greenhouse",
            "company": "Example",
            "attribution": "Greenhouse board Example",
            "archived": False,
            "action": "open",
            "profile": "never-expose",
            "description": "never-expose",
            "raw_score": 65,
            "score": None,
            "collected_at": "2026-10-02T09:00:00Z",
            "url": "https://example.org/?token=never-expose",
        }
        rows = [
            {**row, "id": str(i), "work_type": mode}
            for i, mode in enumerate(["onsite", None, "remote"])
        ]
        rows[1].update(
            source="airtable",
            attribution="Airtable shared view never-expose",
            url="https://example.org/?id=never-expose",
        )
        return httpx.Response(
            200,
            json={
                "total": 3,
                "page_size": 50,
                "page": 1,
                "items": rows,
                "notes": "never-expose",
            },
        )

    cli = HireexApiClient("http://127.0.0.1:8080/api", transport=httpx.MockTransport(serve))
    try:
        result = await _rpc(
            McpContext(client=cli, review_only=True),
            "tools/call",
            name=NAME,
            arguments={"work_type": "remote", "q": "Platform"},
        )
    finally:
        await cli.close()
    assert len(requests) == 1
    req = requests[0]
    assert req.method == "GET" and req.url.path == "/api/jobs"
    assert dict(req.url.params) == {
        "action": "open",
        "archived": "false",
        "closed": "false",
        "page": "1",
        "page_size": "50",
        "sort": "adjusted",
        "q": "Platform",
    }
    assert not result["isError"] and "never-expose" not in json.dumps(result)
    data = json.loads(result["content"][0]["text"])
    assert data["scope"] == "stored_open_jobs"
    assert data["excluded"] == data["uncertain"] == 1
    assert [x["id"] for x in data["items"]] == ["2", "1"]
    assert [x["attribution"] for x in data["items"]] == [
        "Greenhouse board Example", "Airtable shared view"
    ]
    assert data["next_action"] == {"kind": "verify_location", "job_id": "2"}
    assert data["items"][0]["score"] is None and data["items"][0]["url"] is None


@pytest.mark.parametrize(
    ("total", "top_score", "sorts"),
    [(80, None, ["adjusted", "posted"]), (80, 71, ["adjusted"]), (50, None, ["adjusted"])],
)
async def test_unscored_collections_are_read_newest_first(
    total: int, top_score: int | None, sorts: list[str]
) -> None:
    seen: list[str] = []

    def serve(req: httpx.Request) -> httpx.Response:
        seen.append(req.url.params["sort"])
        assert req.url.params["closed"] == "false"
        rows = [
            {
                "id": f"{seen[-1]}-{i}", "title": "Role", "company": "Example",
                "source": "greenhouse", "action": "open", "archived": False,
                "score": top_score if i == 0 else None,
                "collected_at": "2026-10-02T09:00:00Z",
            }
            for i in range(50)
        ]
        return httpx.Response(
            200, json={"total": total, "page_size": 50, "page": 1, "items": rows}
        )

    cli = HireexApiClient("http://127.0.0.1:8080/api", transport=httpx.MockTransport(serve))
    try:
        result = await _rpc(
            McpContext(client=cli, review_only=True), "tools/call", name=NAME, arguments={}
        )
    finally:
        await cli.close()
    assert seen == sorts
    data = json.loads(result["content"][0]["text"])
    assert data["items"][0]["id"] == f"{sorts[-1]}-0"


async def test_invalid_job_is_an_error_not_a_successful_empty_result() -> None:
    def serve(req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "total": 1,
                "page": 1,
                "page_size": 50,
                "items": [{"title": "private"}],
            },
        )

    cli = HireexApiClient("http://127.0.0.1:8080/api", transport=httpx.MockTransport(serve))
    try:
        result = await _rpc(McpContext(client=cli), "tools/call", name=NAME, arguments={})
        assert result["isError"] and "private" not in json.dumps(result)
        assert json.loads(result["content"][0]["text"])["error"] == "results_unavailable"
    finally:
        await cli.close()


async def test_older_app_ignoring_closed_filter_cannot_recommend_a_closed_job() -> None:
    def serve(req: httpx.Request) -> httpx.Response:
        assert req.url.params["closed"] == "false"
        row = {
            "id": "expired", "title": "Engineer", "company": "Example", "source": "greenhouse",
            "action": "open", "archived": False, "closed": True, "score": 99,
            "collected_at": "2026-10-02T09:00:00Z",
        }
        return httpx.Response(200, json={"total": 1, "page_size": 50, "page": 1, "items": [row]})

    cli = HireexApiClient("http://127.0.0.1:8080/api", transport=httpx.MockTransport(serve))
    try:
        with pytest.raises(ToolError) as caught:
            await call_tool(McpContext(client=cli), NAME, {})
        assert caught.value.code == "results_unavailable"
    finally:
        await cli.close()


async def test_large_loopback_response_is_a_safe_actionable_error() -> None:
    from mcp.client import MAX_RESPONSE_BYTES

    def serve(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"private": "X" * MAX_RESPONSE_BYTES})

    cli = HireexApiClient("http://127.0.0.1:8080/api", transport=httpx.MockTransport(serve))
    try:
        response = await _rpc(McpContext(client=cli), "tools/call", name=NAME, arguments={})
        body = json.loads(response["content"][0]["text"])
        assert response["isError"] and body["error"] == "results_unavailable"
        assert "narrow" in body["message"] and "private" not in body["message"]
    finally:
        await cli.close()


async def test_older_app_ignoring_exact_filter_never_returns_unrelated_rows() -> None:
    requests: list[httpx.Request] = []

    def serve(req: httpx.Request) -> httpx.Response:
        requests.append(req)
        row = {
            "id": "old", "title": "Atlas", "company": "Unrelated Co", "source": "greenhouse",
            "action": "open", "archived": False, "collected_at": "2026-10-02T09:00:00Z",
        }
        return httpx.Response(200, json={"total": 1, "page_size": 50, "page": 1, "items": [row]})

    cli = HireexApiClient("http://127.0.0.1:8080/api", transport=httpx.MockTransport(serve))
    try:
        result = await _rpc(
            McpContext(client=cli, review_only=True), "tools/call",
            name=NAME, arguments={"company": "Atlas"},
        )
    finally:
        await cli.close()
    assert len(requests) == 1
    assert requests[0].url.params["company_exact"] == "Atlas"
    assert "q" not in requests[0].url.params
    assert result["isError"] and "Unrelated Co" not in json.dumps(result)
    assert json.loads(result["content"][0]["text"])["error"] == "results_unavailable"
