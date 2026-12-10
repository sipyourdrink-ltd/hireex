"""Drain ``email_outbox`` rows through Resend (MT-162).

Runs inside the maintenance scheduler. Each tick:

1. SELECT up to ``BATCH`` pending rows (``next_retry <= now()``,
   ``sent_at IS NULL``, ``dead_lettered_at IS NULL``) ordered by
   ``next_retry`` ascending — oldest-due first.
2. For each row:
   * short-circuit if ``email_suppressions`` carries the recipient;
   * call :func:`core.admin.email_client.post_resend`;
   * on success → ``UPDATE sent_at = now()``;
   * on retryable failure → bump ``attempts``, set
     ``next_retry = now() + 30s * 2^attempts`` (capped); after
     ``MAX_ATTEMPTS`` set ``dead_lettered_at`` and emit a CRITICAL log
     line — operator inspects from the admin console.

The worker is idempotent — a second concurrent runner will SELECT the
same rows but the UPDATE block uses ``FOR UPDATE SKIP LOCKED`` so each
row is processed exactly once. Replicas of ``api-worker`` therefore
share the queue without double-sending.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import logging
from typing import TYPE_CHECKING, Final

from sqlalchemy import text

from core.admin.email_client import is_suppressed, post_resend
from core.config import get_settings

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

log = logging.getLogger(__name__)

# Per-tick batch size. The Resend free tier caps at 100/day; 25 per
# tick (with the scheduler running once a minute) gives plenty of
# headroom for the bulk-invite case + the daily shortlist mail.
BATCH: Final[int] = 25
MAX_ATTEMPTS: Final[int] = 8
# Base back-off in seconds. Effective sleep = ``BACKOFF_BASE_SECS *
# 2^attempts`` capped at one hour.
BACKOFF_BASE_SECS: Final[int] = 30
BACKOFF_CAP_SECS: Final[int] = 3600


@dataclass(slots=True)
class OutboxStats:
    """Result of one drain pass — fed into :class:`maintenance_runs`."""

    rows_touched: int = 0
    sent: int = 0
    suppressed: int = 0
    retried: int = 0
    dead_lettered: int = 0


def _next_retry_at(attempts: int) -> datetime:
    """Compute the next retry timestamp via exponential back-off."""
    delay = min(BACKOFF_BASE_SECS * (2**attempts), BACKOFF_CAP_SECS)
    return datetime.now(UTC) + timedelta(seconds=delay)


_SELECT_PG = text(
    """
    SELECT id, to_email, subject, body_text, body_html,
           reply_to, attempts
      FROM email_outbox
     WHERE sent_at IS NULL
       AND dead_lettered_at IS NULL
       AND suppressed_at IS NULL
       AND next_retry <= :now
     ORDER BY next_retry ASC
     LIMIT :limit
    FOR UPDATE SKIP LOCKED
    """,
)
# SQLite (unit tests) does not support row-level locking. The
# scheduler's advisory lock (one runner per replica) is the real
# concurrency guard; locking here is purely a Postgres optimisation.
_SELECT_SQLITE = text(
    """
    SELECT id, to_email, subject, body_text, body_html,
           reply_to, attempts
      FROM email_outbox
     WHERE sent_at IS NULL
       AND dead_lettered_at IS NULL
       AND suppressed_at IS NULL
       AND next_retry <= :now
     ORDER BY next_retry ASC
     LIMIT :limit
    """,
)


async def _select_pending(session: AsyncSession) -> list[dict[str, object]]:
    """SELECT ``BATCH`` due rows, locking each so peers skip them.

    On Postgres we use ``FOR UPDATE SKIP LOCKED`` for cooperative work-
    sharing across api-worker replicas. SQLite cannot parse the locking
    clause, so the dialect lookup falls back to a bare SELECT.
    """
    dialect = session.bind.dialect.name if session.bind else "postgresql"
    sql = _SELECT_SQLITE if dialect == "sqlite" else _SELECT_PG
    result = await session.execute(
        sql,
        {"now": datetime.now(UTC), "limit": BATCH},
    )
    return [dict(row) for row in result.mappings().all()]


async def _mark_sent(session: AsyncSession, row_id: object) -> None:
    """Flip ``sent_at`` so the row drops out of future selections."""
    await session.execute(
        text(
            "UPDATE email_outbox SET sent_at = :ts, last_error = NULL WHERE id = :id",
        ),
        {"ts": datetime.now(UTC), "id": row_id},
    )


async def _mark_suppressed(
    session: AsyncSession,
    row_id: object,
) -> None:
    """Treat suppression as terminal — the user said no, we stop.

    MT-907: uses ``suppressed_at`` (not ``sent_at``) so the row is
    excluded from outbound-volume counters; previously flipping
    ``sent_at`` caused the cost-canary and Grafana dashboards to
    over-count "sent" emails for suppressed recipients.
    """
    await session.execute(
        text(
            "UPDATE email_outbox SET suppressed_at = :ts, "
            "                       last_error = 'suppressed' "
            "WHERE id = :id",
        ),
        {"ts": datetime.now(UTC), "id": row_id},
    )


async def _bump_retry(
    session: AsyncSession,
    *,
    row_id: object,
    attempts: int,
    error: str | None,
) -> None:
    """Schedule the row for another attempt with exponential back-off."""
    await session.execute(
        text(
            """
            UPDATE email_outbox
               SET attempts = :attempts,
                   next_retry = :next_retry,
                   last_error = :err
             WHERE id = :id
            """,
        ),
        {
            "id": row_id,
            "attempts": attempts,
            "next_retry": _next_retry_at(attempts),
            "err": (error or "")[:8192] or None,
        },
    )


async def _dead_letter(
    session: AsyncSession,
    *,
    row_id: object,
    attempts: int,
    error: str | None,
) -> None:
    """Stamp the row as dead-lettered; admin console renders the queue."""
    await session.execute(
        text(
            """
            UPDATE email_outbox
               SET attempts = :attempts,
                   dead_lettered_at = :ts,
                   last_error = :err
             WHERE id = :id
            """,
        ),
        {
            "id": row_id,
            "attempts": attempts,
            "ts": datetime.now(UTC),
            "err": (error or "")[:8192] or None,
        },
    )


async def run_email_outbox(session: AsyncSession) -> OutboxStats:
    """Drain one batch of pending ``email_outbox`` rows.

    Args:
        session: live :class:`AsyncSession`. The scheduler wrapper
            commits on success / rolls back on failure.

    Returns:
        :class:`OutboxStats` — used by ``maintenance_runs.rows_touched``.
    """
    stats = OutboxStats()
    settings = get_settings()
    try:
        rows = await _select_pending(session)
    except Exception as exc:
        log.info("email_outbox.no_data err=%s", exc)
        return stats
    for row in rows:
        stats.rows_touched += 1
        to_email = str(row["to_email"])
        if await is_suppressed(session, to_email):
            await _mark_suppressed(session, row["id"])
            stats.suppressed += 1
            continue
        result = await post_resend(
            settings,
            to=to_email,
            subject=str(row["subject"]),
            html=str(row["body_html"]),
            text_body=str(row["body_text"]),
            reply_to=row.get("reply_to"),
        )
        if result.ok:
            await _mark_sent(session, row["id"])
            stats.sent += 1
            continue
        new_attempts = int(row["attempts"] or 0) + 1
        if not result.retryable or new_attempts >= MAX_ATTEMPTS:
            await _dead_letter(
                session,
                row_id=row["id"],
                attempts=new_attempts,
                error=result.error,
            )
            stats.dead_lettered += 1
            log.critical(
                "email_outbox.dead_lettered id=%s to=%s attempts=%d err=%s",
                row["id"],
                to_email,
                new_attempts,
                result.error,
            )
            continue
        await _bump_retry(
            session,
            row_id=row["id"],
            attempts=new_attempts,
            error=result.error,
        )
        stats.retried += 1
    return stats


__all__ = (
    "MAX_ATTEMPTS",
    "OutboxStats",
    "run_email_outbox",
)
