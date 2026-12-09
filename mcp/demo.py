"""Remote demo MCP: a read-only window onto the synthetic demo corpus.

Exactly three tools — ``demo_status``, ``list_demo_jobs``, ``get_demo_job`` —
each selecting only ``demo-seed`` rows from the shared ``job_postings``
corpus. There is no user identity here by construction: the tools take no
caller identity, open a read session without stamping one, and cannot fall
back to a local owner, because nothing names a user anywhere in this module.
The ``job_postings_public_read`` policy (``USING (true)``) plus a SELECT-only
grant make the corpus readable without any identity, while the
``user_job_states`` pivot stays invisible to an unstamped session — so a
remote caller can read public synthetic postings and nothing else.

No tool reads ambient configuration, reaches the network, calls a provider,
or writes anything. Tool arguments are validated with ``extra="forbid"`` and
page sizes are bounded, so an oversized or malformed call is an explicit
error, not a silent clamp. Errors are returned as MCP ``isError`` results
through the shared protocol helper in :mod:`mcp.server`, which this module
only parameterises — it never forks its own JSON-RPC surface.

The HTTP route that serves this module is registered only under validated
demo configuration (see ``app.main.create_app``); in any other mode the
endpoint does not exist.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from mcp.server import MCP_PROTOCOL_VERSION, handle_jsonrpc
from mcp.tools import ToolError, UnknownTool
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import text

from app.demo import DEMO_SEED_SOURCE

__all__ = [
    "DEMO_MCP_PATH",
    "DEMO_MAX_BODY_BYTES",
    "DEMO_MAX_PAGE_SIZE",
    "DEMO_PROTOCOL_VERSION",
    "DEMO_SERVER_NAME",
    "DEMO_SERVER_VERSION",
    "McpContext",
    "TOOL_DEFINITIONS",
    "ToolError",
    "UnknownTool",
    "call_tool",
    "handle_demo_message",
]

DEMO_MIN_PAGE_SIZE = 1
DEMO_MAX_PAGE_SIZE = 50
DEMO_MAX_BODY_BYTES = 64 * 1024
DEMO_MCP_PATH = "/mcp/demo"
DEMO_PROTOCOL_VERSION = MCP_PROTOCOL_VERSION
DEMO_SERVER_NAME = "hireex-demo"
DEMO_SERVER_VERSION = "0.1.0"

_SELECT_COLUMNS = """
    id, title, company, location, work_type, source, url, attribution,
    description, salary_min, salary_max, salary_currency, salary_period,
    keywords, posted_at, collected_at
"""

_COUNT_SQL = text("SELECT COUNT(*) FROM job_postings WHERE source = :source")
_LIST_SQL = text(
    f"SELECT {_SELECT_COLUMNS} FROM job_postings "
    "WHERE source = :source "
    "ORDER BY collected_at DESC, id ASC "
    "LIMIT :limit OFFSET :offset"
)
_GET_SQL = text(
    f"SELECT {_SELECT_COLUMNS} FROM job_postings "
    "WHERE source = :source AND id = CAST(:job_id AS uuid)"
)


class McpContext:
    """Explicit session dependencies; nothing is read from the environment."""

    def __init__(self, sessions: Any = None) -> None:
        self.sessions = sessions

    def session(self) -> Any:
        if self.sessions is not None:
            return self.sessions()
        from app.db import session_scope

        return session_scope()


class _Empty(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _ListArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    page: int = Field(default=1, ge=1)
    limit: int = Field(default=DEMO_MAX_PAGE_SIZE, ge=DEMO_MIN_PAGE_SIZE, le=DEMO_MAX_PAGE_SIZE)


class _GetArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    job_id: UUID


TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "demo_status",
        "description": (
            "Report the demo service: it serves only public synthetic postings "
            "from the demo seed. Read-only; no user data, no providers."
        ),
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "list_demo_jobs",
        "description": (
            "List synthetic demo postings, newest first. Bounded: page starts "
            "at 1 and limit is at most 50."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "page": {"type": "integer", "minimum": 1, "default": 1},
                "limit": {
                    "type": "integer",
                    "minimum": DEMO_MIN_PAGE_SIZE,
                    "maximum": DEMO_MAX_PAGE_SIZE,
                    "default": DEMO_MAX_PAGE_SIZE,
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "get_demo_job",
        "description": (
            "Fetch one synthetic demo posting by its id, including the full "
            "description. Unknown or non-demo ids are an explicit error."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"job_id": {"type": "string", "format": "uuid"}},
            "required": ["job_id"],
            "additionalProperties": False,
        },
    },
]

_ARGUMENTS: dict[str, type[BaseModel]] = {
    "demo_status": _Empty,
    "list_demo_jobs": _ListArgs,
    "get_demo_job": _GetArgs,
}


def _posting_view(row: Any, *, full: bool) -> dict[str, Any]:
    posted_at: datetime | None = row.get("posted_at")
    collected_at: datetime | None = row.get("collected_at")

    def _money(value: Any) -> float | None:
        if value is None:
            return None
        return float(value) if isinstance(value, Decimal) else value

    view: dict[str, Any] = {
        "id": str(row["id"]),
        "title": row["title"],
        "company": row["company"],
        "location": row["location"],
        "work_type": row["work_type"],
        "source": row["source"],
        "url": row["url"],
        "attribution": row["attribution"],
        "salary": {
            "min": _money(row.get("salary_min")),
            "max": _money(row.get("salary_max")),
            "currency": row.get("salary_currency"),
            "period": row.get("salary_period"),
        },
        "keywords": list(row.get("keywords") or []),
        "posted_at": posted_at.isoformat() if posted_at is not None else None,
        "collected_at": collected_at.isoformat() if collected_at is not None else None,
        "synthetic": True,
    }
    if full:
        view["description"] = row["description"]
    return view


async def _demo_status(context: McpContext, _args: _Empty) -> dict[str, Any]:
    async with context.session() as session:
        total: int = (await session.execute(_COUNT_SQL, {"source": DEMO_SEED_SOURCE})).scalar_one()
    return {
        "mode": "demo",
        "source": DEMO_SEED_SOURCE,
        "jobs": total,
        "read_only": True,
        "tools": sorted(_ARGUMENTS),
    }


async def _list_demo_jobs(context: McpContext, args: _ListArgs) -> dict[str, Any]:
    offset = (args.page - 1) * args.limit
    async with context.session() as session:
        total: int = (await session.execute(_COUNT_SQL, {"source": DEMO_SEED_SOURCE})).scalar_one()
        rows = (
            (
                await session.execute(
                    _LIST_SQL,
                    {"source": DEMO_SEED_SOURCE, "limit": args.limit, "offset": offset},
                )
            )
            .mappings()
            .all()
        )
    pages = max(1, -(-total // args.limit))
    return {
        "page": args.page,
        "limit": args.limit,
        "total": total,
        "pages": pages,
        "jobs": [_posting_view(row, full=False) for row in rows],
    }


async def _get_demo_job(context: McpContext, args: _GetArgs) -> dict[str, Any]:
    async with context.session() as session:
        row = (
            (
                await session.execute(
                    _GET_SQL, {"source": DEMO_SEED_SOURCE, "job_id": str(args.job_id)}
                )
            )
            .mappings()
            .first()
        )
    if row is None:
        raise ToolError("job_not_found", f"no synthetic demo posting with id {args.job_id}")
    return _posting_view(row, full=True)


async def call_tool(context: McpContext, name: object, arguments: object) -> dict[str, Any]:
    """Validate and run one named demo tool; failures raise :class:`ToolError`."""

    if not isinstance(name, str) or name not in _ARGUMENTS:
        raise UnknownTool(str(name))
    payload = {} if arguments is None else arguments
    if not isinstance(payload, dict):
        raise ToolError("invalid_params", "arguments must be an object")
    try:
        args = _ARGUMENTS[name].model_validate(payload)
    except ValidationError as error:
        raise ToolError("invalid_params", "arguments are invalid") from error
    if name == "demo_status":
        return await _demo_status(context, args)  # type: ignore[arg-type]
    if name == "list_demo_jobs":
        return await _list_demo_jobs(context, args)  # type: ignore[arg-type]
    return await _get_demo_job(context, args)  # type: ignore[arg-type]


async def handle_demo_message(context: McpContext, message: object) -> dict[str, Any] | None:
    """Serve one JSON-RPC message through the shared protocol helper."""

    return await handle_jsonrpc(
        message,
        tools=TOOL_DEFINITIONS,
        call_tool=lambda name, arguments: call_tool(context, name, arguments),
        server_name=DEMO_SERVER_NAME,
        server_version=DEMO_SERVER_VERSION,
        protocol_version=DEMO_PROTOCOL_VERSION,
    )
