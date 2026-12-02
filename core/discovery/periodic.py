"""Data-driven periodic task schedule and Postgres transaction-lease runner."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager, AsyncExitStack
from datetime import UTC, datetime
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


class PeriodicTask(TypedDict):
    """Descriptor for one recurring background maintenance task."""

    task_id: str
    lease_id: int
    period_seconds: int
    scope: TaskScope
    execute: TaskHandler


# Declarative schedule table:
#   task_id -> (lease_id, period_seconds, module_path, entrypoint_attr, uses_redis, scope)
_SCHEDULE_TABLE: Final[dict[str, tuple[int, int, str, str, bool, TaskScope]]] = {
    "retention_sweep": (
        8_741_300_001,
        24 * 3600,
        "core.maintenance.retention",
        "run_retention_sweep",
        False,
        "maintenance",
    ),
    "cap_recycler": (
        8_741_300_002,
        3600,
        "core.maintenance.caps",
        "recycle_caps",
        True,
        "maintenance",
    ),
    "billing_reconcile": (
        8_741_300_003,
        24 * 3600,
        "core.maintenance.billing_reconcile",
        "run_billing_reconcile",
        False,
        "maintenance",
    ),
    "health_snapshot": (
        8_741_300_004,
        300,
        "core.maintenance.health_snapshot",
        "run_health_snapshot",
        False,
        "maintenance",
    ),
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
}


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


def _maintenance_opt_in_enabled() -> bool:
    raw = os.environ.get("HIREEX_ENABLE_MAINTENANCE_JOBS", "").strip().lower()
    return raw in {"1", "true", "yes", "on"}


def load_periodic_tasks(*, include_maintenance: bool = True) -> list[PeriodicTask]:
    """Materialize periodic tasks from the declarative schedule table.

    Pass ``include_maintenance=False`` to restrict scheduling to discovery-scope
    tasks (the default for ``api-worker`` unless ``HIREEX_ENABLE_MAINTENANCE_JOBS``
    is explicitly enabled).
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
    On exit, best-effort writes an audit entry to ``maintenance_runs`` and
    commits the transaction when the lease was acquired.
    """

    def __init__(
        self,
        session_factory: SessionFactory,
        task_id: str,
        lease_id: int,
    ) -> None:
        self._session_factory = session_factory
        self._task_id = task_id
        self._lease_id = lease_id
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
                    logger.exception("periodic.task_failed task=%s", self._task_id)
                    await self._write_audit(
                        self.session,
                        status="error",
                        rows_touched=0,
                        error=f"{type(exc).__name__}: {exc}"[:500],
                    )
                else:
                    await self._write_audit(
                        self.session,
                        status="ok",
                        rows_touched=self.rows_touched,
                        error=None,
                    )
                await self.session.commit()
        finally:
            if self._stack is not None:
                await self._stack.aclose()
                self._stack = None
            self.session = None
        return False

    async def _write_audit(
        self,
        session: AsyncSession,
        *,
        status: str,
        rows_touched: int,
        error: str | None,
    ) -> None:
        """Best-effort insert into ``maintenance_runs`` when that table exists."""
        finished_at = datetime.now(UTC)
        try:
            await session.execute(
                text(
                    "INSERT INTO maintenance_runs "
                    "(name, started_at, finished_at, status, rows_touched, error) "
                    "VALUES (:name, :started_at, :finished_at, :status, :rows_touched, :error)"
                ),
                {
                    "name": self._task_id,
                    "started_at": self._started_at,
                    "finished_at": finished_at,
                    "status": status,
                    "rows_touched": rows_touched,
                    "error": error,
                },
            )
        except Exception as audit_exc:
            logger.debug(
                "periodic.audit_insert_skipped task=%s err=%s",
                self._task_id,
                audit_exc,
            )


async def run_periodic_task(
    session_factory: SessionFactory,
    task: PeriodicTask,
    **extra: Any,
) -> int | None:
    """Execute ``task`` exclusively under ``PostgresLease``.

    Returns ``None`` when another replica holds the lease; otherwise returns
    the integer count of touched rows.
    """
    async with PostgresLease(session_factory, task["task_id"], task["lease_id"]) as lease:
        if not lease.acquired or lease.session is None:
            return None
        touched = int(await task["execute"](lease.session, **extra))
        lease.rows_touched = touched
        return touched


def attach_periodic_tasks(
    scheduler: Any,
    *,
    session_factory: SessionFactory,
    include_maintenance: bool | None = None,
) -> None:
    """Register periodic tasks on APScheduler.

    By default, ``api-worker`` registers only discovery-scope periodic tasks;
    set ``HIREEX_ENABLE_MAINTENANCE_JOBS=1`` (or pass ``include_maintenance=True``)
    to opt into legacy maintenance sweeps.
    """
    allow_maint = (
        _maintenance_opt_in_enabled()
        if include_maintenance is None
        else include_maintenance
    )
    for task in load_periodic_tasks(include_maintenance=allow_maint):

        async def _scheduled_entry(entry: PeriodicTask = task) -> None:
            try:
                await run_periodic_task(session_factory, entry)
            except Exception:
                logger.exception("periodic.scheduled_failed task=%s", entry["task_id"])

        scheduler.add_job(
            _scheduled_entry,
            trigger="interval",
            seconds=task["period_seconds"],
            id=f"periodic_{task['task_id']}",
            max_instances=1,
            coalesce=True,
        )
