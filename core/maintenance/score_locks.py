"""MT-556 / MT-953 — release stale ``job_scores.is_in_flight`` claims.

Pre-MT-556 the cross-tenant ``job_listings.is_being_scored`` lock had
a stale-claim CTE inline in :func:`flows.score._get_unscored_jobs_impl`
(MT-129 bumped the threshold from 5 to 15 min). Post-rewrite the per-
``(user, job)`` mutex on ``job_scores.is_in_flight`` does NOT have an
inline sweep — releasing stale claims would slow the hot selection
path on a multi-million row table.

Instead, this maintenance job runs every 5 minutes alongside the
existing health snapshot, scans the partial index
``idx_job_scores_in_flight``, and clears claims older than the
configured stale threshold (15 min default).
Realistic worst-case wall time for one paid scoring call is
8-12 min (primary x 2 tenacity x 30s + fallback x 2 x 30s + body
latency); 15 min is the realistic ceiling. Truly zombie rows (worker
died) drift back into the unscored queue at the next selection cycle
the sweeper has run before.

MT-953 adds the ``HIREEX_SCORE_LOCK_STALE_MINUTES`` knob so operators
can dial the threshold down (or up) without a code-deploy when an
incident-driven surge of stuck claims needs faster reclamation —
the post-MT-918 LLM-error path already routes failures through
``failed_job_ids``, but a SIGKILL / OOM-kill on the worker process
bypasses the ``finally`` unlock and the row sits ``is_in_flight=true``
for the full sweep window. Lowering the env to e.g. ``5`` reclaims those
rows in a single sweep tick. Default stays 15 min.

Logs ``score_locks.swept count=N`` per pass. ``count >= warn_threshold``
emits ``score_locks.high_release_count`` at WARNING — the alert
dispatcher (MT-195) pages the operator on that level.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import logging
import os
from typing import TYPE_CHECKING

from sqlalchemy import text

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

log = logging.getLogger(__name__)

# MT-912: lower default from 15 -> 5 min. The MT-129 quote of "8-12 min"
# was for the pre-tenacity flow; the realistic ceiling for one paid LLM
# scoring call (30 s timeout x 2 retries x 1 fallback x 2 retries + body
# latency) is ~4-5 min. The legacy 15-min threshold combined with the
# 5-min sweep cadence left zombie claims stuck for up to 20 min after a
# SIGKILL / OOM-kill -- paying users hit "I clicked Rescore, nothing
# happened" until the next sweep window. Operators can still raise the
# threshold via ``HIREEX_SCORE_LOCK_STALE_MINUTES`` for incident response.
_DEFAULT_STALE_MINUTES: int = 5
_STALE_ENV: str = "HIREEX_SCORE_LOCK_STALE_MINUTES"
_WARN_THRESHOLD: int = 50


def _stale_threshold() -> timedelta:
    """Return the stale-claim threshold, honouring the env override.

    Reads ``HIREEX_SCORE_LOCK_STALE_MINUTES`` lazily so operators can
    flip the value via container env without a process restart on the
    next sweep tick. Clamped to ``[1, 60]`` minutes — outside this
    range the value is suspect and we fall back to the 5-min default
    (post-MT-912) so a typo doesn't tank the scoring queue (too low →
    races a live worker mid-paid-call; too high → defeats the sweep's
    purpose).
    """
    raw = os.environ.get(_STALE_ENV, "").strip()
    if not raw:
        return timedelta(minutes=_DEFAULT_STALE_MINUTES)
    try:
        minutes = int(raw)
    except ValueError:
        log.warning(
            "score_locks.stale_threshold_invalid env=%s value=%r — "
            "falling back to %d-min default",
            _STALE_ENV,
            raw,
            _DEFAULT_STALE_MINUTES,
        )
        return timedelta(minutes=_DEFAULT_STALE_MINUTES)
    if minutes < 1 or minutes > 60:
        log.warning(
            "score_locks.stale_threshold_out_of_range env=%s value=%d — "
            "must be in [1, 60] minutes; falling back to %d-min default",
            _STALE_ENV,
            minutes,
            _DEFAULT_STALE_MINUTES,
        )
        return timedelta(minutes=_DEFAULT_STALE_MINUTES)
    return timedelta(minutes=minutes)


_RELEASE_STALE = text(
    """
    UPDATE job_scores
       SET is_in_flight = false,
           in_flight_started_at = NULL,
           updated_at = :now
     WHERE is_in_flight = true
       AND in_flight_started_at IS NOT NULL
       AND in_flight_started_at < :cutoff
    RETURNING id
    """,
)


@dataclass(slots=True)
class ScoreLockSweepStats:
    """Result of a single :func:`run_score_lock_sweep` pass.

    Attributes:
        rows_touched: Total ``job_scores`` rows whose ``is_in_flight``
            was flipped from ``true`` to ``false``. Acts as the alert
            signal — a non-zero count means a worker died holding the
            claim.
    """

    rows_touched: int = 0


async def run_score_lock_sweep(
    session: AsyncSession,
    *,
    now: datetime | None = None,
) -> ScoreLockSweepStats:
    """Release stale ``job_scores.is_in_flight`` claims past the threshold.

    The threshold is 15 minutes by default, overridable via the
    ``HIREEX_SCORE_LOCK_STALE_MINUTES`` env (clamped to 1-60).
    Designed to mirror :func:`core.maintenance.authorising_sweep.run_authorising_sweep`
    in shape: stateless read → bulk UPDATE → log summary. Caller (the
    scheduler wrapper :func:`core.maintenance.scheduler.with_advisory_lock`)
    commits the transaction.

    Args:
        session: live :class:`AsyncSession`. Caller owns the
            transaction.
        now: Clock override for deterministic tests; defaults to
            ``datetime.now(UTC)``.

    Returns:
        :class:`ScoreLockSweepStats` with the count of released rows.
    """
    eval_now = now or datetime.now(UTC)
    threshold = _stale_threshold()
    cutoff = eval_now - threshold

    stats = ScoreLockSweepStats()
    try:
        result = await session.execute(
            _RELEASE_STALE,
            {"cutoff": cutoff, "now": eval_now},
        )
        # Materialise the RETURNING result so the count is accurate
        # even when the dialect's ``rowcount`` lags.
        rows = result.fetchall()
        stats.rows_touched = len(rows)
    except Exception as exc:
        log.warning(
            "score_locks.sweep_failed err=%s",
            str(exc)[:200],
        )
        return stats

    log.info(
        "score_locks.swept count=%d cutoff=%s threshold_minutes=%d",
        stats.rows_touched,
        cutoff.isoformat(),
        int(threshold.total_seconds() // 60),
    )
    # MT-953: surface a paging-grade signal when a single sweep
    # reclaims more than ``_WARN_THRESHOLD`` rows. Alert dispatcher
    # (MT-195) tails the WARNING level for ``score_locks.*`` so the
    # operator gets pinged on worker instability instead of having
    # to pattern-spot the count in the routine sweep log.
    if stats.rows_touched >= _WARN_THRESHOLD:
        log.warning(
            "score_locks.high_release_count count=%d threshold_rows=%d "
            "— inspect worker stability (SIGKILL / OOM-kill?) and "
            "consider tightening %s",
            stats.rows_touched,
            _WARN_THRESHOLD,
            _STALE_ENV,
        )
    return stats


_RELEASE_STALE_FOR_USER = text(
    """
    UPDATE job_scores
       SET is_in_flight = false,
           in_flight_started_at = NULL,
           updated_at = :now
     WHERE user_id = CAST(:uid AS uuid)
       AND is_in_flight = true
       AND in_flight_started_at IS NOT NULL
       AND in_flight_started_at < :cutoff
    RETURNING id
    """,
)


async def release_stale_for_user(
    session: AsyncSession,
    *,
    user_id: str,
    now: datetime | None = None,
) -> int:
    """Release this user's own stale ``is_in_flight`` claims synchronously.

    MT-912 actor-scoped pre-flight unlock. The 5-min cron sweep is fine
    for cross-tenant cleanup, but the user who pressed "Rescore" right
    after a worker death sees "0 jobs" until the next tick — turns a
    visible 5-min wait into a 0-min one for the actor who actually
    noticed. Scoped strictly to ``user_id`` so a noisy single-user
    crash never frees another tenant's live claims.

    Caller owns commit. Reuses :func:`_stale_threshold` so the operator
    knob stays a single source of truth.

    Args:
        session: Live :class:`AsyncSession` already stamped with the
            calling user's RLS context (the UPDATE will hit the
            ``job_scores_tenant_modify`` policy).
        user_id: UUID-shaped tenant identifier.
        now: Clock override for deterministic tests.

    Returns:
        Count of claims released.
    """
    eval_now = now or datetime.now(UTC)
    cutoff = eval_now - _stale_threshold()
    try:
        result = await session.execute(
            _RELEASE_STALE_FOR_USER,
            {"uid": user_id, "cutoff": cutoff, "now": eval_now},
        )
        rows = result.fetchall()
    except Exception as exc:
        log.warning(
            "score_locks.actor_release_failed user_id=%s err=%s",
            user_id,
            str(exc)[:200],
        )
        return 0
    count = len(rows)
    if count:
        log.info(
            "score_locks.actor_released user_id=%s count=%d cutoff=%s",
            user_id,
            count,
            cutoff.isoformat(),
        )
    return count


__all__ = (
    "ScoreLockSweepStats",
    "release_stale_for_user",
    "run_score_lock_sweep",
)
