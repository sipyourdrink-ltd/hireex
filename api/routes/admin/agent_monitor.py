"""MT-954 — Admin transparency view for the agent coordinator.

``GET /admin/agent-monitor`` surfaces queue depth, last 50
``agent_runs`` rows, recent ``tick_error`` / ``run_failed`` entries.
Read-only. Each probe is fault-isolated so a fresh-boot dev with
missing tables still returns 200 with zero-state. Sister to the
user-facing ``AgentRunVisualizer`` on /score — this surface is
honest about cache-hit ticks vs. real work.
"""

from __future__ import annotations

from datetime import datetime
import logging
from typing import Annotated, Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from api.dependencies import get_db

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/agent-monitor", tags=["admin", "agent"])

_RUNS_CAP: int = 50
_ERRORS_CAP: int = 25


class AgentRunRow(BaseModel):
    """One row in the recent-runs tail."""

    id: str
    user_id: str
    registry_name: str
    status: str
    created_at: datetime | None
    started_at: datetime | None
    finished_at: datetime | None
    exit_code: int | None
    cancel_signaled: bool


class AgentErrorRow(BaseModel):
    """One row in the recent-errors stream."""

    ts: datetime
    event: str
    notes: str | None = None


class AgentMonitorResponse(BaseModel):
    """Truth payload for ``GET /admin/agent-monitor``."""

    queue_depth: int = Field(..., description="queued + running across all users")
    runs_total_24h: int = Field(..., description="agent_runs created in last 24h")
    runs_failed_24h: int = Field(..., description="of total, how many failed")
    last_50_runs: list[AgentRunRow]
    recent_errors: list[AgentErrorRow]


def _coerce(rows: Any) -> list[dict[str, Any]]:
    """List of dict rows from a SQLAlchemy ``mappings()`` result."""
    return [dict(r) for r in rows.mappings()]


@router.get("", response_model=AgentMonitorResponse)
async def agent_monitor(
    session: Annotated[AsyncSession, Depends(get_db)],
) -> AgentMonitorResponse:
    """Return queue depth + last 50 runs + recent errors."""
    queue_depth = 0
    runs_total = 0
    runs_failed = 0
    last_runs: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    try:
        row = await session.execute(
            text("SELECT COUNT(*) FROM agent_runs WHERE status IN ('queued', 'running')"),
        )
        queue_depth = int(row.scalar() or 0)
    except Exception as exc:
        logger.warning("agent_monitor.queue_failed: %s", exc)
    try:
        row = await session.execute(
            text(
                "SELECT COUNT(*) AS total, "
                "COUNT(*) FILTER (WHERE status = 'failed') AS failed "
                "FROM agent_runs WHERE created_at >= NOW() - INTERVAL '24 hours'",
            ),
        )
        rec = row.mappings().first()
        if rec is not None:
            runs_total = int(rec.get("total") or 0)
            runs_failed = int(rec.get("failed") or 0)
    except Exception as exc:
        logger.warning("agent_monitor.rolling_failed: %s", exc)
    try:
        rows = await session.execute(
            text(
                "SELECT id, user_id, registry_name, status, created_at, "
                "started_at, finished_at, exit_code, cancel_signaled "
                "FROM agent_runs ORDER BY created_at DESC LIMIT :limit",
            ),
            {"limit": _RUNS_CAP},
        )
        last_runs = _coerce(rows)
    except Exception as exc:
        logger.warning("agent_monitor.runs_failed: %s", exc)
    try:
        rows = await session.execute(
            text(
                "SELECT ts, event, notes FROM agent_audit_entries "
                "WHERE event IN ('tick_error', 'run_failed') "
                "ORDER BY id DESC LIMIT :limit",
            ),
            {"limit": _ERRORS_CAP},
        )
        errors = _coerce(rows)
    except Exception as exc:
        logger.warning("agent_monitor.errors_failed: %s", exc)
    return AgentMonitorResponse(
        queue_depth=queue_depth,
        runs_total_24h=runs_total,
        runs_failed_24h=runs_failed,
        last_50_runs=[
            AgentRunRow(**{**r, "id": str(r["id"]), "user_id": str(r["user_id"])})
            for r in last_runs
        ],
        recent_errors=[AgentErrorRow(**r) for r in errors],
    )
