"""Service layer for discovery-agent schedules, attempts, and event logs."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import desc, func, select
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
    """Append a monotonically sequenced event to ``attempt_id``'s log."""
    sev = severity.value if isinstance(severity, EventLevel) else str(severity)
    res = await session.execute(
        select(func.coalesce(func.max(DiscoveryAttemptEvent.seq), 0)).where(
            DiscoveryAttemptEvent.attempt_id == attempt_id,
        ),
    )
    next_seq = int(res.scalar_one()) + 1
    event = DiscoveryAttemptEvent(
        attempt_id=attempt_id,
        seq=next_seq,
        occurred_at=_ensure_utc(occurred_at) or datetime.now(UTC),
        severity=sev,
        message=message[:1000],
        details_json=details,
    )
    session.add(event)
    await session.flush()
    return event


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
) -> DiscoveryAttempt | None:
    """Return the user's currently queued or active attempt, if any."""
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
    existing = await find_inflight_attempt(session, user_id)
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
    session.add(attempt)
    await session.flush()

    trigger_label = {
        TriggerKind.MANUAL: "Started on demand.",
        TriggerKind.SCHEDULED: "Started automatically on schedule.",
        TriggerKind.TRIAGE_REFRESH: "Started from triage refresh.",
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
    is_admin: bool = False,
    now: datetime | None = None,
) -> DiscoveryAttempt | None:
    """Stop a queued or active attempt.

    Returns ``None`` if the attempt does not exist or belongs to another user
    when ``is_admin`` is False.
    """
    attempt = await session.get(DiscoveryAttempt, attempt_id)
    if attempt is None:
        return None
    if not is_admin and attempt.user_id != actor_user_id:
        return None

    if attempt.phase in TERMINAL_PHASES:
        return attempt

    ts = _ensure_utc(now) or datetime.now(UTC)
    actor_role = "admin" if (is_admin and attempt.user_id != actor_user_id) else "user"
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
    else:
        await append_event(
            session,
            attempt.id,
            EventLevel.INFO,
            f"Stop requested by {actor_text}.",
            occurred_at=ts,
        )
        signal_active_stop(attempt.id)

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
