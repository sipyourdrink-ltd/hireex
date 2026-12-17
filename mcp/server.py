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

import argparse
import asyncio
import ipaddress
import json
import logging
import os
import signal
import sys
import threading
from collections.abc import Coroutine
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from mcp.protocol import (
    CACHE_FIELDS,
    LEGACY_VERSIONS,
    MODERN_VERSION,
    SERVER_KEY,
    SUPPORTED_VERSIONS,
    http_error,
    metadata_error,
    modern_request,
    protocol_error,
    response_status,
)
from mcp.tools import REVIEW_TOOL, TOOL_DEFINITIONS, McpContext, ToolError, call_tool

from app.config import Settings, load_settings
from app.db import close_database, configure_database
from app.profile_store import ProfileStore
from app.services.discovery import DiscoveryService
from app.settings_store import SettingsStore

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

    visible = (
        [t for t in TOOL_DEFINITIONS if t["name"] == REVIEW_TOOL]
        if context.review_only
        else TOOL_DEFINITIONS
    )
    return await handle_jsonrpc(
        message,
        tools=visible,
        instructions=(
            "For a request to review jobs in this connected local workspace, "
            "find_jobs_to_review summarizes collected roles. Report scope and unknowns. "
            "It does not run a fresh search or establish employer interest."
        ),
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
    instructions: str | None = None,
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
    modern = modern_request(message)
    error_response = protocol_error if modern else _error
    identifier = message.get("id")
    if message.get("jsonrpc") != "2.0" or not isinstance(message.get("method"), str):
        return error_response(identifier, -32600, "invalid request")
    method = message["method"]
    params = message.get("params", {})
    if params is None:
        params = {}
    if not isinstance(params, dict):
        return error_response(identifier, -32602, "params must be an object")

    if identifier is None and method.startswith("notifications/"):
        return None
    if modern:
        invalid = metadata_error(message)
        if invalid is not None:
            return invalid

    def success(result: dict[str, Any]) -> dict[str, Any]:
        if modern:
            result = {
                **result,
                "resultType": "complete",
                "_meta": {SERVER_KEY: {"name": server_name, "version": server_version}},
            }
        return _response(identifier, result)

    if method == "server/discover" and modern:
        return success(
            {
                "supportedVersions": list(SUPPORTED_VERSIONS),
                "capabilities": {"tools": {}},
                **CACHE_FIELDS,
                **({"instructions": instructions} if instructions else {}),
            }
        )
    if method == "initialize" and not modern:
        requested = params.get("protocolVersion")
        return _response(
            identifier,
            {
                "protocolVersion": requested if requested in LEGACY_VERSIONS else protocol_version,
                **({"instructions": instructions} if instructions else {}),
                "capabilities": {"tools": {}},
                "serverInfo": {"name": server_name, "version": server_version},
            },
        )
    if method == "ping" and not modern:
        return _response(identifier, {})
    if method == "tools/list":
        if modern and "cursor" in params:
            return error_response(identifier, -32602, "invalid cursor")
        return success({"tools": tools, **(CACHE_FIELDS if modern else {})})
    if method == "tools/call":
        name = params.get("name")
        arguments = params.get("arguments", {})
        if modern and (
            not isinstance(name, str)
            or name not in {tool["name"] for tool in tools}
            or not isinstance(arguments, dict)
        ):
            return error_response(identifier, -32602, "unknown tool or malformed call")
        try:
            result = await call_tool(name, arguments)
        except ToolError as error:
            return success(is_error_result({"error": error.code, "message": error.message}))
        except Exception:
            return success(is_error_result({"error": "tool_failed"}))
        return success(
            {
                "content": [
                    {
                        "type": "text",
                        "text": json.dumps(result, ensure_ascii=False, sort_keys=True),
                    }
                ],
                **({"structuredContent": result} if modern and isinstance(result, dict) else {}),
                "isError": False,
            },
        )
    return error_response(identifier, -32601, "method not found")


def handle_message_sync(
    context: McpContext, payload: bytes, *, runner: asyncio.Runner | None = None
) -> dict[str, Any] | None:
    """Handle a synchronous call; pass a persistent runner to reuse the client.

    The one-shot form owns and closes its client before closing its loop.
    HTTP and stdio transports retain a single loop for their whole lifetime.
    """

    try:
        message = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return _error(None, -32700, "parse error")
    if runner is not None:
        return runner.run(handle_message(context, message))
    with asyncio.Runner() as owned_runner:
        try:
            return owned_runner.run(handle_message(context, message))
        finally:
            owned_runner.run(_close_client(context))


async def _close_client(context: McpContext) -> None:
    if context.client is not None:
        await context.client.close()


class _HttpLoop:
    """One owning event loop for all HTTP handler threads and client shutdown."""

    def __init__(self, context: McpContext) -> None:
        self.context = context
        self._ready = threading.Event()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread = threading.Thread(target=self._serve, name="hireex-mcp-loop", daemon=True)
        self._thread.start()
        self._ready.wait()

    def _serve(self) -> None:
        with asyncio.Runner() as runner:
            self._loop = runner.get_loop()
            self._ready.set()
            try:
                self._loop.run_forever()
            finally:
                runner.run(_close_client(self.context))

    def run(self, coroutine: Coroutine[Any, Any, Any]) -> Any:
        assert self._loop is not None
        return asyncio.run_coroutine_threadsafe(coroutine, self._loop).result()

    def close(self) -> None:
        if self._thread.is_alive():
            assert self._loop is not None
            self._loop.call_soon_threadsafe(self._loop.stop)
            self._thread.join()


def _handler_for(context: McpContext, loop: _HttpLoop) -> type[BaseHTTPRequestHandler]:
    class _Handler(BaseHTTPRequestHandler):
        def setup(self) -> None:
            super().setup()
            self.connection.settimeout(10)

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
            try:
                message = json.loads(payload.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                if self.headers.get("MCP-Protocol-Version") == MODERN_VERSION:
                    self._send_json(400, protocol_error(None, -32700, "parse error"))
                    return
                message = None
            invalid = http_error(
                message, dict(self.headers.items()), origin=f"http://{self.headers.get('Host', '')}"
            )
            if invalid is not None:
                status, response = invalid
                self._send_json(status, response)
                return
            response = loop.run(_stdio_message(context, payload))
            if response is None:
                self.send_response(HTTPStatus.ACCEPTED)
                self.end_headers()
                return
            self._send_json(response_status(message, response), response)

        def _send_json(self, status: int, response: dict[str, Any]) -> None:
            encoded = json.dumps(response, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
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


class _LoopbackServer(ThreadingHTTPServer):
    def __init__(self, context: McpContext, *, host: str, port: int) -> None:
        self._async_loop = _HttpLoop(context)
        try:
            super().__init__((host, port), _handler_for(context, self._async_loop))
        except BaseException:
            self._async_loop.close()
            raise

    def server_close(self) -> None:
        try:
            # Finish request threads before closing their shared HTTP client.
            super().server_close()
        finally:
            self._async_loop.close()


def create_server(
    context: McpContext, *, host: str = LOOPBACK_BIND, port: int = 0
) -> ThreadingHTTPServer:
    """Create the loopback HTTP server; any non-loopback host is refused."""

    if host not in _ALLOWED_BIND_HOSTS:
        raise ValueError("the MCP server only binds to a loopback address")
    if not 0 <= port <= 65535:
        raise ValueError("port must be between 0 and 65535")
    return _LoopbackServer(context, host=host, port=port)


def run_http(context: McpContext, *, port: int = 8765) -> None:
    server = create_server(context, port=port)
    try:
        server.serve_forever()
    finally:
        server.server_close()


async def _stdio_message(
    context: McpContext, raw: bytes, *, stdio: bool = False
) -> dict[str, Any] | None:
    try:
        message = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return _error(None, -32700, "parse error")
    if stdio and context.review_only:
        from mcp.review_protocol import handle_review_stdio

        return await handle_review_stdio(context, message)
    return await handle_message(context, message)


def _serve_stdio(context: McpContext, runner: asyncio.Runner) -> None:
    for raw in sys.stdin.buffer:
        if not raw.strip():
            continue
        response = runner.run(_stdio_message(context, raw, stdio=True))
        if response is not None:
            sys.stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
            sys.stdout.flush()


def run_stdio(context: McpContext) -> None:
    """Serve until EOF, retaining one event loop for pooled database connections."""

    with asyncio.Runner() as runner:
        try:
            _serve_stdio(context, runner)
        finally:
            runner.run(_close_client(context))


def build_context(settings: Settings) -> McpContext:
    """Use the existing local application stores and discovery service.

    Deployment configuration is operator-supplied, never a tool argument. The
    application owns migrations and execution; starting MCP does not migrate,
    schedule, collect, score, download models, or change source/model settings.
    """

    settings.validate_for_startup()
    if not settings.local_single_user or settings.allow_remote:
        raise ValueError("the MCP server requires local single-user mode")
    if settings.data_dir is None:
        raise ValueError("HIREEX_DATA_DIR must match the local application's data directory")
    store = SettingsStore(settings.data_dir)
    cv_root = os.environ.get("HIREEX_MCP_CV_ROOT")
    return McpContext(
        settings=settings,
        settings_store=store,
        profile_store=ProfileStore(settings.data_dir),
        discovery=DiscoveryService(store),
        cv_allowed_root=Path(cv_root) if cv_root else None,
    )


def _terminate(signum: int, frame: Any) -> None:
    raise KeyboardInterrupt


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Hireex local stdio MCP server")
    parser.parse_args(argv)
    logging.basicConfig(stream=sys.stderr, level=logging.WARNING)
    try:
        context = build_context(load_settings(dict(os.environ)))
    except (ValueError, OSError):
        print(
            "Hireex MCP: invalid local configuration. Set HIREEX_DATA_DIR to the "
            "existing application's directory and use its local database environment. "
            "Authenticated/remote mode is not supported.",
            file=sys.stderr,
        )
        return 2
    previous_term = signal.signal(signal.SIGTERM, _terminate)
    try:
        with asyncio.Runner() as runner:
            # Same restricted runtime role as app.main, never the migration role.
            assert context.settings is not None
            configure_database(context.settings.database_url, runtime_role="hireex_app")
            try:
                _serve_stdio(context, runner)
            finally:
                runner.run(close_database())
    except (KeyboardInterrupt, BrokenPipeError):
        return 0
    except Exception:
        print(
            "Hireex MCP: startup failed. Check the installed dependencies and "
            "local application configuration; no configuration values were logged.",
            file=sys.stderr,
        )
        return 1
    finally:
        signal.signal(signal.SIGTERM, previous_term)
    return 0


__all__ = [
    "LOOPBACK_BIND",
    "MCP_PATH",
    "MCP_PROTOCOL_VERSION",
    "PROTOCOL_VERSION",
    "build_context",
    "create_server",
    "handle_jsonrpc",
    "handle_message",
    "handle_message_sync",
    "is_error_result",
    "is_loopback_address",
    "main",
    "run_http",
    "run_stdio",
]


if __name__ == "__main__":
    raise SystemExit(main())
