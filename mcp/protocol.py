"""Shared MCP 2026-07-28 metadata and HTTP framing, without tool dispatch.

Legacy initialization remains supported by each adapter. Protocol selection
never changes the adapter's tool set, owner, consent checks or bind address.
"""

from __future__ import annotations

import base64
import re
from collections.abc import Mapping
from typing import Any

MODERN_VERSION = "2026-07-28"
LEGACY_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
SUPPORTED_VERSIONS = (MODERN_VERSION, *LEGACY_VERSIONS)
VERSION_KEY = "io.modelcontextprotocol/protocolVersion"
CAPABILITIES_KEY = "io.modelcontextprotocol/clientCapabilities"
CLIENT_KEY = "io.modelcontextprotocol/clientInfo"
SERVER_KEY = "io.modelcontextprotocol/serverInfo"
CACHE_FIELDS = {"ttlMs": 0, "cacheScope": "private"}
_NAME_FIELDS = {"tools/call": "name", "resources/read": "uri", "prompts/get": "name"}


def protocol_error(identifier: object, code: int, message: str) -> dict[str, Any]:
    response: dict[str, Any] = {"jsonrpc": "2.0", "error": {"code": code, "message": message}}
    if isinstance(identifier, (str, int)) and not isinstance(identifier, bool):
        response["id"] = identifier
    return response


def modern_request(message: object) -> bool:
    if not isinstance(message, dict):
        return False
    params = message.get("params")
    metadata = params.get("_meta") if isinstance(params, dict) else None
    return message.get("method") == "server/discover" or (
        isinstance(metadata, dict)
        and bool({VERSION_KEY, CAPABILITIES_KEY, CLIENT_KEY}.intersection(metadata))
    )


def metadata_error(message: dict[str, Any]) -> dict[str, Any] | None:
    identifier = message.get("id")
    if isinstance(identifier, bool) or not isinstance(identifier, (str, int)):
        return protocol_error(None, -32600, "invalid request ID")
    params = message.get("params")
    metadata = params.get("_meta") if isinstance(params, dict) else None
    if not isinstance(metadata, dict) or not isinstance(metadata.get(VERSION_KEY), str):
        return protocol_error(identifier, -32602, "missing request metadata")
    version = metadata[VERSION_KEY]
    if version != MODERN_VERSION:
        response = protocol_error(identifier, -32022, "Unsupported per-request protocol version")
        response["error"]["data"] = {"supported": [MODERN_VERSION], "requested": version}
        return response
    if not isinstance(metadata.get(CAPABILITIES_KEY), dict):
        return protocol_error(identifier, -32602, "missing client capabilities")
    if CLIENT_KEY in metadata:
        info = metadata[CLIENT_KEY]
        if not isinstance(info, dict) or not all(
            isinstance(info.get(key), str) for key in ("name", "version")
        ):
            return protocol_error(identifier, -32602, "invalid client information")
    return None


def _header_name(value: str | None) -> str | None:
    if not value or not re.fullmatch(r"[\x20-\x7e]+", value) or value != value.strip():
        return None
    if value.startswith("=?base64?") and value.endswith("?="):
        try:
            return base64.b64decode(value[9:-2], validate=True).decode("utf-8")
        except ValueError:
            return None
    return value


def http_error(
    message: object, headers: Mapping[str, str], *, origin: str
) -> tuple[int, dict[str, Any]] | None:
    """Check modern HTTP headers before invoking an adapter's existing tools."""
    fields = {key.lower(): value for key, value in headers.items()}
    identifier = message.get("id") if isinstance(message, dict) else None
    version = fields.get("mcp-protocol-version")
    if version and version not in SUPPORTED_VERSIONS:
        response = protocol_error(identifier, -32022, "Unsupported protocol version")
        response["error"]["data"] = {"supported": list(SUPPORTED_VERSIONS), "requested": version}
        return 400, response
    if not modern_request(message) and version != MODERN_VERSION:
        return None
    if "origin" in fields and fields["origin"] != origin:
        return 403, protocol_error(identifier, -32600, "origin is not allowed")
    if fields.get("content-type", "").partition(";")[0].strip().lower() != "application/json":
        return 415, protocol_error(identifier, -32600, "expected application/json")
    accepted = {
        part.partition(";")[0].strip().lower()
        for part in fields.get("accept", "").split(",")
        if not re.search(r";\s*q\s*=\s*0(?:\.0*)?\s*(?:;|$)", part, re.I)
    }
    if not {"application/json", "text/event-stream"} <= accepted:
        return 406, protocol_error(identifier, -32600, "both JSON and SSE must be accepted")
    params = message.get("params") if isinstance(message, dict) else None
    metadata = params.get("_meta") if isinstance(params, dict) else None
    method = message.get("method") if isinstance(message, dict) else None
    if (
        not isinstance(metadata, dict)
        or not version
        or version != metadata.get(VERSION_KEY)
        or fields.get("mcp-method") != method
        or not isinstance(method, str)
        or not re.fullmatch(r"[!-~]+", method)
    ):
        return 400, protocol_error(identifier, -32020, "header mismatch")
    name_field = _NAME_FIELDS.get(method)
    if name_field and (
        not isinstance(params.get(name_field), str)
        or _header_name(fields.get("mcp-name")) != params[name_field]
    ):
        return 400, protocol_error(identifier, -32020, "header mismatch")
    return None


def response_status(message: object, response: dict[str, Any]) -> int:
    if not modern_request(message) or "error" not in response:
        return 200
    return {-32601: 404, -32603: 500}.get(response["error"]["code"], 400)
