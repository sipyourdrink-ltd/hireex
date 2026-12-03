"""Postgres-backed background worker and schedule dispatcher for discovery runs.

Uses PostgreSQL transaction-scoped advisory locks (``pg_try_advisory_xact_lock``)
to coordinate schedule ticks and ``FOR UPDATE SKIP LOCKED`` to claim queued
attempts safely across worker replicas. Falls back cleanly on SQLite for offline
unit and integration tests.

Entry point:
    python -m core.discovery.worker
"""

from __future__ import annotations

import asyncio
from contextlib import suppress
from datetime import UTC, datetime, timedelta
import logging
import signal
import sys
from typing import Any
from uuid import UUID

from sqlalchemy import asc, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from core.db.engine import get_maintenance_session, lock_scope
from core.discovery.executor import (
    AdapterLoader,
    PostIngestHook,
    PostingSaver,
    SessionFactory,
    execute_attempt,
)
from core.discovery.models import (
    AttemptPhase,
    DiscoveryAttempt,
    DiscoverySchedule,
    TriggerKind,
)
from core.discovery.service import (
    DEFAULT_LEASE_SECONDS,
    enqueue_attempt,
    reclaim_stale_attempts,
)

logger = logging.getLogger("core.discovery.worker")

# Stable 64-bit advisory lock key dedicated to discovery schedule evaluation.
_SCHEDULE_TICK_LOCK_KEY: int = 8_741_202_601


def _is_postgres(session: AsyncSession) -> bool:
    try:
        bind = session.get_bind()
        return getattr(getattr(bind, "dialect", None), "name", "") == "postgresql"
    except Exception:
        return False


async def _try_advisory_xact_lock(session: AsyncSession, key: int) -> bool:
    """Acquire a Postgres xact advisory lock; always True on non-Postgres."""
    if not _is_postgres(session):
        return True
    res = await session.execute(
        text("SELECT pg_try_advisory_xact_lock(:k)"),
        {"k": key},
    )
    return bool(res.scalar())


async def is_discovery_paused(session: AsyncSession) -> bool:
    """Return True when an administrator paused starting new discovery runs."""
    from core.db.rls import pg_admin_rls_scope

    try:
        async with pg_admin_rls_scope(session):
            row = (
                await session.execute(
                    text("SELECT paused FROM discovery_control_state WHERE id = 1")
                )
            ).first()
        return bool(row[0]) if row is not None else False
    except Exception as exc:
        msg = str(exc).lower()
        if "no such table" in msg or "does not exist" in msg:
            return False
        logger.warning("discovery.pause_check_failed err=%s", exc)
        return True


async def _inactive_user_ids(session: AsyncSession) -> set[UUID]:
    """Return user IDs that are deactivated or scheduled for deletion."""
    from core.db.rls import pg_admin_rls_scope

    try:
        sql = text(
            "SELECT user_id FROM user_admin_states "
            "WHERE deactivated_at IS NOT NULL OR pending_delete_at IS NOT NULL"
        )
        async with pg_admin_rls_scope(session):
            rows = (await session.execute(sql)).all()
        out: set[UUID] = set()
        for (raw_uid,) in rows:
            if raw_uid is not None:
                out.add(raw_uid if isinstance(raw_uid, UUID) else UUID(str(raw_uid)))
    except Exception as exc:
        msg = str(exc).lower()
        if "no such table" in msg or "does not exist" in msg:
            return set()
        raise
    else:
        return out


async def enqueue_due_scheduled_attempts(
    session: AsyncSession,
    *,
    now: datetime | None = None,
) -> list[UUID]:
    """Find enabled schedules whose ``next_due_at`` has arrived and queue attempts."""
    ts = now or datetime.now(UTC)
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=UTC)

    from core.discovery.periodic import is_task_enabled_in_db

    if not await is_task_enabled_in_db(session, "user_scheduled_discovery"):
        return []

    async with lock_scope(session):
        acquired = await _try_advisory_xact_lock(session, _SCHEDULE_TICK_LOCK_KEY)
        if not acquired:
            return []

        await reclaim_stale_attempts(session, now=ts)
        inactive_uids = await _inactive_user_ids(session)

        stmt = select(DiscoverySchedule).where(
            DiscoverySchedule.enabled.is_(True),
            (DiscoverySchedule.next_due_at.is_(None))
            | (DiscoverySchedule.next_due_at <= ts),
        )
        due_schedules = list((await session.execute(stmt)).scalars().all())
        enqueued_ids: list[UUID] = []

        for sched in due_schedules:
            if sched.user_id in inactive_uids:
                continue
            attempt, created = await enqueue_attempt(
                session,
                sched.user_id,
                trigger_kind=TriggerKind.SCHEDULED,
                now=ts,
            )
            sched.next_due_at = ts + timedelta(minutes=sched.cadence_minutes)
            sched.updated_at = ts
            if created:
                enqueued_ids.append(attempt.id)

        await session.flush()
        return enqueued_ids


async def claim_next_queued_attempt(
    session: AsyncSession,
    *,
    now: datetime | None = None,
    lease_seconds: int = DEFAULT_LEASE_SECONDS,
) -> UUID | None:
    """Atomically claim the oldest queued attempt and establish its worker lease."""
    ts = now or datetime.now(UTC)
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=UTC)

    await reclaim_stale_attempts(session, now=ts, lease_seconds=lease_seconds)

    if await is_discovery_paused(session):
        return None

    stmt = (
        select(DiscoveryAttempt)
        .where(DiscoveryAttempt.phase == AttemptPhase.QUEUED.value)
        .order_by(asc(DiscoveryAttempt.queued_at), asc(DiscoveryAttempt.id))
        .limit(1)
    )
    if _is_postgres(session):
        stmt = stmt.with_for_update(skip_locked=True)

    attempt = (await session.execute(stmt)).scalar_one_or_none()
    if attempt is None:
        return None

    attempt.phase = AttemptPhase.ACTIVE.value
    attempt.started_at = ts
    attempt.heartbeat_at = ts
    attempt.lease_expires_at = ts + timedelta(seconds=lease_seconds)
    await session.flush()
    return attempt.id


def _default_post_ingest_hook(session_factory: SessionFactory) -> PostIngestHook:
    """Build the default posting-fields structuring hook for discovery runs (B9-1)."""
    from core.posting_fields.service import make_discovery_post_ingest_hook

    inner = make_discovery_post_ingest_hook(session_factory)

    async def _safe_hook(
        user_id: UUID,
        listings: list[Any],
        tracker: Any,
        log_event: Any,
    ) -> None:
        from sqlalchemy.exc import OperationalError, ProgrammingError

        try:
            await inner(user_id, listings, tracker, log_event)
        except (OperationalError, ProgrammingError) as exc:
            # Isolated unit databases without posting_field_records still run cleanly.
            if "no such table" in str(exc).lower() or "does not exist" in str(exc).lower():
                logger.debug("discovery.post_ingest_table_missing err=%s", exc)
                return
            raise

    return _safe_hook


async def run_worker_iteration(
    session_factory: SessionFactory,
    *,
    adapter_loader: AdapterLoader | None = None,
    posting_saver: PostingSaver | None = None,
    post_ingest_hook: PostIngestHook | None = None,
    now: datetime | None = None,
) -> UUID | None:
    """Evaluate due schedules once and process up to one queued attempt."""
    async with session_factory() as session:
        await enqueue_due_scheduled_attempts(session, now=now)
        await session.commit()

    async with session_factory() as session:
        claimed_id = await claim_next_queued_attempt(session)
        claimed_trigger: str | None = None
        if claimed_id is not None:
            claimed_row = await session.get(DiscoveryAttempt, claimed_id)
            claimed_trigger = claimed_row.trigger_kind if claimed_row is not None else None
        await session.commit()

    if claimed_id is None:
        return None

    # Admin-initiated collection runs never invoke LLM structuring or any user key.
    if claimed_trigger == TriggerKind.ADMIN_COLLECT.value:
        hook = None
    else:
        hook = (
            post_ingest_hook
            if post_ingest_hook is not None
            else _default_post_ingest_hook(session_factory)
        )
    await execute_attempt(
        session_factory,
        claimed_id,
        adapter_loader=adapter_loader,
        posting_saver=posting_saver,
        post_ingest_hook=hook,
    )
    return claimed_id


async def run_worker_forever(
    *,
    poll_interval_seconds: float = 2.0,
    schedule_interval_seconds: float = 60.0,
    session_factory: SessionFactory = get_maintenance_session,
) -> None:
    """Long-running worker process for the ``api-worker`` container."""
    from apscheduler.schedulers.asyncio import AsyncIOScheduler

    from core.discovery.periodic import attach_periodic_tasks

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop_event.set)

    scheduler = AsyncIOScheduler(timezone="UTC")

    async def _schedule_tick() -> None:
        try:
            async with session_factory() as session:
                ids = await enqueue_due_scheduled_attempts(session)
                await session.commit()
            if ids:
                logger.info("discovery.scheduler.enqueued count=%d", len(ids))
        except Exception:
            logger.exception("discovery.scheduler.tick_failed")

    scheduler.add_job(
        _schedule_tick,
        trigger="interval",
        seconds=max(5.0, schedule_interval_seconds),
        id="discovery_schedule_tick",
        max_instances=1,
        coalesce=True,
    )
    attach_periodic_tasks(scheduler, session_factory=session_factory)
    scheduler.start()
    logger.info("discovery.worker.started poll_interval=%.1fs", poll_interval_seconds)

    try:
        while not stop_event.is_set():
            claimed_id: UUID | None = None
            try:
                async with session_factory() as session:
                    claimed_id = await claim_next_queued_attempt(session)
                    claimed_trigger = None
                    if claimed_id is not None:
                        claimed_row = await session.get(DiscoveryAttempt, claimed_id)
                        claimed_trigger = (
                            claimed_row.trigger_kind
                            if claimed_row is not None
                            else None
                        )
                    await session.commit()
                if claimed_id is not None:
                    hook = (
                        None
                        if claimed_trigger == TriggerKind.ADMIN_COLLECT.value
                        else _default_post_ingest_hook(session_factory)
                    )
                    await execute_attempt(
                        session_factory,
                        claimed_id,
                        post_ingest_hook=hook,
                    )
                    continue
            except Exception:
                logger.exception("discovery.worker.loop_error")

            with suppress(TimeoutError):
                await asyncio.wait_for(stop_event.wait(), timeout=poll_interval_seconds)
    finally:
        scheduler.shutdown(wait=False)
        logger.info("discovery.worker.stopped")


def main() -> int:
    """CLI entry point for ``python -m core.discovery.worker``."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    asyncio.run(run_worker_forever())
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
