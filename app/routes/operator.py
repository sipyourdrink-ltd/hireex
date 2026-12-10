"""Lite operator surface: readiness, discovery activity, maintenance controls.

Every figure is read from a real source: a ``SELECT 1`` for the database, the
declared :data:`~app.services.maintenance.RETENTION_WINDOWS` for the retention
policy, the maintenance ledger for completed runs, the caller's discovery runs
for current activity, and the user's stored model settings for model readiness.
Redis is reported as configured or absent, never as probed, because no probe is
performed here.

Maintenance runs are executed through the real
:class:`~app.services.maintenance.MaintenanceService` for the caller only, and
the shared ledger is filtered by ``user_id`` so one account never sees another
account's run counts. Policies the service explicitly retains (``run_events``)
are labelled un-enforced instead of being presented as purged.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel
from sqlalchemy import text

from app.auth import identity
from app.db import session_scope
from app.demo import require_not_demo
from app.routes.discovery import scheduler_for, service_for
from app.services.maintenance import (
    RETENTION_WINDOWS,
    MaintenanceRun,
    MaintenanceService,
)
from app.settings_store import SettingsStore
from app.tables.identity import User
from domain.llm import LlmSettingsStore
from domain.run_state import DiscoveryRun

router = APIRouter()

HealthState = Literal["ok", "degraded", "unavailable", "unconfigured", "unknown"]
WindowUnit = Literal["days", "hours", "entries"]

MAINTENANCE_HISTORY_LIMIT = 20
DISCOVERY_HISTORY_LIMIT = 10
FAILED_STATUSES = frozenset({"failed", "limit_reached"})

# Each declared window maps to the policy name the service records and the
# unit the amount is expressed in. ``run_events`` is declared but the service
# reports it as retained: the append-only table has no application purge yet.
_WINDOW_POLICIES: tuple[tuple[str, str, WindowUnit, bool], ...] = (
    ("read_notifications_days", "read_notifications", "days", True),
    ("run_events_days", "run_events", "days", False),
    ("feedback_entries", "feedback", "entries", True),
    ("onboarding_draft_hours", "onboarding_draft", "hours", True),
    ("maintenance_runs_kept", "maintenance_runs", "entries", True),
)


class HealthCheck(BaseModel):
    state: HealthState
    code: str
    configured: bool | None = None
    detail: str | None = None


class HealthView(BaseModel):
    database: HealthCheck
    redis: HealthCheck
    model: HealthCheck
    static_export: HealthCheck
    discovery_job: HealthCheck


class RunSummary(BaseModel):
    id: str
    status: str
    created_at: datetime
    updated_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    wall_seconds: float
    network_calls: int
    tokens: int

    @classmethod
    def from_run(cls, run: DiscoveryRun) -> RunSummary:
        return cls(
            id=str(run.id),
            status=run.status,
            created_at=run.created_at,
            updated_at=run.updated_at,
            started_at=run.started_at,
            finished_at=run.stopped_at or run.completed_at,
            wall_seconds=run.usage.wall_seconds,
            network_calls=run.usage.network_calls,
            tokens=run.usage.tokens,
        )


class ScheduleSummary(BaseModel):
    enabled: bool
    interval_seconds: int
    next_run_at: datetime | None
    last_run_at: datetime | None


class RetentionWindow(BaseModel):
    policy: str
    amount: int
    unit: WindowUnit
    enforced: bool


class MaintenanceRunView(BaseModel):
    run_id: str
    started_at: datetime
    finished_at: datetime
    dry_run: bool
    removed: dict[str, int]
    errors: dict[str, str]
    retained: list[str]

    @classmethod
    def from_record(cls, record: dict[str, Any]) -> MaintenanceRunView | None:
        try:
            return cls(
                run_id=str(record["run_id"]),
                started_at=datetime.fromisoformat(str(record["started_at"])),
                finished_at=datetime.fromisoformat(str(record["finished_at"])),
                dry_run=bool(record.get("dry_run", False)),
                removed={
                    str(key): int(value)
                    for key, value in dict(record.get("removed") or {}).items()
                },
                errors={
                    str(key): str(value)
                    for key, value in dict(record.get("errors") or {}).items()
                },
                retained=[str(item) for item in record.get("retained") or []],
            )
        except (KeyError, TypeError, ValueError):
            return None

    @classmethod
    def from_run(cls, run: MaintenanceRun) -> MaintenanceRunView:
        return cls(
            run_id=str(run.run_id),
            started_at=run.started_at,
            finished_at=run.finished_at,
            dry_run=run.dry_run,
            removed=run.removed,
            errors=run.errors,
            retained=list(run.retained),
        )


class MaintenanceView(BaseModel):
    windows: list[RetentionWindow]
    runs: list[MaintenanceRunView]
    last_run_at: datetime | None


class OperatorStatus(BaseModel):
    checked_at: datetime
    mode: Literal["lite", "authenticated"]
    health: HealthView
    current_run: RunSummary | None
    last_failed_run: RunSummary | None
    discovery_schedule: ScheduleSummary | None
    maintenance: MaintenanceView


class MaintenanceRunResponse(BaseModel):
    run: MaintenanceRunView
    maintenance: MaintenanceView


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


def _data_dir(request: Request) -> Any:
    store: SettingsStore = request.app.state.settings_store
    return store.data_dir


def _retention_windows() -> list[RetentionWindow]:
    windows: list[RetentionWindow] = []
    for key, policy, unit, enforced in _WINDOW_POLICIES:
        windows.append(
            RetentionWindow(
                policy=policy,
                amount=int(RETENTION_WINDOWS[key]),
                unit=unit,
                enforced=enforced,
            )
        )
    return windows


def _maintenance_view(service: MaintenanceService, user_id: Any) -> MaintenanceView:
    records = service.history(limit=MAINTENANCE_HISTORY_LIMIT * 4)
    runs: list[MaintenanceRunView] = []
    for record in reversed(records):
        if str(record.get("user_id")) != str(user_id):
            continue
        view = MaintenanceRunView.from_record(record)
        if view is not None:
            runs.append(view)
        if len(runs) >= MAINTENANCE_HISTORY_LIMIT:
            break
    return MaintenanceView(
        windows=_retention_windows(),
        runs=runs,
        last_run_at=runs[0].finished_at if runs else None,
    )


async def _database_check(user: User) -> HealthCheck:
    try:
        async with session_scope(user_id=user.id) as session:
            await session.execute(text("SELECT 1"))
    except Exception:
        return HealthCheck(state="unavailable", code="query_failed")
    return HealthCheck(state="ok", code="query_ok")


def _redis_check(request: Request) -> HealthCheck:
    settings = request.app.state.settings
    configured = bool(getattr(settings, "redis_url", None))
    if configured:
        return HealthCheck(
            state="unknown", code="configured_not_probed", configured=True
        )
    return HealthCheck(state="unconfigured", code="not_configured", configured=False)


def _model_check(request: Request, user: User) -> HealthCheck:
    try:
        view = LlmSettingsStore(_data_dir(request)).view(user.id)
    except Exception:
        return HealthCheck(state="unavailable", code="settings_unreadable")
    if view.provider == "none" or not view.model:
        return HealthCheck(state="unconfigured", code="model_not_configured")
    return HealthCheck(
        state="ok", code="model_configured", detail=f"{view.provider}/{view.model}"
    )


def _static_check(request: Request) -> HealthCheck:
    readiness = getattr(request.app.state, "readiness", None)
    checks = readiness.checks() if readiness is not None else None
    if checks is None:
        return HealthCheck(state="unknown", code="not_reported")
    if not checks.get("static_required", True):
        return HealthCheck(state="ok", code="not_required")
    if checks.get("static"):
        return HealthCheck(state="ok", code="verified")
    return HealthCheck(state="unavailable", code="export_missing")


async def _discovery_activity(
    request: Request, user: User
) -> tuple[HealthCheck, ScheduleSummary | None, RunSummary | None, RunSummary | None]:
    try:
        page = await service_for(request).history(
            user.id, page=1, page_size=DISCOVERY_HISTORY_LIMIT
        )
    except Exception:
        return (
            HealthCheck(state="unavailable", code="runs_unreadable"),
            None,
            None,
            None,
        )
    runs = [RunSummary.from_run(run) for run in page.items]
    current = runs[0] if runs else None
    failed = next((run for run in runs if run.status in FAILED_STATUSES), None)
    schedule: ScheduleSummary | None
    job: HealthCheck
    try:
        configured = await scheduler_for(request).get(user.id)
    except Exception:
        return (
            HealthCheck(state="degraded", code="schedule_unreadable"),
            None,
            current,
            failed,
        )
    schedule = ScheduleSummary(
        enabled=configured.enabled,
        interval_seconds=configured.interval_seconds,
        next_run_at=configured.next_run_at,
        last_run_at=configured.last_run_at,
    )
    job = HealthCheck(
        state="ok" if configured.enabled else "degraded",
        code="scheduled" if configured.enabled else "disabled",
    )
    return job, schedule, current, failed


@router.get("/api/operator/status", response_model=OperatorStatus)
async def operator_status(
    request: Request,
    response: Response,
    user: User = Depends(identity),
) -> OperatorStatus:
    _no_store(response)
    job, schedule, current, failed = await _discovery_activity(request, user)
    service = MaintenanceService(_data_dir(request))
    settings = request.app.state.settings
    return OperatorStatus(
        checked_at=datetime.now(UTC),
        mode="lite" if getattr(settings, "local_single_user", False) else "authenticated",
        health=HealthView(
            database=await _database_check(user),
            redis=_redis_check(request),
            model=_model_check(request, user),
            static_export=_static_check(request),
            discovery_job=job,
        ),
        current_run=current,
        last_failed_run=failed,
        discovery_schedule=schedule,
        maintenance=_maintenance_view(service, user.id),
    )


@router.post("/api/operator/maintenance/run", response_model=MaintenanceRunResponse)
async def run_maintenance(
    request: Request,
    response: Response,
    user: User = Depends(identity),
) -> MaintenanceRunResponse:
    require_not_demo(request)
    _no_store(response)
    service = MaintenanceService(_data_dir(request))
    run = await service.run(user.id)
    return MaintenanceRunResponse(
        run=MaintenanceRunView.from_run(run),
        maintenance=_maintenance_view(service, user.id),
    )


__all__ = [
    "MaintenanceRunResponse",
    "OperatorStatus",
    "router",
]
