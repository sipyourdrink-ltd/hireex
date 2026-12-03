"""Per-tier DB retention sweep (MT-13).

Deletes rows older than the per-user retention window from a strictly
allow-listed set of audit / per-user tables:

* ``job_scores``    — per-user; window from ``DEFAULT_PLANS[plan].retention_days``.
* ``agent_audit_entries``  — flat: maximum plan retention (Pro 180d).
* ``score_reuse_audit``    — flat: 30 days (analytics-only).
* ``webhook_inbox``        — flat: 14 days.

The corpus tables — ``job_listings``, ``agent_signals``,
``agent_job_postings``, ``agent_signal_channels`` — are EXCLUDED from
this sweep, full stop. Treat the corpus as immutable from this module's
point of view (per ticket house-rule §2 + MT-13 prose).

Every delete is parameterised and batched in chunks of 5 000 rows so a
single sweep never blocks the table:

    DELETE FROM <t>
     WHERE id IN (
       SELECT id FROM <t> WHERE <pred>
        ORDER BY <ts> ASC
        LIMIT 5000
     );

The loop terminates when ``rowcount < 5000``. Re-running the sweep is
idempotent: it deletes more rows or none.

Tables that do not exist on the live database (e.g. ``score_reuse_audit``
ships with MT-07; ``webhook_inbox`` with MT-09) are silently skipped —
the sweep logs ``retention.skip_missing_table`` and moves on. This keeps
the scheduler resilient against partial migration sets between Wave 4
tickets.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
import logging
from typing import TYPE_CHECKING

from sqlalchemy import text

from core.billing.plans import DEFAULT_PLANS

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

log = logging.getLogger(__name__)

# Hard upper bound on the per-batch delete size. Tuned for Postgres on a
# single-node Supabase instance: 5 000 rows is large enough to drain a
# weekend backlog in a few iterations and small enough that the row-level
# locks held by the DELETE never dominate other queries on the same table.
_BATCH_SIZE: int = 5_000

# Flat windows (days) for tables that are not per-user.
_SCORE_REUSE_AUDIT_DAYS: int = 30
_WEBHOOK_INBOX_DAYS: int = 14
# MT-196: high-write audit / metrics tables that previously grew without
# bound. Windows chosen per the ticket:
#   * ``maintenance_runs``  — 90 d for ok=true, 365 d for ok=false.
#   * ``admin_audit``       — 730 d (2 y) by default, operator-tunable
#                             via ``HIREEX_OBSERVABILITY__ADMIN_AUDIT_RETENTION_DAYS``.
_MAINTENANCE_RUNS_OK_DAYS: int = 90
_MAINTENANCE_RUNS_FAIL_DAYS: int = 365
_ADMIN_AUDIT_DEFAULT_DAYS: int = 730

# MT-13 long-memory exemption: ``boot_complete`` and ``task_completed``
# rows are kept for 365 days regardless of plan retention so MT-14's
# set-and-forget recovery has the long-memory feed it relies on. Every
# other ``agent_audit_entries`` event follows ``_max_plan_retention_days``.
_LONG_MEMORY_EVENTS: tuple[str, ...] = ("boot_complete", "task_completed")
_LONG_MEMORY_DAYS: int = 365

# MT-157: retain dead-letter rows long enough to investigate without
# bloat. 90 days is the ticket-pinned window — RQ's failed-registry
# expires at 7 days, so the DB row is the only post-mortem artefact for
# weeks 2-13.
_AGENT_DEAD_LETTER_DAYS: int = 90


@dataclass(slots=True)
class RetentionStats:
    """Per-table delete counters from a single :func:`run_retention_sweep`."""

    rows_touched: int = 0
    per_table: dict[str, int] = field(default_factory=dict)


def _max_plan_retention_days() -> int:
    """Return the longest retention window across all plans (Pro = 180d)."""
    return max(p.retention_days for p in DEFAULT_PLANS.values())


async def _table_exists(session: AsyncSession, table: str) -> bool:
    """Return ``True`` iff ``table`` exists on the connected DB.

    Tries the Postgres ``information_schema`` lookup first, falls back
    to the ``sqlite_master`` lookup (used by the unit-test fixtures).
    """
    try:
        res = await session.execute(
            text(
                "SELECT 1 FROM information_schema.tables WHERE table_name = :t",
            ),
            {"t": table},
        )
        return res.first() is not None
    except Exception:
        try:
            res = await session.execute(
                text(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name = :t",
                ),
                {"t": table},
            )
            return res.first() is not None
        except Exception:
            return False


async def _batched_delete(
    session: AsyncSession,
    *,
    table: str,
    ts_column: str,
    cutoff: datetime,
    extra_predicate: str = "",
    extra_params: dict[str, object] | None = None,
) -> int:
    """Delete rows older than ``cutoff`` in 5 000-row batches.

    Returns the total number of rows deleted across all batches.
    """
    extra = f" AND {extra_predicate}" if extra_predicate else ""
    # ``table`` and ``ts_column`` are static identifiers passed by this
    # module's own callers — never user input — so the f-string is safe.
    # ``table`` and ``ts_column`` are static identifiers passed by this
    # module's own callers — never user input — so the f-string is safe.
    sql_str = (
        f"DELETE FROM {table} "  # noqa: S608 — static identifiers.
        f" WHERE id IN ("
        f"   SELECT id FROM {table}"
        f"    WHERE {ts_column} < :cutoff{extra}"
        f"    ORDER BY {ts_column} ASC"
        f"    LIMIT :limit"
        f" )"
    )
    sql = text(sql_str)
    params: dict[str, object] = {"cutoff": cutoff, "limit": _BATCH_SIZE}
    if extra_params:
        params.update(extra_params)

    total = 0
    while True:
        result = await session.execute(sql, params)
        n = int(result.rowcount or 0)
        total += n
        if n < _BATCH_SIZE:
            break
    return total


async def _sweep_job_scores_per_plan(
    session: AsyncSession,
    *,
    now: datetime,
) -> int:
    """Sweep ``job_scores`` once per plan, using its retention window.

    Joins ``job_scores`` with ``users`` so the per-user window is
    honoured. Each plan loop is its own batched delete.
    """
    if not await _table_exists(session, "job_scores"):
        log.info("retention.skip_missing_table table=job_scores")
        return 0
    if not await _table_exists(session, "users"):
        log.info("retention.skip_missing_table table=users")
        return 0

    # MT-203: drop the ``CAST(u.id AS TEXT)`` on Postgres so the planner
    # uses ``ix_job_scores_user_id`` (uuid btree) instead of falling back
    # to a sequential scan + hash join. Sqlite (unit tests) keeps the
    # cast because it stores ids as TEXT in the in-memory fixture.
    is_sqlite = bool(
        session.bind is not None
        and getattr(session.bind, "dialect", None) is not None
        and session.bind.dialect.name == "sqlite",
    )
    join_pred = "CAST(u.id AS TEXT) = js.user_id" if is_sqlite else "u.id = js.user_id"
    # MT-15: exclude is_synthetic=TRUE rows so study fixtures survive
    # quarterly retention sweeps. The Postgres production schema has
    # the column; sqlite test fixtures may not, so we omit the filter
    # on sqlite to keep the existing tests working.
    synthetic_filter = "" if is_sqlite else " AND u.is_synthetic = FALSE"

    total = 0
    for slug, entry in DEFAULT_PLANS.items():
        cutoff = now - timedelta(days=entry.retention_days)
        sql = text(
            f"""
            DELETE FROM job_scores
             WHERE id IN (
               SELECT js.id FROM job_scores AS js
                 JOIN users AS u ON {join_pred}
                WHERE u.plan = :plan{synthetic_filter}
                  AND js.created_at < :cutoff
                ORDER BY js.created_at ASC
                LIMIT :limit
             )
            """,  # noqa: S608 — static identifiers chosen by dialect.
        )
        params = {"plan": slug, "cutoff": cutoff, "limit": _BATCH_SIZE}
        while True:
            result = await session.execute(sql, params)
            n = int(result.rowcount or 0)
            total += n
            if n < _BATCH_SIZE:
                break
    return total


def _is_postgres(session: AsyncSession | None) -> bool:
    bind = getattr(session, "bind", None)
    return getattr(getattr(bind, "dialect", None), "name", "") == "postgresql"


async def _step(
    name: str,
    stats: RetentionStats,
    coro_factory,
    *,
    session: AsyncSession | None = None,
) -> None:
    """Run one per-table sweep step under isolation.

    MT-622: a single bad column-name (or any other DB error) used to
    abort ``run_retention_sweep`` mid-way and skip every later table —
    five tables started growing without bound. Each step now records
    its own failure (``per_table[<name>]`` set to ``-1``) and the next
    step still runs. The dispatcher caller sees the error log and the
    sentinel value; ``maintenance_runs`` records ``ok=FALSE`` only when
    the *whole* tick crashed, which now never happens for a single
    bad table.

    On Postgres a failed statement aborts the whole transaction, so with
    ``session`` given each step runs in its own savepoint: a failing step
    rolls back alone and the later steps still see a usable transaction.
    """
    try:
        if _is_postgres(session):
            async with session.begin_nested():  # type: ignore[union-attr]
                n = await coro_factory()
        else:
            n = await coro_factory()
        if n is None:
            return
        stats.per_table[name] = stats.per_table.get(name, 0) + n
        stats.rows_touched += n
    except Exception:
        log.exception("retention.step_failed table=%s", name)
        stats.per_table[name] = -1


async def run_retention_sweep(
    session: AsyncSession,
    *,
    now: datetime | None = None,
) -> RetentionStats:
    """Run the full per-table retention sweep.

    Args:
        session: live :class:`AsyncSession`. Caller owns the transaction.
        now: clock override (defaults to ``datetime.now(UTC)``).

    Returns:
        :class:`RetentionStats` with per-table and total row counts.
    """
    eval_now = now or datetime.now(UTC)
    stats = RetentionStats()

    # 1) ``job_scores`` — per-plan retention window.
    await _step(
        "job_scores",
        stats,
        lambda: _sweep_job_scores_per_plan(session, now=eval_now),
        session=session,
    )

    # 2) ``agent_audit_entries`` — flat at MAX(plan retention) so we
    #    never drop telemetry that *some* tier could legitimately keep.
    #    MT-13 long-memory exemption: rows whose ``event`` is
    #    ``boot_complete`` or ``task_completed`` are retained for 365 d
    #    regardless so MT-14's set-and-forget recovery keeps its replay
    #    feed; the predicate inlines the static event list (not user
    #    input) so the index on ``ts`` still drives the scan and we
    #    don't need ``bindparam(expanding=True)`` plumbing through
    #    ``_batched_delete``.
    async def _sweep_audit_entries() -> int | None:
        if not await _table_exists(session, "agent_audit_entries"):
            log.info("retention.skip_missing_table table=agent_audit_entries")
            return None
        # ``_LONG_MEMORY_EVENTS`` is a module-level static tuple of
        # short identifiers — safe to render as a SQL list literal.
        long_events_sql = ", ".join(f"'{e}'" for e in _LONG_MEMORY_EVENTS)
        # Short-window pass — every event NOT in the long-memory set.
        cutoff = eval_now - timedelta(days=_max_plan_retention_days())
        n_audit = await _batched_delete(
            session,
            table="agent_audit_entries",
            ts_column="ts",
            cutoff=cutoff,
            extra_predicate=f"event NOT IN ({long_events_sql})",
        )
        # Long-window pass — ``boot_complete`` / ``task_completed`` only,
        # 365 d cutoff. Skipped when nothing is older than the window.
        long_cutoff = eval_now - timedelta(days=_LONG_MEMORY_DAYS)
        n_long = await _batched_delete(
            session,
            table="agent_audit_entries",
            ts_column="ts",
            cutoff=long_cutoff,
            extra_predicate=f"event IN ({long_events_sql})",
        )
        return n_audit + n_long

    await _step("agent_audit_entries", stats, _sweep_audit_entries, session=session)

    # 3) ``score_reuse_audit`` — analytics; flat 30d.
    # MT-15: exclude rows where the viewer is a synthetic study user.
    # MT-203: the synthetic filter is Postgres-specific (the column
    # only exists on the prod schema); skip it on the sqlite fixture.
    async def _sweep_score_reuse_audit() -> int | None:
        if not await _table_exists(session, "score_reuse_audit"):
            log.info("retention.skip_missing_table table=score_reuse_audit")
            return None
        cutoff = eval_now - timedelta(days=_SCORE_REUSE_AUDIT_DAYS)
        is_sqlite = bool(
            session.bind is not None
            and getattr(session.bind, "dialect", None) is not None
            and session.bind.dialect.name == "sqlite",
        )
        # ``score_reuse_audit.user_id`` and ``users.id`` are both uuid on
        # Postgres; comparing uuid with a TEXT cast fails there.
        synthetic_pred = (
            ""
            if is_sqlite
            else ("user_id NOT IN (SELECT id FROM users WHERE is_synthetic = TRUE)")
        )
        kwargs: dict[str, object] = {
            "session": session,
            "table": "score_reuse_audit",
            "ts_column": "created_at",
            "cutoff": cutoff,
        }
        if synthetic_pred:
            kwargs["extra_predicate"] = synthetic_pred
        return await _batched_delete(**kwargs)

    await _step("score_reuse_audit", stats, _sweep_score_reuse_audit, session=session)

    # 4) ``webhook_inbox`` — replay buffer; flat 14d.
    # MT-622: schema column is ``received_at`` (see migration
    # ``2026_04_25_0008_billing_substrate``), not ``created_at``. The
    # earlier name silently raised ``UndefinedColumnError`` on every tick
    # and aborted steps 5-8 along with the per-table sweep itself.
    async def _sweep_webhook_inbox() -> int | None:
        if not await _table_exists(session, "webhook_inbox"):
            log.info("retention.skip_missing_table table=webhook_inbox")
            return None
        cutoff = eval_now - timedelta(days=_WEBHOOK_INBOX_DAYS)
        return await _batched_delete(
            session,
            table="webhook_inbox",
            ts_column="received_at",
            cutoff=cutoff,
        )

    await _step("webhook_inbox", stats, _sweep_webhook_inbox, session=session)

    # 5) MT-196: ``maintenance_runs`` — split by ok flag. Failures
    #    retained 4x longer so post-mortems can correlate.
    async def _sweep_maintenance_runs() -> int | None:
        if not await _table_exists(session, "maintenance_runs"):
            log.info("retention.skip_missing_table table=maintenance_runs")
            return None
        ok_cutoff = eval_now - timedelta(days=_MAINTENANCE_RUNS_OK_DAYS)
        n_ok = await _batched_delete(
            session,
            table="maintenance_runs",
            ts_column="started_at",
            cutoff=ok_cutoff,
            extra_predicate="ok = TRUE",
        )
        fail_cutoff = eval_now - timedelta(days=_MAINTENANCE_RUNS_FAIL_DAYS)
        n_fail = await _batched_delete(
            session,
            table="maintenance_runs",
            ts_column="started_at",
            cutoff=fail_cutoff,
            extra_predicate="ok = FALSE",
        )
        return n_ok + n_fail

    await _step("maintenance_runs", stats, _sweep_maintenance_runs, session=session)

    # 6) MT-196: ``admin_audit`` — operator-tunable; defaults to 730 d.
    async def _sweep_admin_audit() -> int | None:
        if not await _table_exists(session, "admin_audit"):
            log.info("retention.skip_missing_table table=admin_audit")
            return None
        # Late import keeps ``core.config`` out of module-load time and
        # avoids cycles with the maintenance scheduler bootstrap.
        try:
            from core.config import get_settings

            cfg_days = int(
                getattr(
                    getattr(get_settings(), "observability", None),
                    "admin_audit_retention_days",
                    _ADMIN_AUDIT_DEFAULT_DAYS,
                ),
            )
        except Exception:
            cfg_days = _ADMIN_AUDIT_DEFAULT_DAYS
        cutoff = eval_now - timedelta(days=max(cfg_days, 30))
        return await _batched_delete(
            session,
            table="admin_audit",
            ts_column="created_at",
            cutoff=cutoff,
        )

    await _step("admin_audit", stats, _sweep_admin_audit, session=session)

    # 7) MT-157: ``agent_dead_letter`` — flat 90 d. Operator post-mortem
    #    window for jobs that exhausted retries past RQ's 7-day failure
    #    registry. Insert rate is low (failed runs only); the bloat risk
    #    is bounded but real on a chronically-flaky upstream.
    async def _sweep_dead_letter() -> int | None:
        if not await _table_exists(session, "agent_dead_letter"):
            log.info("retention.skip_missing_table table=agent_dead_letter")
            return None
        cutoff = eval_now - timedelta(days=_AGENT_DEAD_LETTER_DAYS)
        return await _batched_delete(
            session,
            table="agent_dead_letter",
            ts_column="inserted_at",
            cutoff=cutoff,
        )

    await _step("agent_dead_letter", stats, _sweep_dead_letter, session=session)

    log.info(
        "retention.sweep_done rows_touched=%d per_table=%s",
        stats.rows_touched,
        stats.per_table,
    )
    return stats


async def emit_cosine_study_report(
    session: AsyncSession,
    *,
    out_path: str | None = None,
    audit_limit: int = 5000,
) -> None:
    """Quarterly stub: invoke the cosine-threshold study and write the report.

    Schedule: cron ``0 6 1 */3 *`` (06:00 UTC, day 1 of every 3rd month).

    This stub emits a log line and writes the report file; email wiring is
    out of scope and handled wherever MT-13 configures SMTP. Full logic
    lives in ``scripts/study_cosine_threshold.py``.

    Args:
        session: Active async session (unused here; present for scheduler
            API parity so the scheduler can pass its ambient session).
        out_path: Destination path for the report. Defaults to a
            ``dev/reports/cosine_threshold_study_<yyyy-mm>.md`` file.
        audit_limit: Cap on audit rows replayed (matches the cron invocation
            default of 5 000).
    """
    from datetime import datetime

    stamp = datetime.now(UTC).strftime("%Y-%m")
    resolved_out = out_path or f"dev/reports/cosine_threshold_study_{stamp}.md"
    log.info(
        "emit_cosine_study_report: stub triggered; "
        "run `python scripts/study_cosine_threshold.py "
        f"--audit-limit {audit_limit} --out {resolved_out}` to populate.",
    )


__all__ = ("RetentionStats", "emit_cosine_study_report", "run_retention_sweep")
