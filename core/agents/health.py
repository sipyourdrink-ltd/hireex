"""Per-user agent health snapshot computation (MT-14).

Powers ``GET /agent/health`` and the 5-minute snapshot cron. The
snapshot exposes per-channel freshness so the operator (and the UI's
pill strip) can tell at a glance whether the agent is healthy, just
slow, or stuck behind a quarantined adapter.

The shape lands verbatim into the response and into the
``agent_health_snapshots.payload`` JSONB so historic captures replay
without re-querying every ``agent_*`` table. See the ticket §9 for
the canonical example.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field
from sqlalchemy import text

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession


class ChannelHealth(BaseModel):
    """Per-channel slice of the health snapshot."""

    name: str
    status: str
    last_fired_at: datetime | None = None
    next_fire_at: datetime | None = None
    lag_seconds: int = 0
    consecutive_failures: int = 0
    last_error: str | None = None
    poll_freq_seconds: int = 0


class HealthSnapshot(BaseModel):
    """Top-level shape of ``GET /agent/health``."""

    user_id: int | None = None
    as_of: datetime
    queue_depth: int = 0
    current_task_id: str | None = None
    last_promotion_at: datetime | None = None
    last_signal_at_per_channel: dict[str, datetime | None] = Field(
        default_factory=dict,
    )
    channels: list[ChannelHealth] = Field(default_factory=list)


async def compute_health_snapshot(
    session: AsyncSession,
    *,
    user_id: int | None = None,
    queue_depth: int = 0,
    current_task_id: str | None = None,
    now: datetime | None = None,
) -> HealthSnapshot:
    """Compute a fresh :class:`HealthSnapshot` from ``agent_*`` rows.

    Best-effort: every query path is wrapped in a try/except so a
    missing table on a fresh DB yields a well-shaped zero-state, not
    a 500. The endpoint uses ``/agent/health`` as a liveness probe.

    Args:
        session: live :class:`AsyncSession`.
        user_id: caller user id (multi-tenant readiness; v1 is single
            user → ``None`` is fine and is the production default).
        queue_depth: in-process scheduler heap length; passed in by
            the API route since the scheduler lives in the
            coordinator's process, not in the DB.
        current_task_id: opaque tag for the in-flight tick (audit
            ``tick_id``). Same reasoning as ``queue_depth`` — lives in
            process memory.
        now: clock override.

    Returns:
        A :class:`HealthSnapshot` with as much data as the DB has.
    """
    eval_now = now or datetime.now(UTC)
    snap = HealthSnapshot(
        user_id=user_id,
        as_of=eval_now,
        queue_depth=queue_depth,
        current_task_id=current_task_id,
    )

    try:
        rows = await session.execute(
            text(
                "SELECT kind, status, last_fired_ts, next_fire_at, "
                "consecutive_failures, last_error, poll_freq_seconds "
                "FROM agent_signal_channels "
                "ORDER BY kind ASC",
            ),
        )
        channels: list[ChannelHealth] = []
        last_signal_per_channel: dict[str, datetime | None] = {}
        for row in rows.mappings().all():
            kind = str(row["kind"])
            next_fire = row.get("next_fire_at")
            lag = 0
            if next_fire is not None:
                delta = (eval_now - next_fire).total_seconds()
                lag = int(delta) if delta > 0 else 0
            ch = ChannelHealth(
                name=kind,
                status=str(row.get("status") or "active"),
                last_fired_at=row.get("last_fired_ts"),
                next_fire_at=next_fire,
                lag_seconds=lag,
                consecutive_failures=int(row.get("consecutive_failures") or 0),
                last_error=(str(row["last_error"]) if row.get("last_error") else None),
                poll_freq_seconds=int(row.get("poll_freq_seconds") or 0),
            )
            channels.append(ch)
            last_signal_per_channel[kind] = row.get("last_fired_ts")
        snap.channels = channels
        snap.last_signal_at_per_channel = last_signal_per_channel
    except Exception:
        snap.channels = []
        snap.last_signal_at_per_channel = {}

    try:
        # ``last_promotion_at`` — most-recent ingest-promotion audit
        # row written by the coordinator's ``_promote_agent_postings_safe``.
        prom_row = await session.execute(
            text(
                "SELECT ts FROM agent_audit_entries "
                "WHERE event LIKE 'agent_postings_promoted%' "
                "OR event = 'agent_ingest_promoted' "
                "ORDER BY id DESC LIMIT 1",
            ),
        )
        prom_ts = prom_row.scalar()
        if prom_ts is not None:
            snap.last_promotion_at = prom_ts
    except Exception:
        snap.last_promotion_at = None

    return snap


async def capture_health_snapshot(
    session: AsyncSession,
    *,
    user_id: int | None = None,
    queue_depth: int = 0,
    current_task_id: str | None = None,
    now: datetime | None = None,
) -> HealthSnapshot:
    """Compute a snapshot AND persist it to ``agent_health_snapshots``.

    Hooked into MT-13's scheduler at a 5-minute cadence. Caller owns
    the transaction. The advisory lock pattern referenced in the
    ticket lives in the scheduler glue — this function is just the
    SQL writer.
    """
    snap = await compute_health_snapshot(
        session,
        user_id=user_id,
        queue_depth=queue_depth,
        current_task_id=current_task_id,
        now=now,
    )
    payload: dict[str, Any] = snap.model_dump(mode="json")
    await session.execute(
        text(
            "INSERT INTO agent_health_snapshots "
            "(user_id, captured_at, payload, queue_depth, current_task_id) "
            "VALUES (:user_id, :captured_at, CAST(:payload AS JSONB), "
            ":queue_depth, :current_task_id)",
        ),
        {
            "user_id": user_id,
            "captured_at": snap.as_of,
            "payload": _json_dumps(payload),
            "queue_depth": queue_depth,
            "current_task_id": current_task_id,
        },
    )
    return snap


def _json_dumps(payload: dict[str, Any]) -> str:
    """Serialise ``payload`` as JSON for the JSONB cast."""
    import json

    return json.dumps(payload, default=str, separators=(",", ":"))


__all__ = (
    "ChannelHealth",
    "HealthSnapshot",
    "capture_health_snapshot",
    "compute_health_snapshot",
)
