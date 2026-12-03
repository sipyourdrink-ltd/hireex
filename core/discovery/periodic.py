"""Data-driven periodic task schedule and Postgres transaction-lease runner.

Where the table runs:

* ``api-worker`` (``python -m core.discovery.worker``): every task.
* Lite single process (``HIREEX_LITE=1``, ``api.single``): the
  maintenance-scope tasks, on a scheduler the API lifespan starts
  (:func:`start_lite_scheduler`); lite mode has no separate worker.
* ``python -m core.maintenance.run <task_id>``: one task, ad hoc.

Maintenance-scope tasks are on by default. Opt out with
``HIREEX_DISABLE_MAINTENANCE_JOBS``: ``1`` / ``true`` / ``yes`` / ``on`` /
``all`` leaves every maintenance-scope task unscheduled; a comma-separated
list of task ids (e.g. ``verify_jobs_sweep,daily_shortlist_mail``) leaves
just those unscheduled. ``HIREEX_ENABLE_MAINTENANCE_JOBS``, the former
opt-in, still works: a falsy value (``0`` / ``false`` / ``no`` / ``off``)
turns the maintenance-scope tasks off; truthy or unset keeps the default.
The CLI runs any task named on its command line regardless of these.

Each run holds a Postgres transaction-scoped advisory lock keyed on the
task's ``lease_id`` (:class:`PostgresLease`), so replicas, the lite
process and an operator CLI run never process the same task at once.
Maintenance-scope runs also stamp the RLS admin context on their session
(:func:`core.db.rls.set_session_user`), so they see every tenant's rows
even when the maintenance DSN is not a BYPASSRLS role.

The first run of each task comes ``min(period, 5 min)`` after the
scheduler starts, then every period: a daily task still runs in a
process that restarts more often than daily (a lite container on a
laptop), and nothing runs in the first minute of startup.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Collection
from contextlib import AbstractAsyncContextManager, AsyncExitStack
from datetime import UTC, datetime, timedelta
import importlib
import logging
import os
from types import TracebackType
from typing import Any, Final, Literal, TypedDict

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from core.db.engine import lock_scope

logger = logging.getLogger("core.discovery.periodic")

SessionFactory = Callable[[], AbstractAsyncContextManager[AsyncSession]]
TaskHandler = Callable[..., Awaitable[int]]
TaskScope = Literal["discovery", "maintenance"]

DISABLE_ENV: Final = "HIREEX_DISABLE_MAINTENANCE_JOBS"
LEGACY_ENABLE_ENV: Final = "HIREEX_ENABLE_MAINTENANCE_JOBS"
LITE_ENV: Final = "HIREEX_LITE"
#: Upper bound on the delay before a task's first run after startup.
FIRST_RUN_MAX_DELAY_SECONDS: Final = 300

_TRUTHY: Final = frozenset({"1", "true", "yes", "on"})
_FALSY: Final = frozenset({"0", "false", "no", "off"})

_HOUR: Final = 3600
_DAY: Final = 24 * _HOUR


class PeriodicTask(TypedDict):
    """Descriptor for one recurring background maintenance task."""

    task_id: str
    lease_id: int
    period_seconds: int
    scope: TaskScope
    execute: TaskHandler


# Declarative schedule table:
#   task_id -> (lease_id, period_seconds, module_path, entrypoint_attr, uses_redis, scope)
# Each period comes from the job module's own docstring or constants.
_SCHEDULE_TABLE: Final[dict[str, tuple[int, int, str, str, bool, TaskScope]]] = {
    # Daily per-tier retention; deletes only past each table's window.
    "retention_sweep": (
        8_741_300_001,
        _DAY,
        "core.maintenance.retention",
        "run_retention_sweep",
        False,
        "maintenance",
    ),
    # Hourly Redis cap-key TTL repair (keys past 24 h + 1 h).
    "cap_recycler": (
        8_741_300_002,
        _HOUR,
        "core.maintenance.caps",
        "recycle_caps",
        True,
        "maintenance",
    ),
    # "Runs once a day" drift detector; no-op without a billing provider.
    "billing_reconcile": (
        8_741_300_003,
        _DAY,
        "core.maintenance.billing_reconcile",
        "run_billing_reconcile",
        False,
        "maintenance",
    ),
    # "5-minute health-snapshot cron".
    "health_snapshot": (
        8_741_300_004,
        300,
        "core.maintenance.health_snapshot",
        "run_health_snapshot",
        False,
        "maintenance",
    ),
    # "1-min liveness heartbeat".
    "scheduler_heartbeat": (
        8_741_300_005,
        60,
        "core.maintenance.scheduler_heartbeat",
        "run_scheduler_heartbeat",
        False,
        "discovery",
    ),
    "alert_email_summaries": (
        8_741_300_006,
        300,
        "core.alerts.service",
        "run_due_email_summaries",
        False,
        "discovery",
    ),
    "tracked_closed_alerts": (
        8_741_300_007,
        900,
        "core.alerts.service",
        "run_tracked_closed_alerts",
        False,
        "discovery",
    ),
    # URL re-verify of enabled sources' postings, "every 6 hours" (MT-802).
    "verify_jobs_sweep": (
        8_741_300_008,
        6 * _HOUR,
        "core.maintenance.verify_jobs_sweep",
        "run_verify_jobs_sweep",
        False,
        "maintenance",
    ),
    # Stale ``job_scores.is_in_flight`` claims, "every 5 minutes" (MT-556).
    "score_lock_sweep": (
        8_741_300_009,
        300,
        "core.maintenance.score_locks",
        "run_score_lock_sweep",
        False,
        "maintenance",
    ),
    # "Weekly techmap re-pull"; skips when the source directory is absent.
    "techmap_resync": (
        8_741_300_010,
        7 * _DAY,
        "core.maintenance.techmap_resync",
        "run_techmap_resync",
        False,
        "maintenance",
    ),
    # Cron-failure alerter: "every 5 min run", 30-minute lookback (MT-195).
    "alert_dispatcher": (
        8_741_300_011,
        300,
        "core.maintenance.alert_dispatcher",
        "run_alert_dispatcher",
        False,
        "maintenance",
    ),
    # Outbox drain, "the scheduler running once a minute" (MT-162).
    "email_outbox": (
        8_741_300_012,
        60,
        "core.maintenance.email_outbox_worker",
        "run_email_outbox",
        False,
        "maintenance",
    ),
    # Daily digest backstop ("once a day"); 20 h per-user cap (MT-637).
    "daily_shortlist_mail": (
        8_741_300_013,
        _DAY,
        "core.maintenance.daily_shortlist_mail",
        "run_daily_shortlist_mail",
        False,
        "maintenance",
    ),
    # Scheduled permanent purge of accounts past their deletion undo window.
    "expired_user_purge": (
        8_741_300_014,
        300,
        "core.admin.operator_service",
        "run_expired_user_purge",
        False,
        "maintenance",
    ),
}


class TaskMeta(TypedDict):
    """Human-readable purpose and user-key safety metadata for a scheduled job."""

    purpose: str
    uses_user_key: bool


TASK_METADATA: Final[dict[str, TaskMeta]] = {
    "retention_sweep": {
        "purpose": "Deletes expired history rows past each table's configured retention window.",
        "uses_user_key": False,
    },
    "cap_recycler": {
        "purpose": "Repairs expiry times on stale rate-limit keys stored in Redis.",
        "uses_user_key": False,
    },
    "billing_reconcile": {
        "purpose": "Checks background account sync consistency (no-op when disabled).",
        "uses_user_key": False,
    },
    "health_snapshot": {
        "purpose": "Records a periodic system health snapshot for operator diagnostics.",
        "uses_user_key": False,
    },
    "scheduler_heartbeat": {
        "purpose": "Writes a one-minute heartbeat confirming the background scheduler is alive.",
        "uses_user_key": False,
    },
    "alert_email_summaries": {
        "purpose": "Sends opted-in notification email summaries using the operator's mail server.",
        "uses_user_key": False,
    },
    "tracked_closed_alerts": {
        "purpose": "Notifies opted-in users when a posting they are tracking is archived.",
        "uses_user_key": False,
    },
    "verify_jobs_sweep": {
        "purpose": "Re-checks live job posting URLs and archives listings that have closed.",
        "uses_user_key": False,
    },
    "score_lock_sweep": {
        "purpose": "Releases stale in-flight scoring locks left behind by interrupted runs.",
        "uses_user_key": False,
    },
    "techmap_resync": {
        "purpose": "Refreshes the local company directory from disk when source files are present.",
        "uses_user_key": False,
    },
    "alert_dispatcher": {
        "purpose": "Reviews recent background job failures and records operator alerts.",
        "uses_user_key": False,
    },
    "email_outbox": {
        "purpose": "Drains queued operator emails from the outgoing mail outbox.",
        "uses_user_key": False,
    },
    "daily_shortlist_mail": {
        "purpose": "Sends scheduled daily shortlist digests using the operator's mail server.",
        "uses_user_key": False,
    },
    "expired_user_purge": {
        "purpose": "Permanently removes accounts whose deletion undo window has ended.",
        "uses_user_key": False,
    },
    "user_scheduled_discovery": {
        "purpose": "Runs each user's scheduled discovery and scoring on their own configured keys.",
        "uses_user_key": True,
    },
}


async def is_task_enabled_in_db(session: AsyncSession, task_id: str) -> bool:
    """Return False when an operator disabled ``task_id`` in ``background_job_controls``.

    Defaults to True when the control table or row does not exist yet. On
    PostgreSQL, wraps the read in :func:`pg_admin_rls_scope` so it works under
    a ``NOBYPASSRLS`` role without relying on ``BYPASSRLS``.
    """
    from core.db.rls import pg_admin_rls_scope

    try:
        async with pg_admin_rls_scope(session):
            row = (
                await session.execute(
                    text(
                        "SELECT enabled FROM background_job_controls WHERE task_id = :tid"
                    ),
                    {"tid": task_id},
                )
            ).first()
        if row is None:
            return True
        return bool(row[0])
    except Exception as exc:
        msg = str(exc).lower()
        if "no such table" in msg or "does not exist" in msg:
            return True
        logger.warning(
            "periodic.control_read_failed task_id=%s err=%s", task_id, exc
        )
        return False


def _make_handler(
    module_path: str,
    entrypoint_attr: str,
    *,
    uses_redis: bool,
) -> TaskHandler:
    """Create a lazy-importing coroutine adapter for one schedule table entry."""

    async def _invoke(
        session: AsyncSession,
        *,
        client: Any = None,
        **_kwargs: Any,
    ) -> int:
        module = importlib.import_module(module_path)
        fn = getattr(module, entrypoint_attr)
        if uses_redis:
            del session
            if client is None:
                from core.cache.redis_helper import cache

                await cache.connect()
                client = cache.client
            if client is None:
                return 0
            stats = await fn(client)
        else:
            stats = await fn(session)
        if isinstance(stats, int):
            return stats
        return int(getattr(stats, "rows_touched", 0))

    return _invoke


def _env_value(name: str) -> str:
    return os.environ.get(name, "").strip().lower()


def maintenance_jobs_enabled() -> bool:
    """Whether maintenance-scope tasks are scheduled (default: yes)."""
    if _env_value(DISABLE_ENV) in _TRUTHY | {"all"}:
        return False
    return _env_value(LEGACY_ENABLE_ENV) not in _FALSY


def disabled_task_ids() -> frozenset[str]:
    """Task ids listed in ``HIREEX_DISABLE_MAINTENANCE_JOBS`` (any scope)."""
    tokens = {
        token.strip()
        for token in _env_value(DISABLE_ENV).replace(";", ",").split(",")
        if token.strip()
    }
    named = frozenset(tokens - _TRUTHY - _FALSY - {"all"})
    unknown = sorted(named - _SCHEDULE_TABLE.keys())
    if unknown:
        logger.warning("periodic.disable_unknown_task ids=%s", ",".join(unknown))
    return named


def load_periodic_tasks(*, include_maintenance: bool = True) -> list[PeriodicTask]:
    """Materialize periodic tasks from the declarative schedule table.

    Ignores the opt-out environment (the CLI lists and runs every task);
    :func:`scheduled_periodic_tasks` applies it. Pass
    ``include_maintenance=False`` to keep discovery-scope tasks only.
    """
    tasks: list[PeriodicTask] = []
    for task_id, (
        lease_id,
        period_seconds,
        module_path,
        attr,
        uses_redis,
        scope,
    ) in _SCHEDULE_TABLE.items():
        if not include_maintenance and scope == "maintenance":
            continue
        tasks.append(
            PeriodicTask(
                task_id=task_id,
                lease_id=lease_id,
                period_seconds=period_seconds,
                scope=scope,
                execute=_make_handler(module_path, attr, uses_redis=uses_redis),
            )
        )
    return tasks


def scheduled_periodic_tasks(
    *,
    include_maintenance: bool | None = None,
    scopes: Collection[TaskScope] | None = None,
) -> list[PeriodicTask]:
    """Tasks a scheduler should register, after the opt-out environment.

    Args:
        include_maintenance: ``None`` (default) follows
            :func:`maintenance_jobs_enabled`; ``True`` / ``False`` override it.
        scopes: Restrict to these scopes (``None``: every scope).
    """
    allow_maint = (
        maintenance_jobs_enabled()
        if include_maintenance is None
        else include_maintenance
    )
    disabled = disabled_task_ids()
    return [
        task
        for task in load_periodic_tasks(include_maintenance=allow_maint)
        if task["task_id"] not in disabled
        and (scopes is None or task["scope"] in scopes)
    ]


def first_run_delay_seconds(period_seconds: int) -> int:
    """Seconds from scheduler start to a task's first run."""
    return min(int(period_seconds), FIRST_RUN_MAX_DELAY_SECONDS)


def _dialect_is_postgres(session: AsyncSession) -> bool:
    try:
        bind = session.get_bind()
        return getattr(getattr(bind, "dialect", None), "name", "") == "postgresql"
    except Exception:
        return False


class PostgresLease:
    """Async context manager acquiring a transaction-scoped Postgres advisory lock.

    When entered, opens a DB session inside ``lock_scope`` and attempts
    ``pg_try_advisory_xact_lock(:lease_id)`` (non-blocking). Callers check
    ``lease.acquired`` before executing work and set ``lease.rows_touched``.
    With ``rls_admin=True`` the session carries the RLS admin context for
    the run and is cleared on exit.

    On a clean exit the body's work and an ``ok`` audit row in
    ``maintenance_runs`` commit together. When the body raises, its work is
    rolled back (a job either completes or leaves no partial change) and an
    error audit row is committed on its own. The audit insert runs in a
    savepoint, so a missing ``maintenance_runs`` table never undoes the work.
    """

    def __init__(
        self,
        session_factory: SessionFactory,
        task_id: str,
        lease_id: int,
        *,
        rls_admin: bool = False,
    ) -> None:
        self._session_factory = session_factory
        self._task_id = task_id
        self._lease_id = lease_id
        self._rls_admin = rls_admin
        self._rls_stamped = False
        self._stack: AsyncExitStack | None = None
        self._started_at: datetime = datetime.now(UTC)
        self.session: AsyncSession | None = None
        self.acquired: bool = False
        self.rows_touched: int = 0

    async def __aenter__(self) -> PostgresLease:
        self._started_at = datetime.now(UTC)
        stack = AsyncExitStack()
        self._stack = stack
        try:
            session = await stack.enter_async_context(self._session_factory())
            await stack.enter_async_context(lock_scope(session))
            self.session = session

            if _dialect_is_postgres(session):
                row = await session.execute(
                    text("SELECT pg_try_advisory_xact_lock(:lease_id)"),
                    {"lease_id": self._lease_id},
                )
                self.acquired = bool(row.scalar())
                if not self.acquired:
                    logger.info("periodic.lease_contended task=%s", self._task_id)
                elif self._rls_admin:
                    from core.db.rls import set_session_user

                    await set_session_user(session, None, is_admin=True)
                    self._rls_stamped = True
            else:
                self.acquired = True
        except BaseException:
            await stack.aclose()
            self._stack = None
            raise
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        _tb: TracebackType | None,
    ) -> Literal[False]:
        try:
            if self.acquired and self.session is not None:
                if exc is not None:
                    logger.error(
                        "periodic.task_failed task=%s", self._task_id, exc_info=exc
                    )
                    try:
                        await self.session.rollback()
                        await self._write_audit(
                            self.session,
                            ok=False,
                            rows_touched=0,
                            error=f"{type(exc).__name__}: {exc}"[:500],
                        )
                        await self.session.commit()
                    except Exception as audit_exc:
                        # Keep the body's exception as the one that propagates.
                        logger.warning(
                            "periodic.error_audit_failed task=%s err=%s",
                            self._task_id,
                            audit_exc,
                        )
                else:
                    await self._write_audit(
                        self.session,
                        ok=True,
                        rows_touched=self.rows_touched,
                        error=None,
                    )
                    await self.session.commit()
        finally:
            if self._rls_stamped and self.session is not None:
                from core.db.rls import clear_session_user

                await clear_session_user(self.session)
                self._rls_stamped = False
            if self._stack is not None:
                await self._stack.aclose()
                self._stack = None
            self.session = None
        return False

    async def _write_audit(
        self,
        session: AsyncSession,
        *,
        ok: bool,
        rows_touched: int,
        error: str | None,
    ) -> None:
        """Best-effort insert into ``maintenance_runs`` when that table exists."""
        finished_at = datetime.now(UTC)
        stmt = text(
            "INSERT INTO maintenance_runs "
            "(name, started_at, finished_at, ok, rows_touched, error) "
            "VALUES (:name, :started_at, :finished_at, :ok, :rows_touched, :error)"
        )
        params = {
            "name": self._task_id,
            "started_at": self._started_at,
            "finished_at": finished_at,
            "ok": ok,
            "rows_touched": rows_touched,
            "error": error,
        }
        try:
            if _dialect_is_postgres(session):
                async with session.begin_nested():
                    await session.execute(stmt, params)
            else:
                await session.execute(stmt, params)
        except Exception as audit_exc:
            logger.debug(
                "periodic.audit_insert_skipped task=%s err=%s",
                self._task_id,
                audit_exc,
            )


async def run_periodic_task(
    session_factory: SessionFactory,
    task: PeriodicTask,
    *,
    check_db_enabled: bool = False,
    **extra: Any,
) -> int | None:
    """Execute ``task`` exclusively under ``PostgresLease``.

    Returns ``None`` when another replica holds the lease or when
    ``check_db_enabled=True`` and the task has been disabled by an operator;
    otherwise returns the integer count of touched rows.
    """
    async with PostgresLease(
        session_factory,
        task["task_id"],
        task["lease_id"],
        rls_admin=task["scope"] == "maintenance",
    ) as lease:
        if not lease.acquired or lease.session is None:
            return None
        if check_db_enabled and not await is_task_enabled_in_db(
            lease.session, task["task_id"]
        ):
            lease.acquired = False
            logger.info("periodic.skipped_disabled task=%s", task["task_id"])
            return None
        touched = int(await task["execute"](lease.session, **extra))
        lease.rows_touched = touched
        return touched


def attach_periodic_tasks(
    scheduler: Any,
    *,
    session_factory: SessionFactory,
    include_maintenance: bool | None = None,
    scopes: Collection[TaskScope] | None = None,
    now: datetime | None = None,
) -> list[str]:
    """Register periodic tasks on APScheduler; return the registered task ids.

    Maintenance-scope tasks are included by default; the opt-out
    environment (module docstring) or ``include_maintenance=False``
    leaves them out. ``scopes`` restricts registration to those scopes.
    """
    start = now or datetime.now(UTC)
    registered: list[str] = []
    for task in scheduled_periodic_tasks(
        include_maintenance=include_maintenance, scopes=scopes
    ):

        async def _scheduled_entry(entry: PeriodicTask = task) -> None:
            try:
                await run_periodic_task(
                    session_factory,
                    entry,
                    check_db_enabled=True,
                )
            except Exception:
                logger.exception("periodic.scheduled_failed task=%s", entry["task_id"])

        scheduler.add_job(
            _scheduled_entry,
            trigger="interval",
            seconds=task["period_seconds"],
            id=f"periodic_{task['task_id']}",
            max_instances=1,
            coalesce=True,
            next_run_time=start
            + timedelta(seconds=first_run_delay_seconds(task["period_seconds"])),
        )
        registered.append(task["task_id"])
    logger.info("periodic.registered tasks=%s", ",".join(registered) or "-")
    return registered


def lite_mode_enabled() -> bool:
    """Whether this process is the lite single process (``HIREEX_LITE=1``)."""
    return _env_value(LITE_ENV) in _TRUTHY


def start_lite_scheduler(session_factory: SessionFactory | None = None) -> Any | None:
    """Start the maintenance-scope tasks inside the lite single process.

    Call from a running event loop (the API lifespan). Returns the started
    ``AsyncIOScheduler`` (shut it down on exit), or ``None`` outside lite
    mode, when maintenance tasks are switched off, or when none is left
    after the per-task opt-out.
    """
    if not lite_mode_enabled() or not maintenance_jobs_enabled():
        return None
    from apscheduler.schedulers.asyncio import AsyncIOScheduler

    if session_factory is None:
        from core.db.engine import get_maintenance_session

        session_factory = get_maintenance_session
    scheduler = AsyncIOScheduler(timezone="UTC")
    registered = attach_periodic_tasks(
        scheduler,
        session_factory=session_factory,
        include_maintenance=True,
        scopes=("maintenance",),
    )
    if not registered:
        return None
    scheduler.start()
    logger.info("periodic.lite_scheduler_started tasks=%d", len(registered))
    return scheduler
