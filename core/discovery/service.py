"""Service layer for discovery-agent schedules, attempts, and event logs."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import desc, event as sa_event, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from core.db.models import User
from core.discovery.limits import AttemptLimits
from core.discovery.models import (
    INFLIGHT_PHASES,
    TERMINAL_PHASES,
    AttemptPhase,
    DiscoveryAttempt,
    DiscoveryAttemptEvent,
    DiscoverySchedule,
    EventLevel,
    TriggerKind,
)

# Default worker lease duration before an active attempt with no heartbeat is
# considered orphaned (e.g. worker crash or container restart) and reclaimed.
DEFAULT_LEASE_SECONDS: int = 300

# In-process stop wakeup registry: maps attempt_id -> asyncio.Event so a stop
# requested within the same process interrupts an active attempt immediately,
# while the DB column ``stop_requested_at`` guarantees cross-process stops.
_ACTIVE_STOP_SIGNALS: dict[UUID, asyncio.Event] = {}


def register_active_stop_signal(attempt_id: UUID) -> asyncio.Event:
    """Register and return an in-process stop signal for ``attempt_id``."""
    ev = _ACTIVE_STOP_SIGNALS.get(attempt_id)
    if ev is None:
        ev = asyncio.Event()
        _ACTIVE_STOP_SIGNALS[attempt_id] = ev
    return ev


def signal_active_stop(attempt_id: UUID) -> None:
    """Wake any in-process worker currently executing ``attempt_id``."""
    ev = _ACTIVE_STOP_SIGNALS.get(attempt_id)
    if ev is not None:
        ev.set()


def unregister_active_stop_signal(attempt_id: UUID) -> None:
    """Remove an attempt's stop signal once execution completes."""
    _ACTIVE_STOP_SIGNALS.pop(attempt_id, None)


def _signal_after_commit(session: AsyncSession, attempt_id: UUID) -> None:
    """Wake any in-process worker only after the stop transaction commits."""
    sync_sess = getattr(session, "sync_session", None)
    if sync_sess is None:
        signal_active_stop(attempt_id)
        return

    def _on_commit(_sess: Any) -> None:
        signal_active_stop(attempt_id)

    sa_event.listen(sync_sess, "after_commit", _on_commit, once=True)


def _ensure_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


async def append_event(
    session: AsyncSession,
    attempt_id: UUID,
    severity: EventLevel | str,
    message: str,
    *,
    details: dict[str, Any] | None = None,
    occurred_at: datetime | None = None,
) -> DiscoveryAttemptEvent:
    """Append a monotonically sequenced event to ``attempt_id``'s log.

    Retries inside a savepoint on sequence collisions so concurrent writers
    (e.g. API stop + worker progress) never crash on ``(attempt_id, seq)``.
    """
    sev = severity.value if isinstance(severity, EventLevel) else str(severity)
    ts = _ensure_utc(occurred_at) or datetime.now(UTC)

    for attempt_num in range(5):
        res = await session.execute(
            select(func.coalesce(func.max(DiscoveryAttemptEvent.seq), 0)).where(
                DiscoveryAttemptEvent.attempt_id == attempt_id,
            ),
        )
        next_seq = int(res.scalar_one()) + 1
        event = DiscoveryAttemptEvent(
            attempt_id=attempt_id,
            seq=next_seq,
            occurred_at=ts,
            severity=sev,
            message=message[:1000],
            details_json=details,
        )
        try:
            async with session.begin_nested():
                session.add(event)
                await session.flush()
        except IntegrityError:
            if attempt_num == 4:
                raise
        else:
            return event
    raise RuntimeError("Unreachable event sequence retry exhaustion")


def _is_attempt_lease_expired(
    attempt: DiscoveryAttempt,
    now: datetime,
    *,
    lease_seconds: int = DEFAULT_LEASE_SECONDS,
) -> bool:
    """Return True when an active attempt's worker lease has expired."""
    if attempt.phase != AttemptPhase.ACTIVE.value:
        return False
    lease_exp = _ensure_utc(attempt.lease_expires_at)
    if lease_exp is not None:
        return lease_exp <= now
    anchor = _ensure_utc(attempt.heartbeat_at or attempt.started_at or attempt.queued_at)
    if anchor is None:
        return True
    return (anchor + timedelta(seconds=lease_seconds)) <= now


async def reclaim_stale_attempts(
    session: AsyncSession,
    *,
    user_id: UUID | None = None,
    now: datetime | None = None,
    lease_seconds: int = DEFAULT_LEASE_SECONDS,
) -> list[UUID]:
    """Finalize orphaned ``active`` attempts whose worker lease has expired."""
    ts = _ensure_utc(now) or datetime.now(UTC)
    stmt = select(DiscoveryAttempt).where(
        DiscoveryAttempt.phase == AttemptPhase.ACTIVE.value,
    )
    if user_id is not None:
        stmt = stmt.where(DiscoveryAttempt.user_id == user_id)

    active_rows = list((await session.execute(stmt)).scalars().all())
    reclaimed: list[UUID] = []
    for row in active_rows:
        if not _is_attempt_lease_expired(row, ts, lease_seconds=lease_seconds):
            continue
        row.phase = AttemptPhase.FAILED.value
        row.outcome_reason = (
            "Worker lease expired; attempt ended after worker restart or interruption."
        )
        row.finished_at = ts
        await append_event(
            session,
            row.id,
            EventLevel.WARNING,
            "Attempt recovered after worker heartbeat expired.",
            occurred_at=ts,
        )
        reclaimed.append(row.id)
    if reclaimed:
        await session.flush()
    return reclaimed


async def refresh_attempt_heartbeat(
    session: AsyncSession,
    attempt_id: UUID,
    *,
    now: datetime | None = None,
    lease_seconds: int = DEFAULT_LEASE_SECONDS,
) -> None:
    """Extend the worker lease for an actively executing attempt."""
    ts = _ensure_utc(now) or datetime.now(UTC)
    row = await session.get(DiscoveryAttempt, attempt_id)
    if row is not None and row.phase == AttemptPhase.ACTIVE.value:
        row.heartbeat_at = ts
        row.lease_expires_at = ts + timedelta(seconds=lease_seconds)
        await session.flush()


async def get_or_default_schedule(
    session: AsyncSession,
    user_id: UUID,
) -> DiscoverySchedule:
    """Return the user's persisted schedule, or an unsaved default object."""
    row = await session.get(DiscoverySchedule, user_id)
    if row is not None:
        return row
    return DiscoverySchedule(user_id=user_id)


async def update_schedule(
    session: AsyncSession,
    user_id: UUID,
    *,
    enabled: bool | None = None,
    cadence_minutes: int | None = None,
    max_duration_seconds: int | None = None,
    max_network_requests: int | None = None,
    max_model_tokens: int | None = None,
    now: datetime | None = None,
) -> DiscoverySchedule:
    """Create or update a user's schedule and default attempt limits."""
    ts = _ensure_utc(now) or datetime.now(UTC)
    row = await session.get(DiscoverySchedule, user_id)
    if row is None:
        row = DiscoverySchedule(user_id=user_id, updated_at=ts)
        session.add(row)

    if enabled is not None:
        row.enabled = enabled
    if cadence_minutes is not None:
        row.cadence_minutes = cadence_minutes
    if max_duration_seconds is not None:
        row.max_duration_seconds = max_duration_seconds
    if max_network_requests is not None:
        row.max_network_requests = max_network_requests
    if max_model_tokens is not None:
        row.max_model_tokens = max_model_tokens

    if row.enabled:
        row.next_due_at = ts + timedelta(minutes=row.cadence_minutes)
    else:
        row.next_due_at = None

    row.updated_at = ts
    await session.flush()
    return row


async def find_inflight_attempt(
    session: AsyncSession,
    user_id: UUID,
    *,
    now: datetime | None = None,
) -> DiscoveryAttempt | None:
    """Return the user's currently queued or active attempt, reclaiming stale ones."""
    await reclaim_stale_attempts(session, user_id=user_id, now=now)
    stmt = (
        select(DiscoveryAttempt)
        .where(
            DiscoveryAttempt.user_id == user_id,
            DiscoveryAttempt.phase.in_(tuple(INFLIGHT_PHASES)),
        )
        .order_by(desc(DiscoveryAttempt.queued_at))
        .limit(1)
    )
    res = await session.execute(stmt)
    return res.scalar_one_or_none()


async def enqueue_attempt(
    session: AsyncSession,
    user_id: UUID,
    *,
    trigger_kind: TriggerKind = TriggerKind.MANUAL,
    limits_override: AttemptLimits | None = None,
    now: datetime | None = None,
) -> tuple[DiscoveryAttempt, bool]:
    """Queue a new discovery attempt or return an existing in-flight one.

    Returns ``(attempt, created)`` where ``created`` is ``False`` when an
    in-flight attempt was reused (idempotent start).
    """
    existing = await find_inflight_attempt(session, user_id, now=now)
    if existing is not None:
        return existing, False

    ts = _ensure_utc(now) or datetime.now(UTC)
    schedule = await get_or_default_schedule(session, user_id)
    limits = limits_override or AttemptLimits(
        max_duration_seconds=schedule.max_duration_seconds,
        max_network_requests=schedule.max_network_requests,
        max_model_tokens=schedule.max_model_tokens,
    )

    attempt = DiscoveryAttempt(
        user_id=user_id,
        trigger_kind=trigger_kind.value,
        phase=AttemptPhase.QUEUED.value,
        queued_at=ts,
        limit_duration_seconds=limits.max_duration_seconds,
        limit_network_requests=limits.max_network_requests,
        limit_model_tokens=limits.max_model_tokens,
    )
    try:
        async with session.begin_nested():
            session.add(attempt)
            await session.flush()
    except IntegrityError:
        # Partial unique index caught a concurrent enqueue race; return the winner.
        winner = await find_inflight_attempt(session, user_id, now=now)
        if winner is not None:
            return winner, False
        raise

    trigger_label = {
        TriggerKind.MANUAL: "Started on demand.",
        TriggerKind.SCHEDULED: "Started automatically on schedule.",
        TriggerKind.TRIAGE_REFRESH: "Started from triage refresh.",
        TriggerKind.ADMIN_COLLECT: "Started by administrator (collect-only, no user key).",
    }[trigger_kind]
    await append_event(
        session,
        attempt.id,
        EventLevel.INFO,
        f"Discovery attempt queued. {trigger_label}",
        occurred_at=ts,
    )
    return attempt, True


async def request_stop(
    session: AsyncSession,
    attempt_id: UUID,
    *,
    actor_user_id: UUID,
    owner_user_id: UUID | None = None,
    is_admin: bool = False,
    now: datetime | None = None,
) -> DiscoveryAttempt | None:
    """Stop a queued or active attempt.

    Returns ``None`` if the attempt does not exist or belongs to another user
    when ``is_admin`` is False (or when ``owner_user_id`` does not match).
    Finalizes immediately when queued or when no live in-process worker owns
    the attempt (including orphaned active attempts after a worker restart).
    """
    attempt = await session.get(DiscoveryAttempt, attempt_id)
    if attempt is None:
        return None
    if owner_user_id is not None and attempt.user_id != owner_user_id:
        return None
    if not is_admin and attempt.user_id != actor_user_id:
        return None

    if attempt.phase in TERMINAL_PHASES:
        return attempt

    ts = _ensure_utc(now) or datetime.now(UTC)
    actor_role = "admin" if is_admin else "user"
    actor_text = "administrator" if actor_role == "admin" else "user"

    attempt.stop_requested_at = attempt.stop_requested_at or ts
    attempt.stop_requested_by = attempt.stop_requested_by or actor_user_id
    attempt.stop_actor_role = attempt.stop_actor_role or actor_role

    if attempt.phase == AttemptPhase.QUEUED.value:
        attempt.phase = AttemptPhase.STOPPED_BY_USER.value
        attempt.outcome_reason = f"Stopped by {actor_text} before starting."
        attempt.finished_at = ts
        await append_event(
            session,
            attempt.id,
            EventLevel.WARNING,
            f"Attempt stopped by {actor_text} while queued.",
            occurred_at=ts,
        )
    elif attempt.id in _ACTIVE_STOP_SIGNALS and not _is_attempt_lease_expired(
        attempt, ts
    ):
        await append_event(
            session,
            attempt.id,
            EventLevel.INFO,
            f"Stop requested by {actor_text}.",
            occurred_at=ts,
        )
        _signal_after_commit(session, attempt.id)
    else:
        # No live in-process worker owns this attempt (e.g. separate worker
        # process or orphaned after crash/restart). Finalize immediately so
        # the attempt never stays stuck active and a new start is unblocked;
        # a live remote worker observes stop_requested_at and halts cleanly.
        attempt.phase = AttemptPhase.STOPPED_BY_USER.value
        attempt.outcome_reason = f"Stopped by {actor_text}."
        attempt.finished_at = ts
        await append_event(
            session,
            attempt.id,
            EventLevel.WARNING,
            f"Attempt stopped by {actor_text}.",
            occurred_at=ts,
        )
        _signal_after_commit(session, attempt.id)

    await session.flush()
    return attempt


async def get_agent_overview(
    session: AsyncSession,
    user_id: UUID,
) -> dict[str, Any]:
    """Return the at-a-glance state of the user's discovery agent (Spec item 2)."""
    current = await find_inflight_attempt(session, user_id)
    last_finished_stmt = (
        select(DiscoveryAttempt)
        .where(
            DiscoveryAttempt.user_id == user_id,
            DiscoveryAttempt.phase.in_(tuple(TERMINAL_PHASES)),
        )
        .order_by(
            desc(DiscoveryAttempt.finished_at),
            desc(DiscoveryAttempt.queued_at),
        )
        .limit(1)
    )
    last_finished = (await session.execute(last_finished_stmt)).scalar_one_or_none()
    schedule = await get_or_default_schedule(session, user_id)

    return {
        "is_working": current is not None,
        "working_since": (
            _ensure_utc(current.started_at or current.queued_at)
            if current is not None
            else None
        ),
        "current_attempt": current,
        "last_finished_at": (
            _ensure_utc(last_finished.finished_at)
            if last_finished is not None
            else None
        ),
        "last_outcome": last_finished.phase if last_finished is not None else None,
        "last_outcome_reason": (
            last_finished.outcome_reason if last_finished is not None else None
        ),
        "last_limit_hit": last_finished.limit_hit if last_finished is not None else None,
        "last_attempt_id": last_finished.id if last_finished is not None else None,
        "schedule": schedule,
    }


async def list_attempts(
    session: AsyncSession,
    *,
    user_id: UUID | None = None,
    phase: str | None = None,
    limit: int = 20,
    offset: int = 0,
) -> tuple[list[tuple[DiscoveryAttempt, str | None]], int]:
    """Browse past attempts newest-first with paging and optional outcome filter."""
    filters = []
    if user_id is not None:
        filters.append(DiscoveryAttempt.user_id == user_id)
    if phase is not None:
        filters.append(DiscoveryAttempt.phase == phase)

    count_stmt = select(func.count()).select_from(DiscoveryAttempt)
    for cond in filters:
        count_stmt = count_stmt.where(cond)
    total = int((await session.execute(count_stmt)).scalar_one())

    stmt = (
        select(DiscoveryAttempt, User.email)
        .outerjoin(User, User.id == DiscoveryAttempt.user_id)
        .order_by(desc(DiscoveryAttempt.queued_at), desc(DiscoveryAttempt.id))
        .offset(offset)
        .limit(limit)
    )
    for cond in filters:
        stmt = stmt.where(cond)

    rows = (await session.execute(stmt)).all()
    return [(row[0], row[1]) for row in rows], total


async def get_attempt(
    session: AsyncSession,
    attempt_id: UUID,
    *,
    user_id: UUID | None = None,
) -> tuple[DiscoveryAttempt, str | None] | None:
    """Load one attempt (scoped to ``user_id`` unless ``user_id is None``)."""
    stmt = (
        select(DiscoveryAttempt, User.email)
        .outerjoin(User, User.id == DiscoveryAttempt.user_id)
        .where(DiscoveryAttempt.id == attempt_id)
    )
    if user_id is not None:
        stmt = stmt.where(DiscoveryAttempt.user_id == user_id)
    row = (await session.execute(stmt)).first()
    if row is None:
        return None
    return row[0], row[1]


async def list_attempt_events(
    session: AsyncSession,
    attempt_id: UUID,
    *,
    after_seq: int = 0,
    limit: int = 200,
) -> list[DiscoveryAttemptEvent]:
    """Return time-ordered log events for an attempt."""
    stmt = (
        select(DiscoveryAttemptEvent)
        .where(
            DiscoveryAttemptEvent.attempt_id == attempt_id,
            DiscoveryAttemptEvent.seq > after_seq,
        )
        .order_by(DiscoveryAttemptEvent.seq.asc())
        .limit(limit)
    )
    return list((await session.execute(stmt)).scalars().all())


async def get_admin_discovery_health(
    session: AsyncSession,
) -> dict[str, Any]:
    """Cross-user discovery health snapshot for operators (Spec item 8 & Web item 12)."""
    await reclaim_stale_attempts(session)
    active_count = int(
        (
            await session.execute(
                select(func.count())
                .select_from(DiscoveryAttempt)
                .where(DiscoveryAttempt.phase.in_(tuple(INFLIGHT_PHASES))),
            )
        ).scalar_one()
    )
    last_completed = (
        await session.execute(
            select(DiscoveryAttempt)
            .where(DiscoveryAttempt.phase == AttemptPhase.COMPLETED.value)
            .order_by(desc(DiscoveryAttempt.finished_at))
            .limit(1),
        )
    ).scalar_one_or_none()
    last_failed = (
        await session.execute(
            select(DiscoveryAttempt)
            .where(DiscoveryAttempt.phase == AttemptPhase.FAILED.value)
            .order_by(desc(DiscoveryAttempt.finished_at))
            .limit(1),
        )
    ).scalar_one_or_none()

    healthy = True
    summary = "Background discovery is healthy."
    if last_failed is not None and (
        last_completed is None
        or (
            _ensure_utc(last_failed.finished_at)
            and _ensure_utc(last_completed.finished_at)
            and _ensure_utc(last_failed.finished_at)
            > _ensure_utc(last_completed.finished_at)
        )
    ):
        healthy = False
        reason = last_failed.outcome_reason or "Unknown failure."
        summary = f"Background discovery last failed: {reason}"

    return {
        "healthy": healthy,
        "summary": summary,
        "active_attempts": active_count,
        "last_completed_at": (
            _ensure_utc(last_completed.finished_at)
            if last_completed is not None
            else None
        ),
        "last_failure_at": (
            _ensure_utc(last_failed.finished_at) if last_failed is not None else None
        ),
        "last_failure_reason": (
            last_failed.outcome_reason if last_failed is not None else None
        ),
        "logs_hint": "docker compose logs api-worker",
    }
