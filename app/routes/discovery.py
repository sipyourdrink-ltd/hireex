"""Discovery run control, history, detail and schedule routes.

Tests build a local application and include this router; nothing is registered
globally. Every route reads the caller's identity through the existing FastAPI
dependency and operates only on that user's runs under row-level security.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal, cast
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from app.auth import identity
from app.db import session_scope
from app.demo import require_not_demo
from app.services.discovery import (
    DiscoveryService,
    ExecutionOutcome,
    RunMode,
    start_discovery,
)
from app.services.scheduler import (
    DiscoverySchedule,
    SchedulePatch,
    Scheduler,
    ScheduleStore,
    TriggerRecord,
)
from app.settings_store import SettingsStore
from app.tables.discovery import LeaseLost, RunNotFound
from app.tables.identity import User
from domain.job_query import JobFilter, query_execution_matches
from domain.run_state import (
    RUN_STATUSES,
    InvalidTransition,
    RunLimits,
    RunUsage,
    StopActor,
)

router = APIRouter()

StatusName = Literal[
    "queued",
    "active",
    "paused",
    "completed",
    "stopped_by_user",
    "limit_reached",
    "failed",
]


class RunView(BaseModel):
    id: UUID
    status: StatusName
    limits: RunLimits
    usage: RunUsage
    stop_actor: StopActor | None = None
    stop_reason: str | None = None
    created_at: datetime
    updated_at: datetime
    started_at: datetime | None = None
    activated_at: datetime | None = None
    paused_at: datetime | None = None
    stopped_at: datetime | None = None
    completed_at: datetime | None = None
    heartbeat_at: datetime | None = None
    lease_expires_at: datetime | None = None

    @classmethod
    def from_run(cls, run: Any) -> RunView:
        return cls(
            id=run.id,
            status=run.status,
            limits=run.limits,
            usage=run.usage,
            stop_actor=run.stop_actor,
            stop_reason=run.stop_reason,
            created_at=run.created_at,
            updated_at=run.updated_at,
            started_at=run.started_at,
            activated_at=run.activated_at,
            paused_at=run.paused_at,
            stopped_at=run.stopped_at,
            completed_at=run.completed_at,
            heartbeat_at=run.heartbeat_at,
            lease_expires_at=run.lease_expires_at,
        )


class FailureView(BaseModel):
    source: str
    reason: str
    refused: bool


class ExecutionMatch(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    title: str
    company: str
    source: str
    url: str
    location: str | None
    score: float | None


class ExecutionView(BaseModel):
    run: RunView
    executed: bool
    scope: Literal["this_execution", "unavailable"]
    matches: list[ExecutionMatch] | None
    postings_collected: int
    accepted: int
    requests_made: int
    failures: list[FailureView]


class StartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: RunMode | None = None
    limits: RunLimits | None = None


class ControlRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str | None = Field(default=None, max_length=500)


class RunHistoryView(BaseModel):
    items: list[RunView]
    total: int
    page: int
    page_size: int


class ScheduleView(BaseModel):
    enabled: bool
    interval_seconds: int
    mode: RunMode
    next_run_at: datetime | None
    last_run_at: datetime | None
    last_run_id: UUID | None
    triggers: list[TriggerRecord]

    @classmethod
    def from_schedule(cls, schedule: DiscoverySchedule) -> ScheduleView:
        return cls(
            enabled=schedule.enabled,
            interval_seconds=schedule.interval_seconds,
            mode=schedule.mode,
            next_run_at=schedule.next_run_at,
            last_run_at=schedule.last_run_at,
            last_run_id=schedule.last_run_id,
            triggers=schedule.triggers,
        )


def _store(request: Request) -> SettingsStore:
    store: SettingsStore = request.app.state.settings_store
    return store


def service_for(request: Request) -> DiscoveryService:
    existing = getattr(request.app.state, "discovery_service", None)
    if isinstance(existing, DiscoveryService):
        return existing
    return DiscoveryService(
        _store(request),
        registry_factory=getattr(request.app.state, "discovery_registry_factory", None),
        clock=getattr(request.app.state, "discovery_clock", None),
        control_poll_seconds=getattr(
            request.app.state, "discovery_control_poll_seconds", 1.0
        ),
        ingest_batch=getattr(request.app.state, "discovery_ingest_batch", 50),
        post_processor=getattr(request.app.state, "discovery_post_processor", None),
    )


def scheduler_for(request: Request) -> Scheduler:
    existing = getattr(request.app.state, "discovery_scheduler", None)
    if isinstance(existing, Scheduler):
        return existing
    root = getattr(request.app.state, "schedule_store", None)
    store = root if isinstance(root, ScheduleStore) else ScheduleStore(_store(request).data_dir)
    settings_store = _store(request)

    async def _eligible(user_id: UUID) -> bool:
        settings = await settings_store.get(user_id)
        return bool(settings.auto_pipeline)

    return Scheduler(
        store=store,
        discovery=service_for(request),
        clock=getattr(request.app.state, "discovery_clock", None) or _now_callable,
        eligible=_eligible,
    )


def _now_callable() -> datetime:
    return datetime.now(UTC)


def _default_mode(request: Request) -> RunMode:
    configured = getattr(request.app.state, "discovery_default_mode", None)
    if configured in ("lite", "standard"):
        return cast(RunMode, configured)
    settings = request.app.state.settings
    return "lite" if getattr(settings, "local_single_user", False) else "standard"


def _not_found(run_id: UUID) -> HTTPException:
    return HTTPException(status_code=404, detail=f"discovery run {run_id} does not exist")


def _conflict(error: Exception) -> HTTPException:
    return HTTPException(status_code=409, detail=str(error))


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


@router.post("/api/discovery/runs", response_model=RunView)
async def start_run(
    request: Request,
    response: Response,
    payload: StartRequest | None = None,
    user: User = Depends(identity),
) -> RunView:
    require_not_demo(request)
    _no_store(response)
    service = service_for(request)
    explicit = payload.mode if payload is not None else None
    mode = explicit if explicit is not None else _default_mode(request)
    limits = payload.limits if payload is not None else None
    run = await start_discovery(
        _store(request), user.id, mode=mode, limits=limits, service=service
    )
    return RunView.from_run(run)


@router.get("/api/discovery/runs", response_model=RunHistoryView)
async def list_runs(
    request: Request,
    response: Response,
    status: str | None = None,
    page: int = 1,
    page_size: int = 20,
    user: User = Depends(identity),
) -> RunHistoryView:
    _no_store(response)
    if status is not None and status not in RUN_STATUSES:
        raise HTTPException(status_code=422, detail="unknown run status")
    try:
        result = await service_for(request).history(
            user.id, status=status, page=page, page_size=page_size
        )
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error)) from None
    return RunHistoryView(
        items=[RunView.from_run(run) for run in result.items],
        total=result.total,
        page=result.page,
        page_size=result.page_size,
    )


@router.get("/api/discovery/runs/{run_id}", response_model=RunView)
async def get_run(
    run_id: UUID,
    request: Request,
    response: Response,
    user: User = Depends(identity),
) -> RunView:
    _no_store(response)
    run = await service_for(request).get_run(user.id, run_id)
    if run is None:
        raise _not_found(run_id)
    return RunView.from_run(run)


async def _control(
    request: Request, user: User, run_id: UUID, action: str, reason: str | None
) -> Any:
    service = service_for(request)
    try:
        if action == "stop":
            return await service.stop(user.id, run_id, reason=reason)
        if action == "pause":
            return await service.pause(user.id, run_id)
        return await service.resume(user.id, run_id)
    except RunNotFound:
        raise _not_found(run_id) from None
    except (InvalidTransition, LeaseLost) as error:
        raise _conflict(error) from None


@router.post("/api/discovery/runs/{run_id}/stop", response_model=RunView)
async def stop_run(
    run_id: UUID,
    request: Request,
    response: Response,
    payload: ControlRequest | None = None,
    user: User = Depends(identity),
) -> RunView:
    _no_store(response)
    run = await _control(
        request, user, run_id, "stop", payload.reason if payload is not None else None
    )
    return RunView.from_run(run)


@router.post("/api/discovery/runs/{run_id}/pause", response_model=RunView)
async def pause_run(
    run_id: UUID,
    request: Request,
    response: Response,
    user: User = Depends(identity),
) -> RunView:
    _no_store(response)
    return RunView.from_run(await _control(request, user, run_id, "pause", None))


@router.post("/api/discovery/runs/{run_id}/resume", response_model=RunView)
async def resume_run(
    run_id: UUID,
    request: Request,
    response: Response,
    user: User = Depends(identity),
) -> RunView:
    require_not_demo(request)
    _no_store(response)
    return RunView.from_run(await _control(request, user, run_id, "resume", None))


@router.post("/api/discovery/runs/{run_id}/execute", response_model=ExecutionView)
async def execute_run(
    run_id: UUID,
    request: Request,
    response: Response,
    user: User = Depends(identity),
    include_matches: bool = False,
) -> ExecutionView:
    """Run one bounded slice in-process; the worker uses the same service call."""

    require_not_demo(request)
    _no_store(response)
    service = service_for(request)
    try:
        runner = getattr(request.app.state, "automation_runner", None)
        execute = getattr(runner, "execute_with_auto_match", None)
        if callable(execute):
            outcome: ExecutionOutcome = await execute(user.id, run_id)
        else:
            outcome = await service.execute(user.id, run_id)
    except RunNotFound:
        raise _not_found(run_id) from None
    except InvalidTransition as error:
        raise _conflict(error) from None
    matches = None
    if include_matches and outcome.executed and outcome.run.status == "completed":
        settings = await _store(request).get(user.id)
        filter = JobFilter(action="open", archived=False, sort="adjusted", page_size=5)
        async with session_scope(user_id=user.id) as session:
            jobs = await query_execution_matches(
                session,
                user_id=user.id,
                filter=filter.with_blocked(settings.blocked_companies),
                posting_ids=outcome.posting_ids,
            )
        matches = [ExecutionMatch.model_validate(job) for job in jobs]
    return ExecutionView(
        run=RunView.from_run(outcome.run),
        executed=outcome.executed,
        scope="this_execution" if matches is not None else "unavailable",
        matches=matches,
        postings_collected=outcome.postings_collected,
        accepted=outcome.accepted,
        requests_made=outcome.requests_made,
        failures=[
            FailureView(source=item.source, reason=item.reason, refused=item.refused)
            for item in outcome.failures
        ],
    )


@router.get("/api/discovery/schedule", response_model=ScheduleView)
async def get_schedule(
    request: Request, response: Response, user: User = Depends(identity)
) -> ScheduleView:
    _no_store(response)
    return ScheduleView.from_schedule(await scheduler_for(request).get(user.id))


@router.put("/api/discovery/schedule", response_model=ScheduleView)
async def update_schedule(
    patch: SchedulePatch,
    request: Request,
    response: Response,
    user: User = Depends(identity),
) -> ScheduleView:
    require_not_demo(request)
    _no_store(response)
    schedule = await scheduler_for(request).configure(user.id, patch)
    return ScheduleView.from_schedule(schedule)


@router.delete("/api/discovery/schedule", response_model=ScheduleView)
async def disable_schedule(
    request: Request, response: Response, user: User = Depends(identity)
) -> ScheduleView:
    require_not_demo(request)
    _no_store(response)
    return ScheduleView.from_schedule(await scheduler_for(request).disable(user.id))


@router.get("/api/discovery/schedule/triggers", response_model=list[TriggerRecord])
async def schedule_triggers(
    request: Request, response: Response, user: User = Depends(identity)
) -> list[TriggerRecord]:
    _no_store(response)
    return await scheduler_for(request).triggers(user.id)


__all__ = ["router", "RunView", "ScheduleView", "service_for", "scheduler_for"]
