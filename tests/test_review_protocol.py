"""The local one-tool adapter handles both legacy and per-request MCP over stdio."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread
from typing import Any

import httpx
import pytest
from mcp.client import HireexApiClient
from mcp.review_protocol import handle_review_stdio
from mcp.server import _stdio_message
from mcp.tools import REVIEW_TOOL, McpContext

VERSION = "io.modelcontextprotocol/protocolVersion"
CAPS = "io.modelcontextprotocol/clientCapabilities"
CLIENT = "io.modelcontextprotocol/clientInfo"
MODERN = {VERSION: "2026-07-28", CAPS: {}}


def request(method: str, **params: object) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": "demo", "method": method, "params": {"_meta": MODERN, **params}}


async def send(message: object, context: McpContext | None = None) -> dict[str, Any]:
    reply = await _stdio_message(
        context or McpContext(review_only=True), json.dumps(message).encode(), stdio=True
    )
    assert reply is not None and reply["jsonrpc"] == "2.0"
    return reply


async def test_discovery_and_legacy_are_independent() -> None:
    context = McpContext(review_only=True)
    meta = {**MODERN, CLIENT: {"name": "example", "version": "1.0"}}
    reply = await send(request("server/discover", _meta=meta), context)
    assert reply["id"] == "demo"
    result = reply["result"]
    assert result["resultType"] == "complete"
    assert result["supportedVersions"] == ["2026-07-28"]
    assert result["capabilities"] == {"tools": {}}
    assert result["ttlMs"] == 0 and result["cacheScope"] == "private"
    assert result["_meta"]["io.modelcontextprotocol/serverInfo"]["name"] == "hireex-review"
    legacy = {"jsonrpc": "2.0", "id": 0, "method": "initialize"}
    assert (await send(legacy, context))["result"]["protocolVersion"] == "2024-11-05"
    assert (await send({**legacy, "method": "ping"}, context))["result"] == {}
    assert (
        await handle_review_stdio(
            context, {"jsonrpc": "2.0", "method": "notifications/initialized"}
        )
        is None
    )
    listed = (await send(request("tools/list"), context))["result"]
    assert listed["resultType"] == "complete"
    assert listed["ttlMs"] == 0 and listed["cacheScope"] == "private"
    (tool,) = listed["tools"]
    assert tool["name"] == REVIEW_TOOL
    assert tool["inputSchema"]["additionalProperties"] is False
    assert tool["annotations"]["readOnlyHint"] is True
    old = (await send({**legacy, "method": "tools/list"}, context))["result"]
    assert old == {"tools": [tool]}


async def test_review_adapter_stays_restricted_while_setup_and_http_support_discovery() -> None:
    message = request("server/discover")
    with pytest.raises(ValueError, match="review-only"):
        await handle_review_stdio(McpContext(), message)
    assert (await send(message, McpContext()))["result"]["capabilities"] == {"tools": {}}
    reply = await _stdio_message(McpContext(review_only=True), json.dumps(message).encode())
    assert reply is not None and reply["result"]["capabilities"] == {"tools": {}}
    listing = await _stdio_message(
        McpContext(review_only=True), json.dumps(request("tools/list")).encode()
    )
    assert listing is not None
    assert [tool["name"] for tool in listing["result"]["tools"]] == [REVIEW_TOOL]


@pytest.mark.parametrize("method", ["server/discover", "tools/list", "tools/call"])
async def test_unknown_version_is_recoverable_without_invoking_a_tool(method: str) -> None:
    reply = await send(request(method, _meta={**MODERN, VERSION: "2099-01-01"}, name=REVIEW_TOOL))
    assert reply["error"]["code"] == -32022
    assert reply["error"]["data"] == {"requested": "2099-01-01", "supported": ["2026-07-28"]}


@pytest.mark.parametrize(
    ("message", "code"),
    [
        (request("server/discover", _meta={}), -32602),
        (request("tools/list", _meta={VERSION: "2026-07-28"}), -32602),
        (request("tools/list", _meta={CAPS: {}}), -32602),
        (request("tools/list", _meta={**MODERN, CAPS: []}), -32602),
        (request("tools/list", _meta={**MODERN, CLIENT: {"name": "private"}}), -32602),
        (request("tools/list", cursor="private"), -32602),
        (request("tools/call", name=REVIEW_TOOL, arguments=None), -32602),
        (request("tools/call", name="start_discovery"), -32602),
        (request("tools/call", name="private"), -32602),
        (request("ping"), -32601),
        (request("initialize"), -32601),
        ({**request("tools/call", name=REVIEW_TOOL), "id": False}, -32600),
        ({**request("server/discover"), "id": None}, -32600),
    ],
)
async def test_malformed_calls_and_unknown_methods(message: dict[str, Any], code: int) -> None:
    reply = await send(message)
    assert reply["error"]["code"] == code
    assert "private" not in json.dumps(reply)


async def test_inline_call_needs_no_discovery_and_returns_matching_structured_and_text_data() -> (
    None
):
    seen = []

    def respond(req: httpx.Request) -> httpx.Response:
        seen.append((req.method, req.url.path, req.url.params.get("q")))
        return httpx.Response(200, json={"total": 0, "page": 1, "page_size": 50, "items": []})

    client = HireexApiClient("http://localhost:8080", transport=httpx.MockTransport(respond))
    context = McpContext(review_only=True, client=client)
    try:
        result = (
            await send(request("tools/call", name=REVIEW_TOOL, arguments={"q": "מפתחת"}), context)
        )["result"]
        assert result["resultType"] == "complete" and result["isError"] is False
        assert result["structuredContent"]["scope"] == "stored_open_jobs"
        assert json.loads(result["content"][0]["text"]) == result["structuredContent"]
        blocked = await send(request("tools/call", name="start_discovery"), context)
        assert blocked["error"]["code"] == -32602
        bad = request("tools/call", name=REVIEW_TOOL, arguments={"profile": "private"})
        error = (await send(bad, context))["result"]
        assert error["resultType"] == "complete" and error["isError"] is True
        assert "private" not in json.dumps(error)
        assert seen == [("GET", "/api/jobs", "מפתחת")]
    finally:
        await client.close()


@pytest.mark.parametrize("modern", [False, True], ids=["2024-11-05", "2026-07-28"])
def test_review_only_stdio_subprocess(tmp_path: Path, modern: bool) -> None:
    """Exercise the actual CLI, pipes and HTTP client. Only the app is a fixture."""
    row = {
        "id": "j1",
        "title": "מפתחת תוכנה",
        "company": "Synthetic",
        "url": "https://jobs.example.test/j1?ref=never-export",
        "source": "demo",
        "work_type": "remote",
        "collected_at": "2026-12-01T09:00:00Z",
        "action": "open",
        "archived": False,
        "user_id": "never-export",
        "description": "never-export",
        "profile": {"name": "never-export"},
    }
    body = json.dumps({"page": 1, "page_size": 50, "total": 1, "items": [row]}).encode()
    seen: list[tuple[str, str]] = []

    class App(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            seen.append((self.command, self.path))
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self) -> None:  # noqa: N802
            seen.append((self.command, self.path))
            self.send_error(405)

        def log_message(self, format: str, *args: Any) -> None:
            pass

    def rpc(identifier: int, method: str, **data: Any) -> dict[str, Any]:
        if modern:
            data["_meta"] = MODERN
        return {"jsonrpc": "2.0", "id": identifier, "method": method, "params": data}

    messages = (
        [rpc(1, "server/discover")]
        if modern
        else [
            rpc(
                1,
                "initialize",
                protocolVersion="2024-11-05",
                capabilities={},
                clientInfo={"name": "example", "version": "1"},
            ),
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
        ]
    )
    messages.extend(
        [
            rpc(2, "tools/list"),
            rpc(3, "tools/call", name=REVIEW_TOOL, arguments={"work_type": "remote"}),
            rpc(4, "tools/call", name="start_discovery"),
            rpc(5, "ping"),
        ]
    )
    with HTTPServer(("127.0.0.1", 0), App) as server:
        thread = Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        try:
            process = subprocess.run(
                [sys.executable, "-m", "mcp", "--review-only"],
                input="".join(json.dumps(m) + "\n" for m in messages),
                cwd=tmp_path,
                env={
                    **(
                        {"SYSTEMROOT": os.environ["SYSTEMROOT"]}
                        if "SYSTEMROOT" in os.environ
                        else {}
                    ),
                    "HOME": str(tmp_path),
                    "USERPROFILE": str(tmp_path),
                    "HIREEX_DATA_DIR": str(tmp_path / "data"),
                    "PYTHONPATH": str(Path(__file__).resolve().parents[1]),
                    "PYTHONIOENCODING": "utf-8",
                    "HIREEX_MCP_API_URL": f"http://127.0.0.1:{server.server_port}/api",
                },
                capture_output=True,
                encoding="utf-8",
                check=True,
                timeout=30,
            )
        finally:
            server.shutdown()
            thread.join(timeout=5)

    query = "page=1&page_size=50&action=open&archived=false&sort=adjusted&closed=false"
    assert seen == [("GET", f"/api/jobs?{query}")]
    assert "never-export" not in process.stdout + process.stderr
    replies = [json.loads(line) for line in process.stdout.splitlines()]
    assert [r["id"] for r in replies] == [1, 2, 3, 4, 5]
    hello, listing, call, denied, ping = replies
    assert [t["name"] for t in listing["result"]["tools"]] == [REVIEW_TOOL]
    brief = json.loads(call["result"]["content"][0]["text"])
    assert brief["items"][0]["title"] == row["title"]
    assert brief["items"][0]["url"] == "https://jobs.example.test/j1"
    assert brief["next_action"] == {"kind": "verify_location", "job_id": "j1"}
    if modern:
        assert hello["result"]["supportedVersions"] == ["2026-07-28"]
        assert call["result"]["structuredContent"] == brief
        assert denied["error"]["code"] == -32602 and ping["error"]["code"] == -32601
    else:
        assert hello["result"]["protocolVersion"] == "2024-11-05"
        assert denied["result"]["isError"] and ping["result"] == {}
