"""``hireex-mcp``: run the loopback-only MCP setup server.

Run this HTTP-backed setup client with ``python -m mcp``. The plugin also
offers the owner-scoped database entry point ``mcp.server.main``. This setup
client reads ``HIREEX_MCP_API_URL`` and refuses to start against a non-loopback
target. Durable tools talk to the already-running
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
from typing import TYPE_CHECKING

from mcp.client import HireexApiClient

if TYPE_CHECKING:
    from mcp.tools import McpContext

CV_ROOT_ENV = "HIREEX_MCP_CV_ROOT"


def _context(transport: object | None = None) -> McpContext:
    """Production context: validated loopback app client, no database access."""

    from mcp.tools import McpContext

    cv_root = os.environ.get(CV_ROOT_ENV)
    api_url = os.environ.get("HIREEX_MCP_API_URL", "http://127.0.0.1:8080/api")
    return McpContext(
        client=HireexApiClient(api_url, transport=transport),  # type: ignore[arg-type]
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
    parser.add_argument(
        "--review-only",
        action="store_true",
        help="expose only find_jobs_to_review for locally collected open roles",
    )
    args = parser.parse_args()
    # The server loads the POSIX file lock through mcp.tools and domain.llm.
    try:
        from mcp.server import run_http, run_stdio
        from mcp.tools import ToolError
    except ModuleNotFoundError as error:
        if sys.platform != "win32" or error.name != "fcntl":
            raise
        print(
            "hireex-mcp requires POSIX file locking (fcntl). "
            "Run it in WSL 2 or inside the Hireex container. See docs/agent-setup.md.",
            file=sys.stderr,
        )
        return 1
    try:
        context = _context()
        context.review_only = args.review_only
    except ValueError as error:
        print(f"hireex-mcp: {error}", file=sys.stderr)
        return 1
    try:
        if args.http:
            run_http(context, port=args.port)
        else:
            run_stdio(context)
    except (KeyboardInterrupt, BrokenPipeError):
        return 0
    except (ToolError, OSError, ValueError) as error:
        print(f"hireex-mcp: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
