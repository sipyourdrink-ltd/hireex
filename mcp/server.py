"""Loopback-only MCP setup server.

Two transports are offered and both are local: a stdio loop for MCP clients that
spawn the process, and a tiny HTTP endpoint bound to ``127.0.0.1``. There is no
remote transport, no TLS listener and no configurable bind address; a non-loopback
bind or a non-loopback HTTP client is refused before any tool runs. Messages are
JSON-RPC 2.0, and tool errors are returned as MCP ``isError`` results instead of
leaking a traceback.

The JSON-RPC protocol handling lives in :func:`handle_jsonrpc` and is shared
with the remote demo server (:mod:`mcp.demo`): both transports speak the same
protocol shape, only the tool definitions and the tool-call dispatch differ.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import sys
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Protocol, runtime_checkable

from mcp.tools import TOOL_DEFINITIONS, McpContext, ToolError, call_tool

PROTOCOL_VERSION = "2024-11-05"
MCP_PROTOCOL_VERSION = PROTOCOL_VERSION
SERVER_NAME = "hireex-setup"
SERVER_VERSION = "0.1.0"
MCP_PATH = "/mcp"
MAX_BODY_BYTES = 1_048_576
LOOPBACK_BIND = "127.0.0.1"
_ALLOWED_BIND_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})


def _response(identifier: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": identifier, "result": result}


def _error(identifier: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": identifier, "error": {"code": code, "message": message}}


def is_loopback_address(host: object) -> bool:
    """Whether a literal address or the name ``localhost`` is loopback-only."""

    if not isinstance(host, str):
        return False
    candidate = host.strip()
    if candidate.startswith("[") and candidate.endswith("]"):
        candidate = candidate[1:-1]
    if candidate == "localhost":
        return True
    try:
        return ipaddress.ip_address(candidate).is_loopback
    except ValueError:
        return False


async def handle_message(context: McpContext, message: object) -> dict[str, Any] | None:
    """Handle one JSON-RPC message; return ``None`` for notifications."""

    async def _local_call(name: Any, arguments: Any) -> Any:
        return await call_tool(context, name, arguments)

    return await handle_jsonrpc(
        message,
        tools=TOOL_DEFINITIONS,
        call_tool=_local_call,
        server_name=SERVER_NAME,
        server_version=SERVER_VERSION,
        protocol_version=PROTOCOL_VERSION,
    )


def is_error_result(payload: dict[str, Any]) -> dict[str, Any]:
    """Wrap a tool error payload as an MCP ``isError`` result."""

    return {
        "content": [
            {
                "type": "text",
                "text": json.dumps(payload, ensure_ascii=False),
            }
        ],
        "isError": True,
    }


@runtime_checkable
class _ToolCaller(Protocol):
    """Dispatch one validated tool call to a result payload."""

    def __call__(self, name: Any, arguments: Any) -> Any: ...


async def handle_jsonrpc(
    message: object,
    *,
    tools: list[dict[str, Any]],
    call_tool: _ToolCaller,
    server_name: str,
    server_version: str,
    protocol_version: str,
) -> dict[str, Any] | None:
    """Serve one JSON-RPC message; return ``None`` for notifications.

    Protocol validation, method dispatch, and error encoding are shared by
    every MCP transport in this package. ``call_tool`` receives the tool name
    and its raw arguments object and must raise :class:`ToolError` for any
    refusal, or return a JSON-serialisable result. Tool definitions are
    returned verbatim for ``tools/list``.
    """

    if not isinstance(message, dict):
        return _error(None, -32600, "invalid request")
    identifier = message.get("id")
    if message.get("jsonrpc") != "2.0" or not isinstance(message.get("method"), str):
        return _error(identifier, -32600, "invalid request")
    method = message["method"]
    params = message.get("params", {})
    if params is None:
        params = {}
    if not isinstance(params, dict):
        return _error(identifier, -32602, "params must be an object")

    if identifier is None and method.startswith("notifications/"):
        return None
    if method == "initialize":
        return _response(
            identifier,
            {
                "protocolVersion": protocol_version,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": server_name, "version": server_version},
            },
        )
    if method == "ping":
        return _response(identifier, {})
    if method == "tools/list":
        return _response(identifier, {"tools": tools})
    if method == "tools/call":
        name = params.get("name")
        arguments = params.get("arguments", {})
        try:
            result = await call_tool(name, arguments)
        except ToolError as error:
            return _response(
                identifier,
                is_error_result({"error": error.code, "message": error.message}),
            )
        except Exception:
            return _response(
                identifier,
                is_error_result({"error": "tool_failed"}),
            )
        return _response(
            identifier,
            {
                "content": [
                    {
                        "type": "text",
                        "text": json.dumps(result, ensure_ascii=False, sort_keys=True),
                    }
                ],
                "isError": False,
            },
        )
    return _error(identifier, -32601, "method not found")


def handle_message_sync(context: McpContext, payload: bytes) -> dict[str, Any] | None:
    try:
        message = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return _error(None, -32700, "parse error")
    return asyncio.run(handle_message(context, message))


def _handler_for(context: McpContext) -> type[BaseHTTPRequestHandler]:
    class _Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802 - http.server contract
            if self.path != MCP_PATH:
                self.send_error(HTTPStatus.NOT_FOUND)
                return
            if not is_loopback_address(self.client_address[0]):
                self.send_error(HTTPStatus.FORBIDDEN)
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                self.send_error(HTTPStatus.BAD_REQUEST)
                return
            if length <= 0 or length > MAX_BODY_BYTES:
                self.send_error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
                return
            payload = self.rfile.read(length)
            response = handle_message_sync(context, payload)
            if response is None:
                self.send_response(HTTPStatus.NO_CONTENT)
                self.end_headers()
                return
            encoded = json.dumps(response, ensure_ascii=False).encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def do_GET(self) -> None:  # noqa: N802 - http.server contract
            self.send_error(HTTPStatus.METHOD_NOT_ALLOWED)

        def log_message(self, format: str, *args: Any) -> None:
            return None

    return _Handler


def create_server(
    context: McpContext, *, host: str = LOOPBACK_BIND, port: int = 0
) -> ThreadingHTTPServer:
    """Create the loopback HTTP server; any non-loopback host is refused."""

    if host not in _ALLOWED_BIND_HOSTS:
        raise ValueError("the MCP server only binds to a loopback address")
    if not 0 <= port <= 65535:
        raise ValueError("port must be between 0 and 65535")
    server = ThreadingHTTPServer((host, port), _handler_for(context))
    server.daemon_threads = True
    return server


def run_http(context: McpContext, *, port: int = 8765) -> None:
    server = create_server(context, port=port)
    try:
        server.serve_forever()
    finally:
        server.server_close()


def run_stdio(context: McpContext) -> None:
    """Serve newline-delimited JSON-RPC on stdin/stdout until EOF."""

    for raw in sys.stdin.buffer:
        if not raw.strip():
            continue
        response = handle_message_sync(context, raw)
        if response is not None:
            sys.stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
            sys.stdout.flush()


__all__ = [
    "LOOPBACK_BIND",
    "MCP_PATH",
    "MCP_PROTOCOL_VERSION",
    "PROTOCOL_VERSION",
    "create_server",
    "handle_jsonrpc",
    "handle_message",
    "handle_message_sync",
    "is_error_result",
    "is_loopback_address",
    "run_http",
    "run_stdio",
]
