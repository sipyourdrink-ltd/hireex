"""APScheduler bootstrap for the in-process maintenance jobs (MT-13).

Boots inside the ``api-worker`` (RQ) process, not the API. Jobs:

    +---------------------------+----------------------+
    | retention_sweep           | daily 03:00 UTC      |
    | authorising_sweep         | daily 03:45 UTC      |
    | cost_canary               | daily 04:30 UTC      |
    | refresh_free_pool         | daily 05:00 UTC      |
    | billing_reconcile         | daily 02:00 UTC      |
    | monthly_credit_refill     | hourly :05           |
    | cap_recycler              | hourly :15           |
    | health_snapshot           | every 5 min          |
    | score_lock_sweep          | every 2 min (MT-912) |
    +---------------------------+----------------------+

MT-158 staggered the four nightly chain jobs (retention →
authorising → cost_canary → free_pool) so a slow retention sweep
cannot race the cost canary on ``model_calls``.

Every job runs through :func:`with_advisory_lock`, which:

* opens a ``maintenance_runs`` row (``ok=NULL``);
* tries ``pg_try_advisory_xact_lock(<hashtext('maint:'||name)>)``;
* on lock failure → no-op + log ``maint.skip reason=lock_held``;
* on success → run the body; finalise ``maintenance_runs`` with
  ``ok=true`` + ``rows_touched`` or ``ok=false`` + ``error`` truncated
  to 8 KiB.

Replicas of ``api-worker`` therefore never double-fire a job — a
failed lock acquire is the cooperative signal that another node is
the owner of this run.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
import logging
from typing import TYPE_CHECKING, Any

from sqlalchemy import text

from core.db.engine import lock_scope
from core.maintenance.log_tap import write_log

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from sqlalchemy.ext.asyncio import AsyncSession

log = logging.getLogger(__name__)


# ---------------------------------------------------------------------
# Job specs — single source of truth for the cron schedule.
# ---------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class JobSpec:
    """One row in :data:`JOB_SPECS` — name + cron + body + operator metadata."""

    name: str
    # ``cron`` payload for APScheduler's ``CronTrigger`` / overridable
    # in tests by the integration suite that uses an interval clock.
    hour: str | None
    minute: str | None
    second: str | None  # rare, only ``health_snapshot`` and tests.
    minute_interval: int | None  # for ``every N min`` scheduling.
    body: Callable[..., Awaitable[Any]]
    # MT-546: optional weekly cadence. ``"sun"`` constrains the cron to
    # Sundays only — used by ``techmap_resync``. ``None`` preserves the
    # legacy "every day" semantics for the existing eight jobs.
    day_of_week: str | None = None
    # MT-973: operator-grade metadata surfaced on /admin/ops. ``description``
    # is the one-liner sourced from each job's docstring (≤120 chars);
    # ``if_stops`` answers "what breaks if this stops firing for 24h".
    # Both default to "" so older specs/tests stay backward-compatible.
    description: str = ""
    if_stops: str = ""
    # MT-973: ``register_in_scheduler`` is False for jobs whose APScheduler
    # registration lives in their own module (currently only
    # ``free_pool_worker``, which uses an ``IntervalTrigger(jitter=600)``
    # — see :func:`core.maintenance.free_pool_worker.register_free_pool_job`).
    # Such specs are still emitted on /admin/ops so the operator sees one
    # complete catalogue, but :func:`start_scheduler` skips ``add_job`` for
    # them to avoid double-registration.
    register_in_scheduler: bool = True


def _job_specs() -> tuple[JobSpec, ...]:
    """Build the fixed job-spec tuple.

    Wrapped in a function so the imports of the body callables happen
    lazily — this keeps test collection cheap and lets each module's
    deferred imports (e.g. MT-14 ``capture_health_snapshot``) lazy-load.
    """
    # Imports kept lazy on purpose so test collection stays cheap and so
    # MT-14 / MT-09's optional modules can defer-load on first tick. The
    # ``noqa: PLC0415`` exemptions are deliberate.
    from core.billing.free_pool import refresh_free_pool
    from core.growth.anti_churn import run_anti_churn_sweep
    from core.maintenance.alert_dispatcher import run_alert_dispatcher
    from core.maintenance.authorising_sweep import run_authorising_sweep
    from core.maintenance.billing_reconcile import run_billing_reconcile
    from core.maintenance.caps import recycle_caps
    from core.maintenance.cost_canary import run_cost_canary
    from core.maintenance.email_outbox_worker import run_email_outbox
    from core.maintenance.free_pool_worker import run_free_pool_swap
    from core.maintenance.health_snapshot import run_health_snapshot
    from core.maintenance.monthly_credit import run_monthly_credit_refill
    from core.maintenance.retention import run_retention_sweep
    from core.maintenance.scheduler_heartbeat import run_scheduler_heartbeat
    from core.maintenance.score_locks import run_score_lock_sweep
    from core.maintenance.techmap_resync import run_techmap_resync
    from core.maintenance.verify_jobs_sweep import run_verify_jobs_sweep

    return (
        JobSpec(
            name="retention_sweep",
            hour="3",
            minute="0",
            second=None,
            minute_interval=None,
            body=run_retention_sweep,
            description=(
                "Drops job rows older than each user's retention window."
            ),
            if_stops=(
                "DB grows; score history bleeds older than the user's plan "
                "permits."
            ),
        ),
        JobSpec(
            name="cap_recycler",
            hour=None,
            minute="15",
            second=None,
            minute_interval=None,
            body=recycle_caps,
            description=(
                "Force-expires Redis daily-cap keys with broken or missing "
                "TTLs."
            ),
            if_stops=(
                "Stuck cap counters block users from new runs; quota "
                "shows full forever."
            ),
        ),
        JobSpec(
            name="billing_reconcile",
            hour="2",
            minute="0",
            second=None,
            minute_interval=None,
            body=run_billing_reconcile,
            description=(
                "Daily drift sweep against LemonSqueezy for active "
                "subscriptions."
            ),
            if_stops=(
                "Cancelled / refunded subs stay 'active' in our DB; users "
                "keep paid features after churn."
            ),
        ),
        JobSpec(
            name="monthly_credit_refill",
            hour=None,
            minute="5",
            second=None,
            minute_interval=None,
            body=run_monthly_credit_refill,
            description=(
                "Refills wallet credits and resets Pro-taster quotas on "
                "billing-cycle rollover."
            ),
            if_stops=(
                "Paying users never see their monthly credit refill; "
                "quota stays at zero past anniversary."
            ),
        ),
        JobSpec(
            name="health_snapshot",
            hour=None,
            minute=None,
            second=None,
            minute_interval=5,
            body=run_health_snapshot,
            description=(
                "Captures a fresh KPI/health sample for the admin "
                "dashboard every 5 minutes."
            ),
            if_stops=(
                "Admin dashboard freezes on its last sample; alerting "
                "loses near-real-time visibility."
            ),
        ),
        # MT-158: stagger to absorb a 30-min retention slip.
        # New schedule: retention 03:00 → authorising 03:45 →
        #               cost_canary 04:30 → free_pool 05:00.
        # The canary detects yesterday's drift; an extra hour of latency
        # is acceptable in exchange for not racing a long retention run.
        JobSpec(
            name="authorising_sweep",
            hour="3",
            minute="45",
            second=None,
            minute_interval=None,
            body=run_authorising_sweep,
            description=(
                "Resolves model_calls rows stuck in 'authorising' for "
                "more than an hour."
            ),
            if_stops=(
                "Wallet pre-holds never release; users see locked credits "
                "for failed LLM calls."
            ),
        ),
        JobSpec(
            name="cost_canary",
            hour="4",
            minute="30",
            second=None,
            minute_interval=None,
            body=run_cost_canary,
            description=(
                "Daily check that yesterday's spend stayed within the "
                "configured threshold."
            ),
            if_stops=(
                "Silent overspend; cost-runaway klaxon never fires until "
                "the next manual audit."
            ),
        ),
        JobSpec(
            name="refresh_free_pool",
            hour="5",
            minute="0",
            second=None,
            minute_interval=None,
            body=refresh_free_pool,
            description=(
                "Rebuilds the cached free-tier OR model pool for the "
                "extractor (daily nightly chain)."
            ),
            if_stops=(
                "Stale free-pool snapshot; extractor still works but may "
                "use yesterday's discarded slugs."
            ),
        ),
        # MT-195: cron failure dispatcher — runs alongside the 5-min
        # health snapshot so the operator gets push notifications
        # before the next dashboard poll surfaces the issue.
        JobSpec(
            name="alert_dispatcher",
            hour=None,
            minute=None,
            second=None,
            minute_interval=5,
            body=run_alert_dispatcher,
            description=(
                "Pushes Sentry/Slack alerts for cron jobs that failed in "
                "the recent lookback window."
            ),
            if_stops=(
                "Failed maintenance runs never page anyone; outages stay "
                "silent until the dashboard is checked."
            ),
        ),
        # MT-162: drain ``email_outbox`` once a minute. The Resend free
        # tier caps at 100 sends/day; a per-minute drain spreads the
        # load and replays transients within seconds.
        JobSpec(
            name="email_outbox",
            hour=None,
            minute=None,
            second=None,
            minute_interval=1,
            body=run_email_outbox,
            description=(
                "Drains the email_outbox table once a minute via the "
                "Resend transactional pipeline."
            ),
            if_stops=(
                "Transactional emails (login links, refunds, invoices) "
                "never deliver."
            ),
        ),
        # MT-546: weekly techmap re-pull. Sundays at 03:00 UTC,
        # before the daily retention sweep, so a stale companies_seed
        # doesn't burn 404 retries on shut-down companies all week.
        JobSpec(
            name="techmap_resync",
            hour="3",
            minute="0",
            second=None,
            minute_interval=None,
            body=run_techmap_resync,
            day_of_week="sun",
            description=(
                "Weekly Sunday re-pull of the techmap into "
                "companies_seed."
            ),
            if_stops=(
                "Stale companies_seed; shut-down companies keep burning "
                "404 retries on every score round."
            ),
        ),
        # MT-574: 1-min scheduler liveness heartbeat. Pre-fix the
        # ``maintenance_runs`` table could go silent for hours while
        # the api-worker process was wedged (every periodic job stuck
        # behind a deadlocked tick / paused on a missing module), and
        # the admin "Maintenance Flows" panel could not tell that
        # state apart from "everything ran cleanly with no rows touched".
        # The heartbeat writes one trivial row per minute so the panel
        # has a definite "process is alive" signal.
        JobSpec(
            name="scheduler_heartbeat",
            hour=None,
            minute=None,
            second=None,
            minute_interval=1,
            body=run_scheduler_heartbeat,
            description=(
                "Writes a one-row liveness ping each minute so the admin "
                "panel can prove the scheduler is alive."
            ),
            if_stops=(
                "We can't tell 'all jobs ran with zero rows' apart from "
                "'scheduler is wedged'."
            ),
        ),
        # MT-556 / MT-912: release ``job_scores.is_in_flight = true``
        # claims older than the configured threshold (5 min default
        # post-MT-912; 15 min pre-fix). Pre-MT-556 the equivalent
        # stale-claim CTE lived inline in the selection path against
        # the legacy cross-tenant ``job_listings.is_being_scored`` flag;
        # moving it out-of-band keeps the per-user-mutex selection a
        # pure read+INSERT.
        # MT-912: cadence tightened from 5 → 2 min so the cross-tenant
        # sweep window matches the new threshold. The actor-scoped
        # pre-flight unlock in ``flows/score.py`` is the synchronous
        # complement for the user who actually noticed.
        JobSpec(
            name="score_lock_sweep",
            hour=None,
            minute=None,
            second=None,
            minute_interval=2,
            body=run_score_lock_sweep,
            description=(
                "Releases stale job_scores.is_in_flight claims older "
                "than 15 minutes."
            ),
            if_stops=(
                "Stuck score-locks block re-scoring of the same job for "
                "a user; pipeline appears wedged."
            ),
        ),
        # MT-802: URL-verification sweep every 6 hours at :05. Pre-fix
        # the flow at ``flows.verify_jobs.verify_jobs`` was implemented
        # but never wired here, leaving prod with 6,590 listings and
        # 0 verified rows. The :05 minute offset keeps the sweep clear
        # of the :00 hourly chain (cap_recycler runs at :15, so :05 is
        # the unused slot inside the same hour).
        # The body adapter at
        # ``core.maintenance.verify_jobs_sweep.run_verify_jobs_sweep``
        # gates itself off when ``PYTEST_CURRENT_TEST`` is set so test
        # runs never fan out HEAD/GET probes; ``HIREEX_VERIFY_JOBS_SWEEP_ENABLED``
        # is a runtime kill-switch for maintenance windows.
        JobSpec(
            name="verify_jobs_sweep",
            hour="*/6",
            minute="5",
            second=None,
            minute_interval=None,
            body=run_verify_jobs_sweep,
            description=(
                "URL-verification sweep that probes job listings every "
                "6 hours and flags dead links."
            ),
            if_stops=(
                "Listings keep their stale verified_at; users see "
                "expired postings as fresh."
            ),
        ),
        # MT-973: documented for /admin/ops surface. Scheduler registration
        # for this body lives in
        # :func:`core.maintenance.free_pool_worker.register_free_pool_job`
        # (3 h IntervalTrigger with 10-min jitter), so we mark the spec
        # ``register_in_scheduler=False`` to avoid double-booking.
        JobSpec(
            name="free_pool_worker",
            hour=None,
            minute=None,
            second=None,
            minute_interval=180,
            body=run_free_pool_swap,
            description=(
                "Refreshes the dynamic top-5 free-tier OR model pool "
                "every 3h with 10-min jitter."
            ),
            if_stops=(
                "Extractor falls back to the MT-939 hardcoded chain "
                "(still works, just stale)."
            ),
            register_in_scheduler=False,
        ),
        # MT-928: anti-churn cadence — daily at 09:00 UTC. The hour is
        # picked so EU and US users get the email near the start of
        # their working day; the body internally feature-gates against
        # ``app_settings.anti_churn_enabled`` so the operator can leave
        # this scheduled but inactive while iterating copy.
        JobSpec(
            name="anti_churn_sweep",
            hour="9",
            minute="0",
            second=None,
            minute_interval=None,
            body=run_anti_churn_sweep,
        ),
    )


# ---------------------------------------------------------------------
# ``maintenance_runs`` audit helpers.
# ---------------------------------------------------------------------
async def _open_run_row(session: AsyncSession, name: str) -> int:
    """Insert a fresh ``maintenance_runs`` row; return its id."""
    result = await session.execute(
        text(
            "INSERT INTO maintenance_runs (name, started_at) "
            "VALUES (:name, :started) RETURNING id",
        ),
        {"name": name, "started": datetime.now(UTC)},
    )
    row = result.first()
    return int(row[0]) if row else 0


async def _close_run_row(
    session: AsyncSession,
    run_id: int,
    *,
    ok: bool,
    rows_touched: int = 0,
    error: str | None = None,
) -> None:
    """Finalise a ``maintenance_runs`` row with the outcome."""
    if not run_id:
        return
    await session.execute(
        text(
            "UPDATE maintenance_runs "
            "   SET finished_at = :finished, ok = :ok, "
            "       rows_touched = :rows, error = :err "
            " WHERE id = :id",
        ),
        {
            "finished": datetime.now(UTC),
            "ok": ok,
            "rows": rows_touched,
            "err": error[:8192] if error else None,
            "id": run_id,
        },
    )


# ---------------------------------------------------------------------
# Postgres advisory lock — replica-safe single-runner guard.
# ---------------------------------------------------------------------
@asynccontextmanager
async def pg_advisory_lock(
    session: AsyncSession,
    name: str,
) -> AsyncIterator[bool]:
    """Yield ``True`` iff ``pg_try_advisory_xact_lock`` succeeded.

    The lock is keyed on ``hashtext('maint:'||name)`` and lives for the
    duration of the current transaction (``xact`` flavour). Postgres
    releases it automatically on transaction end or session close — no
    manual cleanup required.

    Args:
        session: live :class:`AsyncSession`.
        name:    job name (``retention_sweep``, ``cap_recycler``, …).

    Yields:
        ``True``  → caller holds the lock; safe to run the body.
        ``False`` → another replica owns the run; caller should no-op.
    """
    res = await session.execute(
        text("SELECT pg_try_advisory_xact_lock(hashtext(:k)) AS got"),
        {"k": f"maint:{name}"},
    )
    got = bool(res.scalar() or False)
    try:
        yield got
    finally:
        # ``xact_lock`` releases on transaction end; nothing to do.
        pass


def _rows_touched_of(value: Any) -> int:
    """Best-effort extraction of ``rows_touched`` from a job result."""
    if value is None:
        return 0
    if isinstance(value, int):
        return value
    rows = getattr(value, "rows_touched", None)
    return int(rows) if rows is not None else 0


async def _record_failure(
    session_factory: Callable[[], Any],
    name: str,
    run_id: int,
    error: str,
) -> None:
    """Best-effort UPDATE on a *fresh* session — body's session is in
    ``PendingRollback`` state by the time we reach the failure path.

    MT-974: also taps an ``error`` row into ``maintenance_run_log`` so
    the /admin/ops drawer can surface the failure message alongside the
    automatic start/end breadcrumbs.
    """
    if not run_id:
        return
    try:
        async with session_factory() as fresh:
            await _close_run_row(
                fresh,
                run_id,
                ok=False,
                error=error,
            )
            await write_log(fresh, run_id, "error", error)
    except Exception as exc:
        log.warning(
            "maint.audit_write_failed name=%s err=%s",
            name,
            exc,
        )


async def with_advisory_lock(
    session_factory: Callable[[], Any],
    spec: JobSpec,
    /,
    **body_kwargs: Any,
) -> Any:
    """Run ``spec.body`` under a Postgres advisory-lock + audit-row wrapper.

    Args:
        session_factory: zero-arg callable that returns an async-context
            session manager (e.g. :func:`core.db.engine.get_session`).
        spec: which job to run.
        body_kwargs: forwarded to the job body.

    Returns:
        The body's return value, or ``None`` if the lock was not held.
    """

    def _resolve_body_call(spec: JobSpec, session: AsyncSession) -> Any:
        """Pick the right call-shape for this job (sync helper)."""
        if spec.name == "cap_recycler":
            if "client" not in body_kwargs:
                msg = "cap_recycler requires 'client' kwarg"
                raise RuntimeError(msg)
            return spec.body(body_kwargs["client"])
        return spec.body(session)

    run_id = 0
    try:
        async with session_factory() as session, lock_scope(session):
            # MT-580: ``lock_scope`` opens an explicit BEGIN so the
            # ``pg_try_advisory_xact_lock`` taken inside survives the
            # body. Without it, an engine in AUTOCOMMIT (pgbouncer)
            # would release the lock right after the SELECT and let
            # a sibling replica race the body.
            async with pg_advisory_lock(session, spec.name) as got:
                if not got:
                    log.info(
                        "maint.skip name=%s reason=lock_held",
                        spec.name,
                    )
                    return None
                run_id = await _open_run_row(session, spec.name)
                # MT-974: tap a "start" row into ``maintenance_run_log`` on
                # behalf of EVERY job — pre-existing job bodies (the 14+
                # listed in the ticket: scheduler_heartbeat, email_outbox,
                # score_lock_sweep, etc.) never adopted the MT-957 helper,
                # so the /admin/ops "Recent runs" drawer was empty for them.
                # Writing here covers the whole catalogue with one edit
                # instead of touching every body, and the tap shares the
                # body's transaction so a body-error rolls the breadcrumb
                # back together with the half-finished run row (the
                # post-rollback fresh-session error tap in
                # :func:`_record_failure` then surfaces the failure
                # message instead).
                await write_log(session, run_id, "info", "start")
                result = await _resolve_body_call(spec, session)
                # MT-153 guard: pg_try_advisory_xact_lock is bound to
                # the current transaction. A body that commits
                # mid-flow releases the lock and lets a sibling
                # replica race the same job. Fail loudly here instead
                # of corrupting the audit row + double-debiting cost
                # on the next replica's run.
                if not session.in_transaction():
                    msg = (
                        f"job {spec.name} committed mid-body — "
                        "advisory lock invariant broken (MT-153)"
                    )
                    raise RuntimeError(msg)
                n = _rows_touched_of(result)
                await _close_run_row(
                    session,
                    run_id,
                    ok=True,
                    rows_touched=n,
                )
                # MT-974: closing breadcrumb so the drawer always shows at
                # least two log lines for a clean run (start + end). Tail
                # message includes the rows-touched tally that operators
                # already read off ``maintenance_runs.rows_touched``, so
                # the drawer is self-contained without forcing a click
                # back into the table.
                await write_log(
                    session,
                    run_id,
                    "info",
                    f"end rows_touched={n}",
                )
                log.info(
                    "maint.ok name=%s rows_touched=%d",
                    spec.name,
                    n,
                )
                return result
    except Exception as exc:
        log.exception("maint.failed name=%s", spec.name)
        await _record_failure(
            session_factory,
            spec.name,
            run_id,
            str(exc),
        )
        raise


# ---------------------------------------------------------------------
# APScheduler bootstrap.
# ---------------------------------------------------------------------
def _build_trigger(spec: JobSpec) -> Any:
    """Return the APScheduler trigger configured for this :class:`JobSpec`."""
    # Imports inside the function so the module imports cleanly even
    # when apscheduler is missing in the test sandbox (unit tests for
    # the wrapper do not need the scheduler running).
    from apscheduler.triggers.cron import CronTrigger
    from apscheduler.triggers.interval import IntervalTrigger

    if spec.minute_interval is not None:
        return IntervalTrigger(minutes=spec.minute_interval)
    return CronTrigger(
        hour=spec.hour or "*",
        minute=spec.minute or "0",
        second=spec.second or "0",
        # MT-546: ``day_of_week`` defaults to "*" so the existing eight
        # daily jobs keep their semantics. ``"sun"`` pins techmap_resync
        # to Sundays only.
        day_of_week=spec.day_of_week or "*",
        timezone="UTC",
    )


def start_scheduler(
    *,
    session_factory: Callable[[], Any],
    redis_client: Any | None = None,
) -> Any:
    """Boot the APScheduler with all five maintenance jobs scheduled.

    Caller is the ``api-worker`` process (see
    :mod:`core.runners.run_worker`). The scheduler runs on a daemon
    thread; on SIGTERM the worker calls :func:`shutdown_scheduler`.

    Args:
        session_factory: zero-arg callable returning an async-context
            session manager (typically :func:`core.db.engine.get_session`).
        redis_client: connected ``redis.asyncio.Redis`` for the cap
            recycler. ``None`` disables the recycler with a log.

    Returns:
        The running ``AsyncIOScheduler`` instance.
    """
    from apscheduler.schedulers.asyncio import (
        AsyncIOScheduler,
    )

    sched = AsyncIOScheduler(timezone="UTC")
    for spec in _job_specs():
        # MT-973: free_pool_worker (and any other module that owns its
        # APScheduler registration) opts out via ``register_in_scheduler``
        # so we don't double-book the cron tick.
        if not spec.register_in_scheduler:
            continue
        kwargs: dict[str, Any] = {}
        if spec.name == "cap_recycler":
            if redis_client is None:
                log.info(
                    "maint.cap_recycler.skip reason=no_redis_client",
                )
                continue
            kwargs["client"] = redis_client

        async def _runner(
            spec: JobSpec = spec,
            kwargs: dict[str, Any] = kwargs,
        ) -> None:
            await with_advisory_lock(session_factory, spec, **kwargs)

        sched.add_job(
            _runner,
            trigger=_build_trigger(spec),
            id=spec.name,
            replace_existing=True,
            coalesce=True,
            max_instances=1,
            # MT-158: APScheduler drops misfires silently by default, so
            # a deploy at 03:25 would lose the 03:00 retention run with
            # no operator-visible signal. 15 min grace lets the next
            # boot pick up a recent miss; older drops still log.
            misfire_grace_time=900,
        )
        log.info("maint.scheduled name=%s", spec.name)

    # MT-941: dynamic free-tier OR model pool — every 3 h ± 10-min
    # jitter the worker pulls top-15 free models from OR, probes each
    # against three reference prompts (extractor / scorer / archetype),
    # writes a top-5 list of qualifiers to Redis. Runtime helper at
    # :func:`core.llm.free_pool.runtime.get_free_chain` reads that key
    # and falls back to the MT-939 hardcoded chain on miss / unreachable.
    # Registered via the worker's own helper so the trigger config and
    # job-id stay co-located with the implementation.
    try:
        from core.maintenance.free_pool_worker import register_free_pool_job

        register_free_pool_job(sched)
        log.info("maint.scheduled name=free_pool_worker")
    except Exception as exc:
        log.warning("maint.free_pool_worker.register_failed err=%s", exc)

    sched.start()
    log.info(
        "maintenance.scheduler.start jobs=%d",
        len(sched.get_jobs()),
    )
    return sched


def shutdown_scheduler(sched: Any, *, timeout: int = 10) -> None:
    """Gracefully stop the scheduler (called from worker SIGTERM path)."""
    try:
        sched.shutdown(wait=True)
        log.info("maintenance.scheduler.stopped timeout=%ds", timeout)
    except Exception as exc:
        log.warning("maintenance.scheduler.stop_failed err=%s", exc)


__all__ = (
    "JobSpec",
    "pg_advisory_lock",
    "shutdown_scheduler",
    "start_scheduler",
    "with_advisory_lock",
)
