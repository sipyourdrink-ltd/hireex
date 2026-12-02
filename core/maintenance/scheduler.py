"""Clean-room maintenance job registry and Postgres advisory-lock runner."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import UTC, datetime
import logging
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from core.db.engine import lock_scope

logger = logging.getLogger("core.maintenance.scheduler")

SessionFactory = Callable[[], AbstractAsyncContextManager[AsyncSession]]


@dataclass(frozen=True, slots=True)
class JobSpec:
    """Metadata and callable for a periodic maintenance job."""

    name: str
    lock_key: int
    interval_seconds: int
    runner: Callable[..., Awaitable[Any]]


async def _run_retention(session: AsyncSession, **_kwargs: Any) -> int:
    from core.maintenance.retention import run_retention_sweep

    stats = await run_retention_sweep(session)
    return int(getattr(stats, "rows_touched", 0))


async def _run_cap_recycler(
    session: AsyncSession,
    *,
    client: Any = None,
    **_kwargs: Any,
) -> int:
    del session
    if client is None:
        from core.cache.redis_helper import cache

        await cache.connect()
        client = cache.client
    if client is None:
        return 0
    from core.maintenance.caps import recycle_caps

    stats = await recycle_caps(client)
    return int(getattr(stats, "rows_touched", 0))


async def _run_billing_reconcile(session: AsyncSession, **_kwargs: Any) -> int:
    from core.maintenance.billing_reconcile import run_billing_reconcile

    stats = await run_billing_reconcile(session)
    return int(getattr(stats, "rows_touched", 0))


async def _run_health_snapshot(session: AsyncSession, **_kwargs: Any) -> int:
    from core.maintenance.health_snapshot import run_health_snapshot

    stats = await run_health_snapshot(session)
    return int(getattr(stats, "rows_touched", 0))


async def _run_heartbeat(session: AsyncSession, **_kwargs: Any) -> int:
    from core.maintenance.scheduler_heartbeat import run_scheduler_heartbeat

    stats = await run_scheduler_heartbeat(session)
    return int(getattr(stats, "rows_touched", 0))


def job_specs() -> tuple[JobSpec, ...]:
    """Return all registered periodic maintenance jobs."""
    return (
        JobSpec(
            name="retention_sweep",
            lock_key=8_741_300_001,
            interval_seconds=24 * 3600,
            runner=_run_retention,
        ),
        JobSpec(
            name="cap_recycler",
            lock_key=8_741_300_002,
            interval_seconds=3600,
            runner=_run_cap_recycler,
        ),
        JobSpec(
            name="billing_reconcile",
            lock_key=8_741_300_003,
            interval_seconds=24 * 3600,
            runner=_run_billing_reconcile,
        ),
        JobSpec(
            name="health_snapshot",
            lock_key=8_741_300_004,
            interval_seconds=300,
            runner=_run_health_snapshot,
        ),
        JobSpec(
            name="scheduler_heartbeat",
            lock_key=8_741_300_005,
            interval_seconds=60,
            runner=_run_heartbeat,
        ),
    )


def _is_postgres(session: AsyncSession) -> bool:
    try:
        bind = session.get_bind()
        return getattr(getattr(bind, "dialect", None), "name", "") == "postgresql"
    except Exception:
        return False


async def with_advisory_lock(
    session_factory: SessionFactory,
    spec: JobSpec,
    **body_kwargs: Any,
) -> int | None:
    """Run ``spec`` under a Postgres xact advisory lock and log to ``maintenance_runs``.

    Returns ``None`` when another replica already holds the lock; otherwise
    returns the integer ``rows_touched`` reported by the job runner.
    """
    started_at = datetime.now(UTC)
    async with session_factory() as session, lock_scope(session):
        if _is_postgres(session):
            lock_row = await session.execute(
                text("SELECT pg_try_advisory_xact_lock(:key)"),
                {"key": spec.lock_key},
            )
            if not bool(lock_row.scalar()):
                logger.info("maintenance.lock_held job=%s", spec.name)
                return None

        status_str = "ok"
        error_text: str | None = None
        rows_touched = 0
        try:
            rows_touched = int(await spec.runner(session, **body_kwargs))
        except Exception as exc:
            status_str = "error"
            error_text = f"{type(exc).__name__}: {exc}"[:500]
            logger.exception("maintenance.job_failed job=%s", spec.name)
            await _record_maintenance_run(
                session,
                name=spec.name,
                started_at=started_at,
                status=status_str,
                rows_touched=0,
                error=error_text,
            )
            await session.commit()
            raise

        await _record_maintenance_run(
            session,
            name=spec.name,
            started_at=started_at,
            status=status_str,
            rows_touched=rows_touched,
            error=error_text,
        )
        await session.commit()
        return rows_touched


async def _record_maintenance_run(
    session: AsyncSession,
    *,
    name: str,
    started_at: datetime,
    status: str,
    rows_touched: int,
    error: str | None,
) -> None:
    """Best-effort insert into ``maintenance_runs`` if the table is present."""
    finished_at = datetime.now(UTC)
    try:
        await session.execute(
            text(
                "INSERT INTO maintenance_runs "
                "(name, started_at, finished_at, status, rows_touched, error) "
                "VALUES (:name, :started_at, :finished_at, :status, :rows_touched, :error)"
            ),
            {
                "name": name,
                "started_at": started_at,
                "finished_at": finished_at,
                "status": status,
                "rows_touched": rows_touched,
                "error": error,
            },
        )
    except Exception as exc:
        logger.debug("maintenance.audit_insert_skipped job=%s err=%s", name, exc)


def register_maintenance_jobs(
    scheduler: Any,
    *,
    session_factory: SessionFactory,
) -> None:
    """Attach all registered maintenance jobs to an APScheduler instance."""
    for spec in job_specs():

        async def _job_wrapper(job_spec: JobSpec = spec) -> None:
            try:
                await with_advisory_lock(session_factory, job_spec)
            except Exception:
                logger.exception("maintenance.scheduled_failed job=%s", job_spec.name)

        scheduler.add_job(
            _job_wrapper,
            trigger="interval",
            seconds=spec.interval_seconds,
            id=f"maint_{spec.name}",
            max_instances=1,
            coalesce=True,
        )
