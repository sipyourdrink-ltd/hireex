"""MT-29: sweep stale ``model_calls.status='authorising'`` pre-rows.

Runs daily at 04:00 UTC (after cost-canary at 03:30) and resolves rows
that the L3→L4 hand-off never finalised — typically a crashed worker.

Resolution logic per row:

* ``or_generation_id`` is set → call :func:`fetch_generation_cost`:
  - 2xx + cost  → flip to ``'completed'``, write ``cost_cents_actual``.
  - 404          → flip to ``'rejected_by_or'`` (call never reached OR).
  - other error  → skip row; retry on next run.
* ``or_generation_id`` is NULL → flip to ``'orphaned'`` (worker crashed
  before even firing the LLM call; wallet was never debited by
  ``consume_call``, so no refund is needed).

Wallet note: ``consume_call`` debits the wallet *after* the LLM returns.
An ``'authorising'`` pre-row represents the window *before* that debit,
so no wallet refund is required for any terminal transition here.

Logs ``model_calls.authorising_swept count=N`` per pass. High N signals
persistent worker instability.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
import logging
from typing import TYPE_CHECKING, Any

from sqlalchemy import text

from core.billing.openrouter import (
    OpenRouterManagementError,
    fetch_generation_cost,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

log = logging.getLogger(__name__)

# Rows older than this window are considered permanently stuck.
_STALE_THRESHOLD: timedelta = timedelta(hours=1)

# Postgres variant — single query returns all stale authorising rows.
_SELECT_STALE_PG = text(
    """
    SELECT id, or_generation_id
      FROM model_calls
     WHERE status = 'authorising'
       AND created_at < :cutoff
    """,
)

# SQLite fallback for the unit-test fixture (no interval arithmetic).
_SELECT_STALE_SQLITE = text(
    """
    SELECT id, or_generation_id
      FROM model_calls
     WHERE status = 'authorising'
       AND created_at < :cutoff
    """,
)

_FLIP_COMPLETED = text(
    """
    UPDATE model_calls
       SET status = 'completed',
           cost_cents_actual = :actual
     WHERE id = :id
    """,
)

_FLIP_STATUS = text(
    "UPDATE model_calls SET status = :status WHERE id = :id",
)


@dataclass(slots=True)
class AuthorisingSweepStats:
    """Result of a single :func:`run_authorising_sweep` pass.

    Attributes:
        rows_touched: Total rows whose status was flipped.
        completed: Rows confirmed by OR and marked ``'completed'``.
        rejected_by_or: Rows where OR returned 404 (call never landed).
        orphaned: Rows with no ``or_generation_id`` (pre-LLM crash).
        skipped: Rows skipped due to transient OR errors (retried next run).
    """

    rows_touched: int = 0
    completed: int = 0
    rejected_by_or: int = 0
    orphaned: int = 0
    skipped: int = 0
    row_ids: list[int] = field(default_factory=list)


async def _fetch_stale_rows(
    session: AsyncSession,
    cutoff: datetime,
) -> list[dict[str, Any]]:
    """Return stale authorising rows; tolerant of missing table.

    Args:
        session: live :class:`AsyncSession`.
        cutoff: rows created before this timestamp are considered stale.

    Returns:
        List of ``{"id": int, "or_generation_id": str | None}`` dicts.
    """
    try:
        result = await session.execute(_SELECT_STALE_PG, {"cutoff": cutoff})
        return [dict(r) for r in result.mappings().all()]
    except Exception as exc:
        log.info(
            "model_calls.authorising_sweep.no_data reason=%s",
            exc,
        )
        return []


async def _resolve_with_or_id(
    session: AsyncSession,
    row_id: int,
    or_generation_id: str,
    stats: AuthorisingSweepStats,
) -> None:
    """Resolve a row that has an ``or_generation_id`` via OR lookup.

    Flips the row to ``'completed'`` with the authoritative cost on 2xx,
    ``'rejected_by_or'`` on 404, or skips the row on other OR errors
    (to retry on the next daily pass).

    Args:
        session: live :class:`AsyncSession`.
        row_id: ``model_calls.id`` of the stale row.
        or_generation_id: OR generation UUID from the pre-row.
        stats: mutable stats accumulator updated in-place.
    """
    try:
        cost_cents = await fetch_generation_cost(or_generation_id)
    except OpenRouterManagementError as exc:
        msg = str(exc)
        if "404" in msg:
            await session.execute(
                _FLIP_STATUS,
                {"status": "rejected_by_or", "id": row_id},
            )
            stats.rejected_by_or += 1
            stats.rows_touched += 1
            stats.row_ids.append(row_id)
            log.info(
                "model_calls.authorising_sweep.rejected_by_or id=%d",
                row_id,
            )
        else:
            stats.skipped += 1
            log.warning(
                "model_calls.authorising_sweep.or_error id=%d err=%s",
                row_id,
                msg[:200],
            )
        return

    await session.execute(
        _FLIP_COMPLETED,
        {"actual": cost_cents, "id": row_id},
    )
    stats.completed += 1
    stats.rows_touched += 1
    stats.row_ids.append(row_id)
    log.info(
        "model_calls.authorising_sweep.completed id=%d cost_cents=%d",
        row_id,
        cost_cents,
    )


async def run_authorising_sweep(
    session: AsyncSession,
    *,
    now: datetime | None = None,
) -> AuthorisingSweepStats:
    """Sweep and resolve stale ``'authorising'`` rows older than 1 hour.

    Designed to mirror :func:`core.maintenance.cost_canary.run_cost_canary`
    in shape: stateless read → per-row mutation → log summary. Caller
    (the scheduler wrapper) commits the transaction.

    Args:
        session: live :class:`AsyncSession`. Caller owns the transaction.
        now: clock override for deterministic tests.

    Returns:
        :class:`AuthorisingSweepStats` with per-branch counts.
    """
    eval_now = now or datetime.now(UTC)
    cutoff = eval_now - _STALE_THRESHOLD

    stale_rows = await _fetch_stale_rows(session, cutoff)
    stats = AuthorisingSweepStats()

    for row in stale_rows:
        row_id: int = int(row["id"])
        gen_id: str | None = row.get("or_generation_id")

        if gen_id:
            await _resolve_with_or_id(session, row_id, gen_id, stats)
        else:
            # Crashed before LLM fired — no OR call, no wallet debit.
            await session.execute(
                _FLIP_STATUS,
                {"status": "orphaned", "id": row_id},
            )
            stats.orphaned += 1
            stats.rows_touched += 1
            stats.row_ids.append(row_id)
            log.info(
                "model_calls.authorising_sweep.orphaned id=%d",
                row_id,
            )

    log.info(
        "model_calls.authorising_swept count=%d completed=%d "
        "rejected_by_or=%d orphaned=%d skipped=%d",
        stats.rows_touched,
        stats.completed,
        stats.rejected_by_or,
        stats.orphaned,
        stats.skipped,
    )
    return stats


__all__ = (
    "AuthorisingSweepStats",
    "run_authorising_sweep",
)
