"""3-strikes quarantine + back-off for signal channels (MT-14).

A flaky adapter that 500s in a row used to stay in the rotation
forever, dragging tick latency. This module implements the self-heal
rule defined in the ticket:

* Each adapter run results in either ``record_success`` (resets the
  failure counter, schedules the next run at
  ``now + poll_freq_seconds``) or ``record_failure`` (bumps the
  counter, applies the back-off table, quarantines after 3 strikes).
* :data:`BACKOFF_TABLE_SECONDS` caps at 24 h per the ticket.
* Quarantined channels are skipped by
  :func:`core.agents.reseed.reseed_due_channels` until an admin lifts
  the quarantine via :func:`unquarantine` (audit-logged).
* A successful run after quarantine flips the row back to ``active``.

Every mutation is one ``UPDATE`` per channel — no read-modify-write
race because the scheduler guarantees a single in-flight handle per
channel within a tick.
"""

from __future__ import annotations

import contextlib
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from sqlalchemy import text

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from core.agents.audit_log import AuditLog
    from core.agents.reseed import ChannelHandle


# Caps at 24 h; index = consecutive_failures - 1.  The first failure
# applies a 60-second back-off (typical transient blip recovers in
# under a minute), then ramps to 5 m / 30 m / 2 h / 6 h / 12 h / 24 h.
BACKOFF_TABLE_SECONDS: tuple[int, ...] = (60, 300, 1800, 7200, 21600, 43200, 86400)

# Number of consecutive failures that triggers a quarantine flip.
QUARANTINE_THRESHOLD: int = 3


def _backoff_for(failure_count: int) -> int:
    """Return the back-off in seconds for ``failure_count``-th failure.

    ``failure_count`` is 1-indexed (the first failure passes 1).
    Anything past the table tail clamps to the last entry (24 h).
    """
    if failure_count < 1:
        return BACKOFF_TABLE_SECONDS[0]
    idx = min(failure_count - 1, len(BACKOFF_TABLE_SECONDS) - 1)
    return BACKOFF_TABLE_SECONDS[idx]


async def record_success(
    session: AsyncSession,
    handle: ChannelHandle,
    *,
    now: datetime | None = None,
    poll_freq_seconds: int | None = None,
) -> None:
    """Mark the run as successful and schedule the next fire.

    Resets ``consecutive_failures=0``, clears any quarantine state, and
    flips ``status`` back to ``active`` if it was previously
    ``quarantined``. Schedules ``next_fire_at = now + poll_freq``.

    The caller owns committing — this function never commits the
    session itself. (See :class:`AuditLog` for the same pattern: the
    transaction boundary is the dispatch layer's call.)
    """
    eval_now = now or datetime.now(UTC)
    poll = (
        poll_freq_seconds
        if poll_freq_seconds and poll_freq_seconds > 0
        else (handle.poll_freq_seconds)
    )
    next_fire = eval_now + timedelta(seconds=poll)
    await session.execute(
        text(
            "UPDATE agent_signal_channels SET "
            "last_fired_ts = :now, "
            "next_fire_at = :next_fire, "
            "last_status = 'ok', "
            "last_error = NULL, "
            "consecutive_failures = 0, "
            "status = 'active', "
            "quarantined_until = NULL, "
            "updated_at = :now "
            "WHERE id = :id",
        ),
        {"id": handle.id, "now": eval_now, "next_fire": next_fire},
    )


async def record_failure(
    session: AsyncSession,
    handle: ChannelHandle,
    *,
    error: str,
    now: datetime | None = None,
    audit: AuditLog | None = None,
    session_id: Any | None = None,
) -> bool:
    """Bump the failure counter; quarantine after 3 strikes.

    Args:
        session: live :class:`AsyncSession`.
        handle: the channel that just failed.
        error: short error description; truncated to 1000 chars on
            persist (``last_error`` column) and 500 chars in the
            optional audit row.
        now: clock override for tests.
        audit: optional :class:`AuditLog`; when present and the
            failure trips the quarantine threshold, an audit row of
            kind ``channel_quarantined`` is emitted.
        session_id: forwarded to the audit writer for traceability.

    Returns:
        ``True`` when this failure tripped the quarantine threshold,
        ``False`` otherwise. Helpful for the dispatch layer to log a
        single "channel went red" line on the transition.
    """
    eval_now = now or datetime.now(UTC)
    new_count = handle.consecutive_failures + 1
    backoff = _backoff_for(new_count)
    next_fire = eval_now + timedelta(seconds=backoff)
    is_quarantine = new_count >= QUARANTINE_THRESHOLD

    new_status = "quarantined" if is_quarantine else "active"
    quar_until = next_fire if is_quarantine else None

    await session.execute(
        text(
            "UPDATE agent_signal_channels SET "
            "last_status = 'error', "
            "last_error = :err, "
            "consecutive_failures = :n, "
            "next_fire_at = :next_fire, "
            "status = :status, "
            "quarantined_until = :quar_until, "
            "updated_at = :now "
            "WHERE id = :id",
        ),
        {
            "id": handle.id,
            "err": error[:1000],
            "n": new_count,
            "next_fire": next_fire,
            "status": new_status,
            "quar_until": quar_until,
            "now": eval_now,
        },
    )

    if is_quarantine and audit is not None:
        # Best-effort audit row — never let an audit failure mask the
        # quarantine flip itself.
        with contextlib.suppress(Exception):
            await audit.write(
                event="channel_quarantined",
                ref_ids={
                    "channel": handle.kind,
                    "failures": new_count,
                    "next_fire_at": next_fire.isoformat(),
                },
                outputs={"error": error[:500]},
                session_id=session_id,
            )

    return is_quarantine


async def unquarantine(
    session: AsyncSession,
    channel_kind: str,
    *,
    now: datetime | None = None,
    audit: AuditLog | None = None,
    session_id: Any | None = None,
) -> bool:
    """Lift quarantine on ``channel_kind``; schedules an immediate fire.

    Returns ``True`` when a row was updated, ``False`` when no matching
    channel exists (e.g., admin typo'd the kind). Resets the failure
    counter and sets ``next_fire_at = now`` so the next tick picks the
    channel up immediately.
    """
    eval_now = now or datetime.now(UTC)
    result = await session.execute(
        text(
            "UPDATE agent_signal_channels SET "
            "status = 'active', "
            "consecutive_failures = 0, "
            "quarantined_until = NULL, "
            "next_fire_at = :now, "
            "last_error = NULL, "
            "updated_at = :now "
            "WHERE kind = :kind",
        ),
        {"kind": channel_kind, "now": eval_now},
    )
    affected = (result.rowcount or 0) > 0

    if affected and audit is not None:
        with contextlib.suppress(Exception):
            await audit.write(
                event="channel_unquarantined",
                ref_ids={"channel": channel_kind},
                session_id=session_id,
            )

    return affected


__all__ = (
    "BACKOFF_TABLE_SECONDS",
    "QUARANTINE_THRESHOLD",
    "record_failure",
    "record_success",
    "unquarantine",
)
