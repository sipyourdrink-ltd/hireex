"""Stateless MCP requests for the one-tool review stdio process only.

The 2026-07-28 discovery and per-request metadata rules are documented at
https://modelcontextprotocol.io/specification/2026-07-28/server/discovery and
https://modelcontextprotocol.io/specification/2026-07-28/basic/versioning.
Legacy clients use the existing handshake. No protocol state crosses requests.
"""

from __future__ import annotations

import json
from typing import Any

from mcp.server import SERVER_VERSION, _error, _response, handle_message, is_error_result
from mcp.tools import REVIEW_TOOL, TOOL_DEFINITIONS, McpContext, ToolError, call_tool

MODERN_VERSION = "2026-07-28"
_VERSION = "io.modelcontextprotocol/protocolVersion"
_CAPS = "io.modelcontextprotocol/clientCapabilities"
_CLIENT = "io.modelcontextprotocol/clientInfo"
_SERVER = "io.modelcontextprotocol/serverInfo"


def _complete(identifier: str | int, **fields: object) -> dict[str, Any]:
    return _response(
        identifier,
        {
            "resultType": "complete",
            "_meta": {_SERVER: {"name": "hireex-review", "version": SERVER_VERSION}},
            **fields,
        },
    )


async def handle_review_stdio(context: McpContext, message: object) -> dict[str, Any] | None:
    """Accept modern discovery or an inline request, without any upgrade of privileges."""
    if context.review_only is not True:
        raise ValueError("a review-only context is required")
    if not isinstance(message, dict):
        return _error(None, -32600, "invalid request")
    method = message.get("method")
    identifier = message.get("id")
    if message.get("jsonrpc") != "2.0" or not isinstance(method, str):
        return _error(None, -32600, "invalid request")
    if "id" not in message and method.startswith("notifications/"):
        return None
    if isinstance(identifier, bool) or not isinstance(identifier, (str, int)):
        return _error(None, -32600, "invalid request")

    params = message.get("params", {})
    if not isinstance(params, dict) or not isinstance(params.get("_meta", {}), dict):
        return _error(identifier, -32602, "invalid params")
    meta = params.get("_meta", {})
    if method != "server/discover" and not {_VERSION, _CAPS, _CLIENT}.intersection(meta):
        return await handle_message(context, message)

    requested = meta.get(_VERSION)
    if not isinstance(requested, str) or not isinstance(meta.get(_CAPS), dict):
        return _error(identifier, -32602, "missing or invalid request metadata")
    if requested != MODERN_VERSION:
        response = _error(identifier, -32022, "Unsupported protocol version")
        response["error"]["data"] = {"supported": [MODERN_VERSION], "requested": requested}
        return response
    if _CLIENT in meta:
        info = meta[_CLIENT]
        if not isinstance(info, dict) or not all(
            isinstance(info.get(key), str) for key in ("name", "version")
        ):
            return _error(identifier, -32602, "invalid client information")

    if method == "server/discover":
        return _complete(identifier, supportedVersions=[MODERN_VERSION], capabilities={"tools": {}})
    if method == "tools/list":
        if "cursor" in params:  # One page only. This server never issues a cursor.
            return _error(identifier, -32602, "invalid cursor")
        return _complete(
            identifier, tools=[t for t in TOOL_DEFINITIONS if t["name"] == REVIEW_TOOL]
        )
    if method != "tools/call":
        # Neither initialize nor ping exists in the per-request protocol.
        return _error(identifier, -32601, "method not found")
    arguments = params.get("arguments", {})
    if params.get("name") != REVIEW_TOOL or not isinstance(arguments, dict):
        return _error(identifier, -32602, "unknown tool or malformed call")

    try:
        payload = await call_tool(context, REVIEW_TOOL, arguments)
        text = json.dumps(payload, ensure_ascii=False, sort_keys=True, allow_nan=False)
    except ToolError as exc:
        return _complete(identifier, **is_error_result({"error": exc.code, "message": exc.message}))
    except Exception:
        return _error(identifier, -32603, "internal error")
    return _complete(
        identifier,
        structuredContent=payload,
        content=[{"type": "text", "text": text}],
        isError=False,
    )
