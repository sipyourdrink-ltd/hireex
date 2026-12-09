"""``hireex-mcp``: run the loopback-only MCP setup server.

Launched by Claude plugin installs as::

    uv run --frozen --project ${CLAUDE_PLUGIN_ROOT} hireex-mcp

There is no remote transport and no configuration file: the server reads
exactly two environment variables (``HIREEX_MCP_API_URL`` and
``HIREEX_MCP_OLLAMA_URL``, both local defaults) and refuses to start
against a non-loopback target. Durable tools talk to the already-running
Hireex app over loopback HTTP through :mod:`mcp.client`; this process never
configures a database and never sees a host credential. ``extract_cv``
additionally reads ``HIREEX_MCP_CV_ROOT`` — the only directory a relative
``path`` there may open; without it, ``extract_cv`` accepts pasted text only.
The tools themselves live in :mod:`mcp.tools`; the JSON-RPC surface in
:mod:`mcp.server`. Point the user at ``docs/agent-setup.md`` for the full
guide.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from mcp.client import HireexApiClient
from mcp.server import run_stdio
from mcp.tools import McpContext, ToolError

CV_ROOT_ENV = "HIREEX_MCP_CV_ROOT"

API_URL = os.environ.get("HIREEX_MCP_API_URL", "http://127.0.0.1:8080/api")
OLLAMA_URL = os.environ.get("HIREEX_MCP_OLLAMA_URL", "http://127.0.0.1:11434")


def _context(transport: object | None = None) -> McpContext:
    """Production context: validated loopback app client, no database access."""

    cv_root = os.environ.get(CV_ROOT_ENV)
    return McpContext(
        client=HireexApiClient(API_URL, transport=transport),  # type: ignore[arg-type]
        cv_allowed_root=Path(cv_root) if cv_root else None,
    )


def run() -> int:
    parser = argparse.ArgumentParser(prog="hireex-mcp")
    parser.add_argument(
        "--http",
        action="store_true",
        help="serve loopback HTTP on 127.0.0.1:8765 instead of stdio",
    )
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    try:
        context = _context()
    except ValueError as error:
        print(f"hireex-mcp: {error}", file=sys.stderr)
        return 1
    try:
        if args.http:
            from mcp.server import run_http

            run_http(context, port=args.port)
        else:
            run_stdio(context)
    except (ToolError, OSError, ValueError) as error:
        print(f"hireex-mcp: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
