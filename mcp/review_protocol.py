"""Stateless MCP requests for the one-tool review transports.

The 2026-07-28 discovery and per-request metadata rules are documented at
https://modelcontextprotocol.io/specification/2026-07-28/server/discover and
https://modelcontextprotocol.io/specification/2026-07-28/basic/versioning.
Legacy clients use the existing handshake. No protocol state crosses requests.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from typing import Any

from mcp.protocol import CACHE_FIELDS
from mcp.server import SERVER_VERSION, _response, handle_message, is_error_result
from mcp.tools import REVIEW_TOOL, TOOL_DEFINITIONS, McpContext, ToolError, call_tool

MODERN_VERSION = "2026-07-28"
_VERSION = "io.modelcontextprotocol/protocolVersion"
_CAPS = "io.modelcontextprotocol/clientCapabilities"
_CLIENT = "io.modelcontextprotocol/clientInfo"
_SERVER = "io.modelcontextprotocol/serverInfo"


def review_error(identifier: object, code: int, message: str) -> dict[str, Any]:
    """MCP 2026-07-28 omits an unreadable request ID and never uses JSON null."""
    reply: dict[str, Any] = {"jsonrpc": "2.0", "error": {"code": code, "message": message}}
    if isinstance(identifier, (str, int)) and not isinstance(identifier, bool):
        reply["id"] = identifier
    return reply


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

    async def review(arguments: dict[str, Any]) -> dict[str, Any]:
        return await call_tool(context, REVIEW_TOOL, arguments)

    return await handle_review_request(message, review=review, legacy_context=context)


async def handle_review_request(
    message: object,
    *,
    review: Callable[[dict[str, Any]], Awaitable[dict[str, Any]]],
    legacy_context: McpContext | None = None,
) -> dict[str, Any] | None:
    """Only stdio supplies a local context. Modern HTTP cannot fall back to setup."""
    if legacy_context is not None and legacy_context.review_only is not True:
        raise ValueError("a review-only context is required")
    if not isinstance(message, dict):
        return review_error(None, -32600, "invalid request")
    method = message.get("method")
    identifier = message.get("id")
    if message.get("jsonrpc") != "2.0" or not isinstance(method, str):
        return review_error(identifier, -32600, "invalid request")
    if "id" not in message and method.startswith("notifications/"):
        return None
    if isinstance(identifier, bool) or not isinstance(identifier, (str, int)):
        return review_error(None, -32600, "invalid request")

    params = message.get("params", {})
    if not isinstance(params, dict) or not isinstance(params.get("_meta", {}), dict):
        return review_error(identifier, -32602, "invalid params")
    meta = params.get("_meta", {})
    if (
        legacy_context is not None
        and method != "server/discover"
        and not {_VERSION, _CAPS, _CLIENT}.intersection(meta)
    ):
        return await handle_message(legacy_context, message)

    requested = meta.get(_VERSION)
    if not isinstance(requested, str) or not isinstance(meta.get(_CAPS), dict):
        return review_error(identifier, -32602, "missing or invalid request metadata")
    if requested != MODERN_VERSION:
        response = review_error(identifier, -32022, "Unsupported protocol version")
        response["error"]["data"] = {"supported": [MODERN_VERSION], "requested": requested}
        return response
    if _CLIENT in meta:
        info = meta[_CLIENT]
        if not isinstance(info, dict) or not all(
            isinstance(info.get(key), str) for key in ("name", "version")
        ):
            return review_error(identifier, -32602, "invalid client information")

    if method == "server/discover":
        return _complete(
            identifier,
            supportedVersions=[MODERN_VERSION],
            capabilities={"tools": {}},
            **CACHE_FIELDS,
        )
    if method == "tools/list":
        if "cursor" in params:  # One page only. This server never issues a cursor.
            return review_error(identifier, -32602, "invalid cursor")
        return _complete(
            identifier,
            tools=[t for t in TOOL_DEFINITIONS if t["name"] == REVIEW_TOOL],
            **CACHE_FIELDS,
        )
    if method != "tools/call":
        # Neither initialize nor ping exists in the per-request protocol.
        return review_error(identifier, -32601, "method not found")
    arguments = params.get("arguments", {})
    if params.get("name") != REVIEW_TOOL or not isinstance(arguments, dict):
        return review_error(identifier, -32602, "unknown tool or malformed call")

    try:
        payload = await review(arguments)
        text = json.dumps(payload, ensure_ascii=False, sort_keys=True, allow_nan=False)
    except ToolError as exc:
        return _complete(identifier, **is_error_result({"error": exc.code, "message": exc.message}))
    except Exception:
        return review_error(identifier, -32603, "internal error")
    return _complete(
        identifier,
        structuredContent=payload,
        content=[{"type": "text", "text": text}],
        isError=False,
    )
