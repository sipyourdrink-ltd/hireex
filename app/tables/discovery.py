"""Per-user discovery runs, leases, usage counters, and append-only events.

Every operation takes the run row lock, validates the requested change against
:mod:`domain.run_state`, writes at most one append-only event with the next
per-run sequence, and leaves commit/rollback to the caller's ``session_scope``.
Starting a run is conflict-safe: the partial unique index admits one open run per
user, so concurrent starts converge on the row the winner inserted.

All timestamps are timezone-aware and normalized to UTC. Callers may pass an
explicit clock for deterministic tests; no clock is read at import time.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    Index,
    Integer,
    String,
    UniqueConstraint,
    select,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from app.tables.base import Base
from domain.run_state import (
    MAX_NETWORK_CALLS,
    MAX_REASON_LENGTH,
    MAX_TOKENS,
    MAX_WALL_SECONDS,
    OPEN_RUN_STATUSES,
    DiscoveryRun,
    EventKind,
    EventSeverity,
    InvalidTransition,
    LimitDimension,
    RunLimits,
    RunStatus,
    RunUsage,
    StopActor,
    assert_transition,
    limit_breach,
)

DEFAULT_LEASE_SECONDS = 120
MIN_LEASE_SECONDS = 5
MAX_LEASE_SECONDS = 3600

OPEN_STATUS_SQL = "'queued', 'active', 'paused'"
START_SQL = text(
    f"""
    INSERT INTO discovery_runs
        (user_id, status, max_wall_seconds, max_network_calls, max_tokens,
         created_at, updated_at)
    VALUES
        (:user_id, 'queued', :max_wall_seconds, :max_network_calls, :max_tokens,
         :now, :now)
    ON CONFLICT (user_id) WHERE status IN ({OPEN_STATUS_SQL}) DO NOTHING
    RETURNING id
    """
)
NEXT_SEQUENCE_SQL = text(
    "SELECT COALESCE(MAX(sequence), 0) + 1 FROM run_events WHERE run_id = :run_id"
)


class RunNotFound(LookupError):
    """The run does not exist or is not visible to the current identity."""

    def __init__(self, run_id: UUID) -> None:
        super().__init__(f"discovery run {run_id} does not exist")
        self.run_id = run_id


class LeaseLost(RuntimeError):
    """A heartbeat or usage update arrived for a run that is not active."""

    def __init__(self, run_id: UUID, status: str) -> None:
        super().__init__(f"discovery run {run_id} is {status}, not active")
        self.run_id = run_id
        self.status = status


class DiscoveryRunRow(Base):
    __tablename__ = "discovery_runs"
    __table_args__ = (
        UniqueConstraint("id", "user_id", name="discovery_runs_id_user_id_key"),
        Index(
            "discovery_runs_one_open_per_user",
            "user_id",
            unique=True,
            postgresql_where=text(f"status IN ({OPEN_STATUS_SQL})"),
        ),
        Index("discovery_runs_user_created_idx", "user_id", "created_at"),
        CheckConstraint(
            "max_wall_seconds BETWEEN 1 AND " + str(MAX_WALL_SECONDS),
            name="discovery_runs_max_wall_seconds_check",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    user_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="queued", server_default=text("'queued'")
    )
    stop_actor: Mapped[str | None] = mapped_column(String(16))
    stop_reason: Mapped[str | None] = mapped_column(String(MAX_REASON_LENGTH))
    max_wall_seconds: Mapped[int] = mapped_column(
        Integer, nullable=False, default=3600, server_default=text("3600")
    )
    max_network_calls: Mapped[int] = mapped_column(
        Integer, nullable=False, default=500, server_default=text("500")
    )
    max_tokens: Mapped[int] = mapped_column(
        Integer, nullable=False, default=200_000, server_default=text("200000")
    )
    network_calls: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    tokens_used: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    active_seconds: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    membership_tracked: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("true")
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    activated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    paused_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    stopped_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class RunPostingRow(Base):
    __tablename__ = "discovery_run_postings"
    __table_args__ = (
        ForeignKeyConstraint(
            ["run_id", "user_id"],
            ["discovery_runs.id", "discovery_runs.user_id"],
            ondelete="CASCADE",
        ),
    )

    user_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    run_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    posting_id: Mapped[UUID] = mapped_column(
        ForeignKey("job_postings.id", ondelete="CASCADE"), primary_key=True
    )
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    observations: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )


class RunEventRow(Base):
    __tablename__ = "run_events"
    __table_args__ = (
        ForeignKeyConstraint(
            ["run_id", "user_id"],
            ["discovery_runs.id", "discovery_runs.user_id"],
            name="run_events_run_id_user_id_fkey",
            ondelete="CASCADE",
        ),
        UniqueConstraint("run_id", "sequence", name="run_events_run_sequence_key"),
        Index("run_events_user_run_sequence_idx", "user_id", "run_id", "sequence"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    run_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    user_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    severity: Mapped[str] = mapped_column(String(10), nullable=False)
    from_status: Mapped[str | None] = mapped_column(String(20))
    to_status: Mapped[str | None] = mapped_column(String(20))
    actor: Mapped[str | None] = mapped_column(String(16))
    message: Mapped[str | None] = mapped_column(String(500))
    details: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


def _now(value: datetime | None) -> datetime:
    if value is None:
        return datetime.now(UTC)
    if value.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    return value.astimezone(UTC)


def _lease_seconds(value: int | None) -> int:
    seconds = DEFAULT_LEASE_SECONDS if value is None else value
    if not isinstance(seconds, int) or isinstance(seconds, bool):
        raise ValueError("lease_seconds must be an integer")
    if not MIN_LEASE_SECONDS <= seconds <= MAX_LEASE_SECONDS:
        raise ValueError(
            f"lease_seconds must be between {MIN_LEASE_SECONDS} and {MAX_LEASE_SECONDS}"
        )
    return seconds


def _status(row: DiscoveryRunRow) -> RunStatus:
    return cast(RunStatus, row.status)


def _limits(row: DiscoveryRunRow) -> RunLimits:
    return RunLimits(
        max_wall_seconds=row.max_wall_seconds,
        max_network_calls=row.max_network_calls,
        max_tokens=row.max_tokens,
    )


def _wall_seconds(row: DiscoveryRunRow, now: datetime) -> float:
    seconds = float(row.active_seconds)
    if row.status == "active" and row.activated_at is not None:
        seconds += max(0.0, (now - row.activated_at).total_seconds())
    return seconds


def _usage(row: DiscoveryRunRow, now: datetime) -> RunUsage:
    return RunUsage(
        wall_seconds=min(_wall_seconds(row, now), float(MAX_WALL_SECONDS)),
        network_calls=row.network_calls,
        tokens=row.tokens_used,
    )


def _checked_reason(reason: str | None) -> str | None:
    if reason is None:
        return None
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError("stop reason must be a non-empty string")
    if len(reason) > MAX_REASON_LENGTH:
        raise ValueError(f"stop reason must be at most {MAX_REASON_LENGTH} characters")
    return reason


async def _lock_run(
    session: AsyncSession, user_id: UUID, run_id: UUID
) -> DiscoveryRunRow:
    row = await session.scalar(
        select(DiscoveryRunRow)
        .where(DiscoveryRunRow.id == run_id, DiscoveryRunRow.user_id == user_id)
        .with_for_update()
    )
    if row is None:
        raise RunNotFound(run_id)
    return row


async def _append_event(
    session: AsyncSession,
    run: DiscoveryRunRow,
    *,
    kind: EventKind,
    severity: EventSeverity,
    now: datetime,
    from_status: RunStatus | None = None,
    to_status: RunStatus | None = None,
    actor: StopActor | None = None,
    message: str | None = None,
    details: dict[str, Any] | None = None,
) -> RunEventRow:
    sequence = int(
        await session.scalar(NEXT_SEQUENCE_SQL, {"run_id": run.id})
    )
    event = RunEventRow(
        run_id=run.id,
        user_id=run.user_id,
        sequence=sequence,
        kind=kind,
        severity=severity,
        from_status=from_status,
        to_status=to_status,
        actor=actor,
        message=message,
        details={} if details is None else details,
        created_at=now,
    )
    session.add(event)
    await session.flush()
    return event


async def _finish_active(row: DiscoveryRunRow, now: datetime) -> None:
    if row.status == "active":
        row.active_seconds = int(_wall_seconds(row, now))
        row.activated_at = None


async def start_run(
    session: AsyncSession,
    user_id: UUID,
    *,
    limits: RunLimits | None = None,
    now: datetime | None = None,
) -> DiscoveryRunRow:
    """Create a queued run, or return the user's existing open run."""

    moment = _now(now)
    declared = limits if limits is not None else RunLimits()
    inserted_id = (
        await session.execute(
            START_SQL,
            {
                "user_id": user_id,
                "max_wall_seconds": declared.max_wall_seconds,
                "max_network_calls": declared.max_network_calls,
                "max_tokens": declared.max_tokens,
                "now": moment,
            },
        )
    ).scalar_one_or_none()
    if inserted_id is None:
        existing = await session.scalar(
            select(DiscoveryRunRow)
            .where(
                DiscoveryRunRow.user_id == user_id,
                DiscoveryRunRow.status.in_(tuple(OPEN_RUN_STATUSES)),
            )
            .order_by(DiscoveryRunRow.created_at, DiscoveryRunRow.id)
            .limit(1)
        )
        if existing is None:
            raise RuntimeError("open discovery run disappeared during start")
        return existing

    run = await session.get(DiscoveryRunRow, inserted_id)
    if run is None:
        raise RunNotFound(inserted_id)
    await _append_event(
        session,
        run,
        kind="created",
        severity="info",
        now=moment,
        to_status="queued",
        actor="user",
    )
    return run


async def get_run(
    session: AsyncSession, user_id: UUID, run_id: UUID
) -> DiscoveryRunRow | None:
    return await session.scalar(
        select(DiscoveryRunRow).where(
            DiscoveryRunRow.id == run_id, DiscoveryRunRow.user_id == user_id
        )
    )


async def list_events(
    session: AsyncSession, user_id: UUID, run_id: UUID
) -> list[RunEventRow]:
    rows = await session.scalars(
        select(RunEventRow)
        .where(RunEventRow.run_id == run_id, RunEventRow.user_id == user_id)
        .order_by(RunEventRow.sequence)
    )
    return list(rows.all())


async def activate_run(
    session: AsyncSession,
    user_id: UUID,
    run_id: UUID,
    *,
    now: datetime | None = None,
    lease_seconds: int | None = None,
) -> DiscoveryRunRow:
    """Move a queued or paused run to active and take a fresh lease."""

    moment = _now(now)
    lease = _lease_seconds(lease_seconds)
    run = await _lock_run(session, user_id, run_id)
    previous = _status(run)
    assert_transition(previous, "active")
    if run.started_at is None:
        run.started_at = moment
    run.status = "active"
    run.activated_at = moment
    run.paused_at = None
    run.heartbeat_at = moment
    run.lease_expires_at = moment + timedelta(seconds=lease)
    run.updated_at = moment
    await _append_event(
        session,
        run,
        kind="transitioned",
        severity="info",
        now=moment,
        from_status=previous,
        to_status="active",
        actor="user",
    )
    return run


async def pause_run(
    session: AsyncSession, user_id: UUID, run_id: UUID, *, now: datetime | None = None
) -> DiscoveryRunRow:
    moment = _now(now)
    run = await _lock_run(session, user_id, run_id)
    previous = _status(run)
    assert_transition(previous, "paused")
    row_status = run.status
    run.active_seconds = int(_wall_seconds(run, moment))
    run.status = "paused"
    run.paused_at = moment
    run.activated_at = None
    run.lease_expires_at = None
    run.updated_at = moment
    await _append_event(
        session,
        run,
        kind="transitioned",
        severity="info",
        now=moment,
        from_status=cast(RunStatus, row_status),
        to_status="paused",
        actor="user",
    )
    return run


async def complete_run(
    session: AsyncSession, user_id: UUID, run_id: UUID, *, now: datetime | None = None
) -> DiscoveryRunRow:
    moment = _now(now)
    run = await _lock_run(session, user_id, run_id)
    previous = _status(run)
    assert_transition(previous, "completed")
    await _finish_active(run, moment)
    run.status = "completed"
    run.completed_at = moment
    run.lease_expires_at = None
    run.updated_at = moment
    await _append_event(
        session,
        run,
        kind="transitioned",
        severity="info",
        now=moment,
        from_status=previous,
        to_status="completed",
        actor="user",
    )
    return run


async def stop_run(
    session: AsyncSession,
    user_id: UUID,
    run_id: UUID,
    *,
    actor: StopActor = "user",
    reason: str | None = None,
    now: datetime | None = None,
) -> DiscoveryRunRow:
    """Stop an open run and record who stopped it and when."""

    moment = _now(now)
    if actor not in ("user", "system", "limit"):
        raise ValueError("unrecognized stop actor")
    cleaned = _checked_reason(reason)
    run = await _lock_run(session, user_id, run_id)
    previous = _status(run)
    assert_transition(previous, "stopped_by_user")
    await _finish_active(run, moment)
    run.status = "stopped_by_user"
    run.stop_actor = actor
    run.stop_reason = cleaned
    run.stopped_at = moment
    run.lease_expires_at = None
    run.updated_at = moment
    await _append_event(
        session,
        run,
        kind="transitioned",
        severity="warning",
        now=moment,
        from_status=previous,
        to_status="stopped_by_user",
        actor=actor,
        message=cleaned,
    )
    return run


async def fail_run(
    session: AsyncSession,
    user_id: UUID,
    run_id: UUID,
    *,
    reason: str | None = None,
    now: datetime | None = None,
) -> DiscoveryRunRow:
    moment = _now(now)
    cleaned = _checked_reason(reason)
    run = await _lock_run(session, user_id, run_id)
    previous = _status(run)
    assert_transition(previous, "failed")
    await _finish_active(run, moment)
    run.status = "failed"
    run.stop_actor = "system"
    run.stop_reason = cleaned
    run.stopped_at = moment
    run.lease_expires_at = None
    run.updated_at = moment
    await _append_event(
        session,
        run,
        kind="transitioned",
        severity="error",
        now=moment,
        from_status=previous,
        to_status="failed",
        actor="system",
        message=cleaned,
    )
    return run


async def _check_wall_limit(
    session: AsyncSession,
    run: DiscoveryRunRow,
    moment: datetime,
) -> bool:
    breach = limit_breach(_limits(run), _usage(run, moment))
    if breach is None:
        return False
    await _reach_limit(session, run, moment, breach)
    return True


async def _reach_limit(
    session: AsyncSession,
    run: DiscoveryRunRow,
    moment: datetime,
    dimension: LimitDimension,
) -> None:
    previous = _status(run)
    await _finish_active(run, moment)
    run.status = "limit_reached"
    run.stop_actor = "limit"
    run.stop_reason = f"{dimension} limit reached"
    run.stopped_at = moment
    run.lease_expires_at = None
    run.updated_at = moment
    await _append_event(
        session,
        run,
        kind="limit_reached",
        severity="warning",
        now=moment,
        from_status=previous,
        to_status="limit_reached",
        actor="limit",
        message=run.stop_reason,
        details={"dimension": dimension},
    )


async def heartbeat(
    session: AsyncSession,
    user_id: UUID,
    run_id: UUID,
    *,
    now: datetime | None = None,
    lease_seconds: int | None = None,
) -> DiscoveryRunRow:
    """Extend the lease transactionally; an expired wall budget wins."""

    moment = _now(now)
    lease = _lease_seconds(lease_seconds)
    run = await _lock_run(session, user_id, run_id)
    if run.status != "active":
        raise LeaseLost(run.id, run.status)
    run.heartbeat_at = moment
    run.lease_expires_at = moment + timedelta(seconds=lease)
    run.updated_at = moment
    await _check_wall_limit(session, run, moment)
    return run


async def record_usage(
    session: AsyncSession,
    user_id: UUID,
    run_id: UUID,
    *,
    network_calls: int = 0,
    tokens: int = 0,
    now: datetime | None = None,
    lease_seconds: int | None = None,
) -> DiscoveryRunRow:
    """Add bounded usage and renew the lease in the same locked transaction."""

    if (
        not isinstance(network_calls, int)
        or isinstance(network_calls, bool)
        or not 0 <= network_calls <= MAX_NETWORK_CALLS
    ):
        raise ValueError("network_calls must be a bounded non-negative integer")
    if (
        not isinstance(tokens, int)
        or isinstance(tokens, bool)
        or not 0 <= tokens <= MAX_TOKENS
    ):
        raise ValueError("tokens must be a bounded non-negative integer")
    moment = _now(now)
    lease = _lease_seconds(lease_seconds)
    run = await _lock_run(session, user_id, run_id)
    if run.status != "active":
        raise InvalidTransition(run.status, "active")
    run.network_calls += network_calls
    run.tokens_used += tokens
    run.heartbeat_at = moment
    run.lease_expires_at = moment + timedelta(seconds=lease)
    run.updated_at = moment
    if network_calls or tokens:
        await _append_event(
            session,
            run,
            kind="usage",
            severity="info",
            now=moment,
            details={"network_calls": network_calls, "tokens": tokens},
        )
    await _check_wall_limit(session, run, moment)
    return run


async def reclaim_expired_leases(
    session: AsyncSession, *, now: datetime | None = None
) -> list[UUID]:
    """Fail active runs whose lease expired without a heartbeat.

    Row-level security limits this to the identity stamped on the transaction.
    ``SKIP LOCKED`` lets several workers reclaim disjoint rows safely.
    """

    moment = _now(now)
    rows = (
        await session.scalars(
            select(DiscoveryRunRow)
            .where(
                DiscoveryRunRow.status == "active",
                DiscoveryRunRow.lease_expires_at.is_not(None),
                DiscoveryRunRow.lease_expires_at <= moment,
            )
            .order_by(DiscoveryRunRow.created_at, DiscoveryRunRow.id)
            .with_for_update(skip_locked=True)
        )
    ).all()
    reclaimed: list[UUID] = []
    for run in rows:
        await _finish_active(run, moment)
        run.status = "failed"
        run.stop_actor = "system"
        run.stop_reason = "lease expired"
        run.stopped_at = moment
        run.lease_expires_at = None
        run.updated_at = moment
        await _append_event(
            session,
            run,
            kind="reclaimed",
            severity="error",
            now=moment,
            from_status="active",
            to_status="failed",
            actor="system",
            message="lease expired",
        )
        reclaimed.append(run.id)
    return reclaimed


def to_domain(row: DiscoveryRunRow, *, now: datetime | None = None) -> DiscoveryRun:
    """Snapshot a row as the immutable :class:`domain.run_state.DiscoveryRun`."""

    moment = _now(now)
    return DiscoveryRun(
        id=row.id,
        user_id=row.user_id,
        status=cast(RunStatus, row.status),
        limits=_limits(row),
        usage=_usage(row, moment),
        stop_actor=cast(StopActor | None, row.stop_actor),
        stop_reason=row.stop_reason,
        created_at=row.created_at,
        updated_at=row.updated_at,
        started_at=row.started_at,
        activated_at=row.activated_at,
        paused_at=row.paused_at,
        stopped_at=row.stopped_at,
        completed_at=row.completed_at,
        heartbeat_at=row.heartbeat_at,
        lease_expires_at=row.lease_expires_at,
    )
