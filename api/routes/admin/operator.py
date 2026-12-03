"""Operator and admin console API routes (Sections 1-5).

Mounted under ``/admin/operator`` inside :func:`api.routes.admin.build_admin_router`,
gated by ``Depends(require_admin)``:
- Lite mode exposes only context, Section 1 (model check), and Section 2 (jobs).
  Sections 3-5 return 403 in lite mode.
- Multi-user mode exposes all five sections plus the read-only audit log.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from api.dependencies import DBDep
from api.deps.auth import require_admin
from core.admin.operator_service import (
    JobRunner,
    LastAdminGuardError,
    OperatorKeyPolicyError,
    OperatorModelCaller,
    SessionFactory,
    change_user_role,
    create_operator_invite,
    deactivate_user,
    get_background_job_runs,
    get_discovery_monitor,
    get_operator_model_status,
    get_user_pipeline_overview,
    is_lite_mode,
    list_background_jobs,
    list_operator_audit,
    list_operator_users,
    purge_expired_deleted_users,
    reactivate_user,
    remove_queued_attempt,
    run_background_job_now,
    run_operator_model_check,
    schedule_user_deletion,
    set_discovery_paused,
    start_admin_discovery_for_user,
    toggle_background_job,
    undo_user_deletion,
    withdraw_operator_invite,
)
from core.alerts.mailer import MailTransport, OperatorMailConfig
from core.db.engine import get_maintenance_session
from core.db.models import User

router = APIRouter(prefix="/operator", tags=["admin", "operator"])

# Injectable hooks for offline unit tests.
_operator_model_caller: OperatorModelCaller | None = None
_job_runner: JobRunner | None = None
_job_session_factory: SessionFactory = get_maintenance_session
_mail_transport: MailTransport | None = None


def _require_multi_user_mode() -> None:
    if is_lite_mode():
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "This operator section is only available in multi-user mode.",
        )


def _real_actor(admin: User) -> User:
    real = getattr(admin, "_real_user", None)
    return real if isinstance(real, User) else admin


# ---------------------------------------------------------------------------
# Request / Response schemas
# ---------------------------------------------------------------------------


class OperatorContextOut(BaseModel):
    mode: Literal["lite", "multi_user"]
    lite_mode: bool
    mail_configured: bool
    visible_sections: list[str]


class ModelCheckIn(BaseModel):
    provider: Literal["local", "openai_compatible"] = "local"
    base_url: str | None = Field(default=None, max_length=500)
    model: str = Field(min_length=1, max_length=200)
    api_key: str | None = Field(default=None, max_length=500)
    save_config: bool = False
    prompt: str | None = Field(default=None, max_length=500)


class JobToggleIn(BaseModel):
    enabled: bool


class InviteCreateIn(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    expires_in_hours: int = Field(default=168, ge=1, le=24 * 30)
    send_email: bool = False


class RoleChangeIn(BaseModel):
    role: Literal["user", "admin"]


class ScheduleDeleteIn(BaseModel):
    confirm_email: str = Field(min_length=3, max_length=320)
    undo_seconds: int = Field(default=300, ge=1, le=30 * 24 * 3600)


class PauseDiscoveryIn(BaseModel):
    reason: str | None = Field(default=None, max_length=300)


# ---------------------------------------------------------------------------
# 0. Context (lite vs multi-user) & Audit
# ---------------------------------------------------------------------------


@router.get("/context", response_model=OperatorContextOut)
async def operator_context(
    _admin: Annotated[User, Depends(require_admin)],
) -> OperatorContextOut:
    """Report deployment mode (lite vs multi-user) and visible operator sections."""
    lite = is_lite_mode()
    mail_cfg = OperatorMailConfig.from_env()
    sections = (
        ["model_check", "jobs"]
        if lite
        else ["model_check", "jobs", "users", "pipeline", "discovery_monitor"]
    )
    return OperatorContextOut(
        mode="lite" if lite else "multi_user",
        lite_mode=lite,
        mail_configured=mail_cfg.is_configured,
        visible_sections=sections,
    )


@router.get("/audit")
async def operator_audit_log(
    _admin: Annotated[User, Depends(require_admin)],
    session: Annotated[AsyncSession, DBDep],
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> dict[str, Any]:
    """Read recent append-only operator audit entries (no secrets)."""
    items = await list_operator_audit(session, limit=limit)
    return {"items": items}


# ---------------------------------------------------------------------------
# 1. Operator model check (lite + multi-user)
# ---------------------------------------------------------------------------


@router.get("/model-check")
async def read_model_check(
    _admin: Annotated[User, Depends(require_admin)],
    session: Annotated[AsyncSession, DBDep],
) -> dict[str, Any]:
    """Return configured operator model, host only, key_set flag, and last check."""
    return await get_operator_model_status(session)


@router.post("/model-check")
async def execute_model_check(
    body: ModelCheckIn,
    admin: Annotated[User, Depends(require_admin)],
    session: Annotated[AsyncSession, DBDep],
) -> dict[str, Any]:
    """Send a harmless test prompt using only the operator's local model or key."""
    try:
        res = await run_operator_model_check(
            session,
            actor=_real_actor(admin),
            provider=body.provider,
            base_url=body.base_url,
            model=body.model,
            api_key=body.api_key,
            save_config=body.save_config,
            prompt=body.prompt,
            caller=_operator_model_caller,
        )
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc
    await session.commit()
    return res


# ---------------------------------------------------------------------------
# 2. Background jobs (lite + multi-user)
# ---------------------------------------------------------------------------


@router.get("/jobs")
async def browse_background_jobs(
    _admin: Annotated[User, Depends(require_admin)],
    session: Annotated[AsyncSession, DBDep],
) -> dict[str, Any]:
    """List all scheduled maintenance and discovery jobs with logs and next run."""
    items = await list_background_jobs(session)
    return {"items": items}


@router.put("/jobs/{task_id}")
async def update_background_job(
    task_id: str,
    body: JobToggleIn,
    admin: Annotated[User, Depends(require_admin)],
    session: Annotated[AsyncSession, DBDep],
) -> dict[str, Any]:
    """Enable or disable a scheduled background job."""
    try:
        updated = await toggle_background_job(
            session,
            task_id=task_id,
            enabled=body.enabled,
            actor=_real_actor(admin),
        )
    except KeyError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    await session.commit()
    return updated


@router.post("/jobs/{task_id}/run-now")
async def trigger_background_job_now(
    task_id: str,
    admin: Annotated[User, Depends(require_admin)],
    session: Annotated[AsyncSession, DBDep],
) -> dict[str, Any]:
    """Run one background job immediately unless already running or user-keyed."""
    try:
        res = await run_background_job_now(
            session,
            session_factory=_job_session_factory,
            task_id=task_id,
            actor=_real_actor(admin),
            runner=_job_runner,
        )
    except KeyError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except OperatorKeyPolicyError as exc:
        await session.commit()
        raise HTTPException(status.HTTP_403_FORBIDDEN, str(exc)) from exc
    await session.commit()
    return res


@router.get("/jobs/{task_id}/runs")
async def read_background_job_runs(
    task_id: str,
    _admin: Annotated[User, Depends(require_admin)],
    session: Annotated[AsyncSession, DBDep],
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
) -> dict[str, Any]:
    """Return recent run log entries for one scheduled job."""
    try:
        runs = await get_background_job_runs(session, task_id, limit=limit)
    except KeyError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    return {"task_id": task_id, "items": runs}


# ---------------------------------------------------------------------------
# 3. Users & Invitations (multi-user only)
# ---------------------------------------------------------------------------


@router.get("/users")
async def browse_operator_users(
    _admin: Annotated[User, Depends(require_admin)],
    session: Annotated[AsyncSession, DBDep],
) -> dict[str, Any]:
    """List users with role, state, last-seen, and activity counts only."""
    _require_multi_user_mode()
    data = await list_operator_users(session)
    await session.commit()
    return data


@router.post("/invites", status_code=status.HTTP_201_CREATED)
async def create_invite(
    body: InviteCreateIn,
    admin: Annotated[User, Depends(require_admin)],
    session: Annotated[AsyncSession, DBDep],
) -> dict[str, Any]:
    """Create an expirable copyable-link invite (and optionally send by email)."""
    _require_multi_user_mode()
    try:
        inv = await create_operator_invite(
            session,
            email=body.email,
            actor=_real_actor(admin),
            expires_in_hours=body.expires_in_hours,
            send_email=body.send_email,
            mail_transport=_mail_transport,
        )
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc
    await session.commit()
    return inv


@router.post("/invites/{invite_id}/withdraw")
async def withdraw_invite(
    invite_id: UUID,
    admin: Annotated[User, Depends(require_admin)],
    session: Annotated[AsyncSession, DBDep],
) -> dict[str, Any]:
    """Withdraw a pending invitation so its link can no longer be used."""
    _require_multi_user_mode()
    inv = await withdraw_operator_invite(
        session, invite_id=invite_id, actor=_real_actor(admin)
    )
    if inv is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Invitation not found.")
    await session.commit()
    return inv


@router.post("/users/{user_id}/deactivate")
async def admin_deactivate_user(
    user_id: UUID,
    admin: Annotated[User, Depends(require_admin)],
    session: Annotated[AsyncSession, DBDep],
) -> dict[str, Any]:
    """Deactivate a user: block sign-in, pause scheduled jobs, keep all data."""
    _require_multi_user_mode()
    try:
        res = await deactivate_user(
            session, target_user_id=user_id, actor=_real_actor(admin)
        )
    except KeyError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except LastAdminGuardError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    await session.commit()
    return res


@router.post("/users/{user_id}/reactivate")
async def admin_reactivate_user(
    user_id: UUID,
    admin: Annotated[User, Depends(require_admin)],
    session: Annotated[AsyncSession, DBDep],
) -> dict[str, Any]:
    """Reactivate a user: restore sign-in and previously enabled scheduled jobs."""
    _require_multi_user_mode()
    try:
        res = await reactivate_user(
            session, target_user_id=user_id, actor=_real_actor(admin)
        )
    except KeyError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    await session.commit()
    return res


@router.post("/users/{user_id}/role")
async def admin_change_user_role(
    user_id: UUID,
    body: RoleChangeIn,
    admin: Annotated[User, Depends(require_admin)],
    session: Annotated[AsyncSession, DBDep],
) -> dict[str, Any]:
    """Change a user's role between 'user' and 'admin' (protects last admin)."""
    _require_multi_user_mode()
    try:
        res = await change_user_role(
            session,
            target_user_id=user_id,
            role=body.role,
            actor=_real_actor(admin),
        )
    except KeyError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except LastAdminGuardError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc
    await session.commit()
    return res


@router.post("/users/{user_id}/delete")
async def admin_schedule_user_delete(
    user_id: UUID,
    body: ScheduleDeleteIn,
    admin: Annotated[User, Depends(require_admin)],
    session: Annotated[AsyncSession, DBDep],
) -> dict[str, Any]:
    """Schedule permanent removal of a user after an operator-set undo window."""
    _require_multi_user_mode()
    try:
        res = await schedule_user_deletion(
            session,
            target_user_id=user_id,
            confirm_email=body.confirm_email,
            undo_seconds=body.undo_seconds,
            actor=_real_actor(admin),
        )
    except KeyError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except LastAdminGuardError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    await session.commit()
    return res


@router.post("/users/{user_id}/undo-delete")
async def admin_undo_user_delete(
    user_id: UUID,
    admin: Annotated[User, Depends(require_admin)],
    session: Annotated[AsyncSession, DBDep],
) -> dict[str, Any]:
    """Cancel a pending user deletion while the undo window is still open."""
    _require_multi_user_mode()
    try:
        res = await undo_user_deletion(
            session, target_user_id=user_id, actor=_real_actor(admin)
        )
    except KeyError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except ValueError as exc:
        await session.commit()
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    await session.commit()
    return res


@router.post("/users/purge-expired")
async def admin_purge_expired_users(
    admin: Annotated[User, Depends(require_admin)],
    session: Annotated[AsyncSession, DBDep],
    as_of: Annotated[datetime | None, Query()] = None,
) -> dict[str, Any]:
    """Permanently purge any pending deletions whose undo period has ended."""
    _require_multi_user_mode()
    purged = await purge_expired_deleted_users(
        session, actor=_real_actor(admin), now=as_of
    )
    await session.commit()
    return {"purged_count": len(purged), "purged_emails": purged}


# ---------------------------------------------------------------------------
# 4. Per-user pipeline overview (multi-user only)
# ---------------------------------------------------------------------------


@router.get("/users/{user_id}/pipeline")
async def read_user_pipeline(
    user_id: UUID,
    _admin: Annotated[User, Depends(require_admin)],
    session: Annotated[AsyncSession, DBDep],
) -> dict[str, Any]:
    """Counts, last discovery attempt, sanitized errors, and collect-only run eligibility."""
    _require_multi_user_mode()
    try:
        return await get_user_pipeline_overview(session, target_user_id=user_id)
    except KeyError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc


@router.post(
    "/users/{user_id}/run-discovery",
    status_code=status.HTTP_202_ACCEPTED,
)
async def trigger_user_discovery(
    user_id: UUID,
    admin: Annotated[User, Depends(require_admin)],
    session: Annotated[AsyncSession, DBDep],
) -> dict[str, Any]:
    """Queue a collect-only discovery run ONLY when it spends no user key."""
    _require_multi_user_mode()
    try:
        res = await start_admin_discovery_for_user(
            session,
            target_user_id=user_id,
            actor=_real_actor(admin),
        )
    except KeyError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except OperatorKeyPolicyError as exc:
        await session.commit()
        raise HTTPException(status.HTTP_403_FORBIDDEN, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    await session.commit()
    return res


# ---------------------------------------------------------------------------
# 5. Discovery monitor additions (multi-user only)
# ---------------------------------------------------------------------------


@router.get("/discovery/monitor")
async def read_discovery_monitor(
    _admin: Annotated[User, Depends(require_admin)],
    session: Annotated[AsyncSession, DBDep],
) -> dict[str, Any]:
    """Ordered waiting queue, pause state, and source-grouped failures across users."""
    _require_multi_user_mode()
    return await get_discovery_monitor(session)


@router.delete("/discovery/queue/{attempt_id}")
async def delete_queued_discovery_run(
    attempt_id: UUID,
    admin: Annotated[User, Depends(require_admin)],
    session: Annotated[AsyncSession, DBDep],
) -> dict[str, Any]:
    """Remove a waiting (queued) discovery attempt from the queue."""
    _require_multi_user_mode()
    try:
        removed = await remove_queued_attempt(
            session, attempt_id=attempt_id, actor=_real_actor(admin)
        )
    except ValueError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    if not removed:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Waiting run not found.")
    await session.commit()
    return {"removed": True, "attempt_id": str(attempt_id)}


@router.post("/discovery/pause")
async def pause_discovery_runs(
    admin: Annotated[User, Depends(require_admin)],
    session: Annotated[AsyncSession, DBDep],
    body: PauseDiscoveryIn | None = None,
) -> dict[str, Any]:
    """Pause starting new discovery runs service-wide; active runs continue."""
    _require_multi_user_mode()
    data = await set_discovery_paused(
        session,
        paused=True,
        actor=_real_actor(admin),
        reason=body.reason if body else None,
    )
    await session.commit()
    return data


@router.post("/discovery/resume")
async def resume_discovery_runs(
    admin: Annotated[User, Depends(require_admin)],
    session: Annotated[AsyncSession, DBDep],
) -> dict[str, Any]:
    """Resume starting waiting discovery runs in FIFO order."""
    _require_multi_user_mode()
    data = await set_discovery_paused(
        session,
        paused=False,
        actor=_real_actor(admin),
    )
    await session.commit()
    return data


__all__ = ["router"]
