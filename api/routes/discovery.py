"""Discovery-agent run control, history, event logs, and admin inspection routes.

User endpoints (mounted under ``/discovery``, auth-gated):
- ``GET  /discovery/status`` — current state at a glance (item 2)
- ``POST /discovery/attempts`` — start an attempt on demand (item 1)
- ``GET  /discovery/attempts`` — browse past attempts newest-first with paging
  and outcome filter (item 6)
- ``GET  /discovery/attempts/{attempt_id}`` — inspect counts & limits used (item 5)
- ``POST /discovery/attempts/{attempt_id}/stop`` — stop an in-progress attempt (item 3)
- ``GET  /discovery/attempts/{attempt_id}/events`` — read time-ordered attempt log (item 7)
- ``GET  /discovery/schedule`` — read schedule & attempt limits (items 1 & 4)
- ``PUT  /discovery/schedule`` — update schedule & attempt limits (items 1 & 4)

Admin endpoints (mounted under ``/admin/discovery``, admin-gated):
- ``GET  /admin/discovery/overview`` — cross-user health & failure summary (item 8)
- ``GET  /admin/discovery/attempts`` — read-only browse across all users (item 8)
- ``GET  /admin/discovery/attempts/{attempt_id}`` — read-only detail (item 8)
- ``GET  /admin/discovery/attempts/{attempt_id}/events`` — read-only log (item 8)
- ``POST /admin/discovery/attempts/{attempt_id}/stop`` — stop any attempt (item 8)
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from api.dependencies import DBDep
from api.deps.auth import CurrentUser, require_admin
from api.routes.posting_fields import forbid_llm_during_impersonation
from core.admin.audit import merge_impersonation_payload, write_audit
from core.db.models import User
from core.discovery.limits import AttemptLimits
from core.discovery.models import (
    AttemptPhase,
    DiscoveryAttempt,
    DiscoveryAttemptEvent,
    DiscoverySchedule,
    TriggerKind,
)
from core.discovery.service import (
    enqueue_attempt,
    get_admin_discovery_health,
    get_agent_overview,
    get_attempt,
    get_or_default_schedule,
    list_attempt_events,
    list_attempts,
    request_stop,
    update_schedule,
)

router = APIRouter(prefix="/discovery", tags=["discovery"])
admin_router = APIRouter(prefix="/discovery", tags=["admin", "discovery"])


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------


class ScheduleOut(BaseModel):
    enabled: bool
    cadence_minutes: int
    max_duration_seconds: int
    max_network_requests: int
    max_model_tokens: int
    next_due_at: datetime | None = None
    updated_at: datetime


class ScheduleUpdateIn(BaseModel):
    enabled: bool | None = None
    cadence_minutes: int | None = Field(default=None, ge=15, le=10080)
    max_duration_seconds: int | None = Field(default=None, ge=10, le=14400)
    max_network_requests: int | None = Field(default=None, ge=1, le=10000)
    max_model_tokens: int | None = Field(default=None, ge=0, le=5000000)


class StartAttemptIn(BaseModel):
    max_duration_seconds: int | None = Field(default=None, ge=10, le=14400)
    max_network_requests: int | None = Field(default=None, ge=1, le=10000)
    max_model_tokens: int | None = Field(default=None, ge=0, le=5000000)


class AttemptLimitsOut(BaseModel):
    max_duration_seconds: int
    max_network_requests: int
    max_model_tokens: int


class AttemptUsageOut(BaseModel):
    elapsed_seconds: float
    network_requests_used: int
    model_tokens_used: int


class AttemptOut(BaseModel):
    id: UUID
    user_id: UUID
    user_email: str | None = None
    trigger_kind: str
    phase: str
    outcome_reason: str | None = None
    limit_hit: str | None = None
    stop_requested_at: datetime | None = None
    stop_requested_by: UUID | None = None
    stop_actor_role: str | None = None
    queued_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    sources_checked: int
    postings_found: int
    postings_new: int
    limits: AttemptLimitsOut
    usage: AttemptUsageOut


class StartAttemptOut(BaseModel):
    attempt: AttemptOut
    already_running: bool


class AttemptListOut(BaseModel):
    items: list[AttemptOut]
    total: int
    limit: int
    offset: int
    has_more: bool


class AttemptEventOut(BaseModel):
    seq: int
    occurred_at: datetime
    severity: str
    message: str


class AttemptEventListOut(BaseModel):
    attempt_id: UUID
    items: list[AttemptEventOut]


class AgentStatusOut(BaseModel):
    is_working: bool
    working_since: datetime | None = None
    current_attempt: AttemptOut | None = None
    last_finished_at: datetime | None = None
    last_outcome: str | None = None
    last_outcome_reason: str | None = None
    last_limit_hit: str | None = None
    last_attempt_id: UUID | None = None
    schedule: ScheduleOut


class AdminDiscoveryOverviewOut(BaseModel):
    healthy: bool
    summary: str
    active_attempts: int
    last_completed_at: datetime | None = None
    last_failure_at: datetime | None = None
    last_failure_reason: str | None = None
    logs_hint: str


PhaseFilter = Literal[
    "queued",
    "active",
    "completed",
    "stopped_by_user",
    "limit_reached",
    "failed",
]


def _serialize_schedule(sched: DiscoverySchedule) -> ScheduleOut:
    return ScheduleOut(
        enabled=sched.enabled,
        cadence_minutes=sched.cadence_minutes,
        max_duration_seconds=sched.max_duration_seconds,
        max_network_requests=sched.max_network_requests,
        max_model_tokens=sched.max_model_tokens,
        next_due_at=sched.next_due_at,
        updated_at=sched.updated_at,
    )


def _serialize_attempt(
    attempt: DiscoveryAttempt,
    user_email: str | None = None,
) -> AttemptOut:
    return AttemptOut(
        id=attempt.id,
        user_id=attempt.user_id,
        user_email=user_email,
        trigger_kind=attempt.trigger_kind,
        phase=attempt.phase,
        outcome_reason=attempt.outcome_reason,
        limit_hit=attempt.limit_hit,
        stop_requested_at=attempt.stop_requested_at,
        stop_requested_by=attempt.stop_requested_by,
        stop_actor_role=attempt.stop_actor_role,
        queued_at=attempt.queued_at,
        started_at=attempt.started_at,
        finished_at=attempt.finished_at,
        sources_checked=attempt.sources_checked,
        postings_found=attempt.postings_found,
        postings_new=attempt.postings_new,
        limits=AttemptLimitsOut(
            max_duration_seconds=attempt.limit_duration_seconds,
            max_network_requests=attempt.limit_network_requests,
            max_model_tokens=attempt.limit_model_tokens,
        ),
        usage=AttemptUsageOut(
            elapsed_seconds=attempt.elapsed_seconds,
            network_requests_used=attempt.network_requests_used,
            model_tokens_used=attempt.model_tokens_used,
        ),
    )


def _serialize_event(ev: DiscoveryAttemptEvent) -> AttemptEventOut:
    return AttemptEventOut(
        seq=ev.seq,
        occurred_at=ev.occurred_at,
        severity=ev.severity,
        message=ev.message,
    )


# ---------------------------------------------------------------------------
# User routes
# ---------------------------------------------------------------------------


@router.get("/status", response_model=AgentStatusOut)
async def discovery_status(
    current_user: CurrentUser,
    session: Annotated[AsyncSession, DBDep],
) -> AgentStatusOut:
    """At-a-glance state of the current user's discovery agent."""
    overview = await get_agent_overview(session, current_user.id)
    current = overview["current_attempt"]
    return AgentStatusOut(
        is_working=overview["is_working"],
        working_since=overview["working_since"],
        current_attempt=(
            _serialize_attempt(current, current_user.email)
            if current is not None
            else None
        ),
        last_finished_at=overview["last_finished_at"],
        last_outcome=overview["last_outcome"],
        last_outcome_reason=overview["last_outcome_reason"],
        last_limit_hit=overview["last_limit_hit"],
        last_attempt_id=overview["last_attempt_id"],
        schedule=_serialize_schedule(overview["schedule"]),
    )


@router.get("/schedule", response_model=ScheduleOut)
async def read_schedule(
    current_user: CurrentUser,
    session: Annotated[AsyncSession, DBDep],
) -> ScheduleOut:
    """Read the user's discovery schedule and default attempt limits."""
    sched = await get_or_default_schedule(session, current_user.id)
    return _serialize_schedule(sched)


@router.put("/schedule", response_model=ScheduleOut)
async def write_schedule(
    body: ScheduleUpdateIn,
    current_user: CurrentUser,
    session: Annotated[AsyncSession, DBDep],
) -> ScheduleOut:
    """Update the user's schedule and default attempt limits."""
    sched = await update_schedule(
        session,
        current_user.id,
        enabled=body.enabled,
        cadence_minutes=body.cadence_minutes,
        max_duration_seconds=body.max_duration_seconds,
        max_network_requests=body.max_network_requests,
        max_model_tokens=body.max_model_tokens,
    )
    await session.commit()
    return _serialize_schedule(sched)


@router.post(
    "/attempts",
    response_model=StartAttemptOut,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(forbid_llm_during_impersonation)],
)
async def start_attempt(
    current_user: CurrentUser,
    session: Annotated[AsyncSession, DBDep],
    body: StartAttemptIn | None = None,
) -> StartAttemptOut:
    """Start a discovery attempt on demand (idempotent while one is in progress)."""
    limits_override: AttemptLimits | None = None
    if body is not None and any(
        val is not None
        for val in (
            body.max_duration_seconds,
            body.max_network_requests,
            body.max_model_tokens,
        )
    ):
        sched = await get_or_default_schedule(session, current_user.id)
        limits_override = AttemptLimits(
            max_duration_seconds=(
                body.max_duration_seconds
                if body.max_duration_seconds is not None
                else sched.max_duration_seconds
            ),
            max_network_requests=(
                body.max_network_requests
                if body.max_network_requests is not None
                else sched.max_network_requests
            ),
            max_model_tokens=(
                body.max_model_tokens
                if body.max_model_tokens is not None
                else sched.max_model_tokens
            ),
        )

    attempt, created = await enqueue_attempt(
        session,
        current_user.id,
        trigger_kind=TriggerKind.MANUAL,
        limits_override=limits_override,
    )
    await session.commit()
    return StartAttemptOut(
        attempt=_serialize_attempt(attempt, current_user.email),
        already_running=not created,
    )


@router.get("/attempts", response_model=AttemptListOut)
async def browse_attempts(
    current_user: CurrentUser,
    session: Annotated[AsyncSession, DBDep],
    outcome: Annotated[PhaseFilter | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> AttemptListOut:
    """Browse the current user's past attempts, newest first."""
    rows, total = await list_attempts(
        session,
        user_id=current_user.id,
        phase=outcome,
        limit=limit,
        offset=offset,
    )
    return AttemptListOut(
        items=[_serialize_attempt(a, email) for a, email in rows],
        total=total,
        limit=limit,
        offset=offset,
        has_more=(offset + len(rows)) < total,
    )


@router.get("/attempts/{attempt_id}", response_model=AttemptOut)
async def read_attempt(
    attempt_id: UUID,
    current_user: CurrentUser,
    session: Annotated[AsyncSession, DBDep],
) -> AttemptOut:
    """Inspect one of the current user's discovery attempts."""
    row = await get_attempt(session, attempt_id, user_id=current_user.id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Discovery attempt not found.")
    attempt, email = row
    return _serialize_attempt(attempt, email)


@router.post("/attempts/{attempt_id}/stop", response_model=AttemptOut)
async def stop_attempt(
    attempt_id: UUID,
    current_user: CurrentUser,
    session: Annotated[AsyncSession, DBDep],
) -> AttemptOut:
    """Stop one of the current user's in-progress discovery attempts."""
    real_actor = getattr(current_user, "_real_user", None)
    if real_actor is not None:
        attempt = await request_stop(
            session,
            attempt_id,
            actor_user_id=real_actor.id,
            owner_user_id=current_user.id,
            is_admin=True,
        )
        if attempt is None:
            raise HTTPException(
                status.HTTP_404_NOT_FOUND, "Discovery attempt not found."
            )
        await write_audit(
            session,
            actor_user_id=str(real_actor.id),
            actor_email=getattr(real_actor, "email", None),
            action="stop_discovery_attempt",
            target=str(attempt_id),
            payload=merge_impersonation_payload(
                current_user,
                {
                    "attempt_id": str(attempt_id),
                    "owner_user_id": str(attempt.user_id),
                    "phase": attempt.phase,
                },
            ),
            required=True,
        )
    else:
        attempt = await request_stop(
            session,
            attempt_id,
            actor_user_id=current_user.id,
            is_admin=False,
        )
        if attempt is None:
            raise HTTPException(
                status.HTTP_404_NOT_FOUND, "Discovery attempt not found."
            )
    await session.commit()
    return _serialize_attempt(attempt, current_user.email)


@router.get("/attempts/{attempt_id}/events", response_model=AttemptEventListOut)
async def read_attempt_events(
    attempt_id: UUID,
    current_user: CurrentUser,
    session: Annotated[AsyncSession, DBDep],
    after_seq: int = Query(default=0, ge=0),
    limit: int = Query(default=200, ge=1, le=500),
) -> AttemptEventListOut:
    """Read the time-ordered event log for one discovery attempt."""
    row = await get_attempt(session, attempt_id, user_id=current_user.id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Discovery attempt not found.")
    events = await list_attempt_events(
        session,
        attempt_id,
        after_seq=after_seq,
        limit=limit,
    )
    return AttemptEventListOut(
        attempt_id=attempt_id,
        items=[_serialize_event(ev) for ev in events],
    )


# ---------------------------------------------------------------------------
# Admin routes (read-only across all users + stop any attempt)
# ---------------------------------------------------------------------------


@admin_router.get("/overview", response_model=AdminDiscoveryOverviewOut)
async def admin_discovery_overview(
    _admin: Annotated[User, Depends(require_admin)],
    session: Annotated[AsyncSession, DBDep],
) -> AdminDiscoveryOverviewOut:
    """Operator health summary across all users."""
    data = await get_admin_discovery_health(session)
    return AdminDiscoveryOverviewOut(**data)


@admin_router.get("/attempts", response_model=AttemptListOut)
async def admin_browse_attempts(
    _admin: Annotated[User, Depends(require_admin)],
    session: Annotated[AsyncSession, DBDep],
    user_id: Annotated[UUID | None, Query()] = None,
    outcome: Annotated[PhaseFilter | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> AttemptListOut:
    """Browse discovery attempts across all users, read-only."""
    rows, total = await list_attempts(
        session,
        user_id=user_id,
        phase=outcome,
        limit=limit,
        offset=offset,
    )
    return AttemptListOut(
        items=[_serialize_attempt(a, email) for a, email in rows],
        total=total,
        limit=limit,
        offset=offset,
        has_more=(offset + len(rows)) < total,
    )


@admin_router.get("/attempts/{attempt_id}", response_model=AttemptOut)
async def admin_read_attempt(
    attempt_id: UUID,
    _admin: Annotated[User, Depends(require_admin)],
    session: Annotated[AsyncSession, DBDep],
) -> AttemptOut:
    """Read any user's discovery attempt."""
    row = await get_attempt(session, attempt_id, user_id=None)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Discovery attempt not found.")
    attempt, email = row
    return _serialize_attempt(attempt, email)


@admin_router.get("/attempts/{attempt_id}/events", response_model=AttemptEventListOut)
async def admin_read_attempt_events(
    attempt_id: UUID,
    _admin: Annotated[User, Depends(require_admin)],
    session: Annotated[AsyncSession, DBDep],
    after_seq: int = Query(default=0, ge=0),
    limit: int = Query(default=200, ge=1, le=500),
) -> AttemptEventListOut:
    """Read the time-ordered log of any user's discovery attempt."""
    row = await get_attempt(session, attempt_id, user_id=None)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Discovery attempt not found.")
    events = await list_attempt_events(
        session,
        attempt_id,
        after_seq=after_seq,
        limit=limit,
    )
    return AttemptEventListOut(
        attempt_id=attempt_id,
        items=[_serialize_event(ev) for ev in events],
    )


@admin_router.post("/attempts/{attempt_id}/stop", response_model=AttemptOut)
async def admin_stop_attempt(
    attempt_id: UUID,
    admin: Annotated[User, Depends(require_admin)],
    session: Annotated[AsyncSession, DBDep],
) -> AttemptOut:
    """Stop any user's in-progress discovery attempt as an administrator."""
    real_actor = getattr(admin, "_real_user", None) or admin
    attempt = await request_stop(
        session,
        attempt_id,
        actor_user_id=real_actor.id,
        is_admin=True,
    )
    if attempt is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Discovery attempt not found.")
    await write_audit(
        session,
        actor_user_id=str(real_actor.id),
        actor_email=getattr(real_actor, "email", None),
        action="stop_discovery_attempt",
        target=str(attempt_id),
        payload=merge_impersonation_payload(
            admin,
            {
                "attempt_id": str(attempt_id),
                "owner_user_id": str(attempt.user_id),
                "phase": attempt.phase,
            },
        ),
        required=True,
    )
    await session.commit()
    row = await get_attempt(session, attempt_id, user_id=None)
    email = row[1] if row is not None else None
    return _serialize_attempt(attempt, email)


__all__ = ["AttemptPhase", "admin_router", "router"]
