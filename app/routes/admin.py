"""Administrative API: accounts, sessions, jobs, discovery, monitoring, audit.

Every route depends on :func:`app.auth.require_admin`; a missing identity gets
``401`` and an authenticated non-administrator gets ``403`` before any data is
read. Mutations are audited by :mod:`app.services.admin`. Unsafe requests are
CSRF-checked by the installed session verifier.
"""

from __future__ import annotations

from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field

from app.auth import require_admin
from app.config import Settings
from app.demo import require_not_demo
from app.services import admin as service
from app.services.admin import (
    AdminError,
    AdminInvitation,
    AdminRun,
    AdminSession,
    AdminUser,
    AdminUserDetail,
    AuditEntry,
    InvitationResult,
    JobPage,
    Monitoring,
    RunPage,
    UserPage,
)
from app.services.mail import MailError
from app.tables.identity import User

router = APIRouter()

def _valid_invitation_email(email: str) -> bool:
    """Check the existing address shape with one pass and no backtracking."""
    if any(character.isspace() for character in email):
        return False
    local, separator, domain = email.partition("@")
    return bool(local and separator and "@" not in domain and "." in domain[1:-1])


class StateRequest(BaseModel):
    state: Literal["active", "deactivated", "deleted", "restored"]


class InvitationRequest(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    role: Literal["admin", "member"] = "member"


class StopRunRequest(BaseModel):
    reason: str = Field(min_length=1, max_length=500)


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


def _failure(error: AdminError) -> HTTPException:
    return HTTPException(status_code=error.status_code, detail=error.detail)


@router.get("/api/admin/users", response_model=UserPage)
async def list_users(
    response: Response,
    search: str | None = Query(default=None, max_length=200),  # noqa: B008
    status_filter: Literal["active", "deactivated", "deleted"] | None = Query(  # noqa: B008
        default=None, alias="status"
    ),
    page: int = Query(default=1, ge=1),  # noqa: B008
    page_size: int = Query(default=20, ge=1, le=100),  # noqa: B008
    actor: User = Depends(require_admin),
) -> UserPage:
    _no_store(response)
    return await service.list_users(
        actor,
        search=search.strip() if search else None,
        status_filter=status_filter,
        page=page,
        page_size=page_size,
    )


@router.get("/api/admin/users/{user_id}", response_model=AdminUserDetail)
async def get_user(
    user_id: UUID, response: Response, actor: User = Depends(require_admin)
) -> AdminUserDetail:
    _no_store(response)
    try:
        return await service.get_user(actor, user_id)
    except AdminError as error:
        raise _failure(error) from None


@router.post("/api/admin/users/{user_id}/state", response_model=AdminUser)
async def set_user_state(
    user_id: UUID,
    body: StateRequest,
    request: Request,
    response: Response,
    actor: User = Depends(require_admin),
) -> AdminUser:
    require_not_demo(request)
    _no_store(response)
    try:
        return await service.set_user_state(actor, user_id, body.state)
    except AdminError as error:
        raise _failure(error) from None


@router.post("/api/admin/users/{user_id}/purge")
async def purge_user(
    user_id: UUID, request: Request, response: Response, actor: User = Depends(require_admin)
) -> dict[str, Any]:
    require_not_demo(request)
    _no_store(response)
    try:
        return await service.purge_user(actor, user_id)
    except AdminError as error:
        raise _failure(error) from None


@router.get("/api/admin/users/{user_id}/sessions", response_model=list[AdminSession])
async def user_sessions(
    user_id: UUID, response: Response, actor: User = Depends(require_admin)
) -> list[AdminSession]:
    _no_store(response)
    try:
        detail = await service.get_user(actor, user_id)
    except AdminError as error:
        raise _failure(error) from None
    return detail.sessions


@router.post("/api/admin/sessions/{session_id}/revoke", response_model=AdminSession)
async def revoke_session(
    session_id: UUID, request: Request, response: Response, actor: User = Depends(require_admin)
) -> AdminSession:
    require_not_demo(request)
    _no_store(response)
    try:
        return await service.revoke_session(actor, session_id)
    except AdminError as error:
        raise _failure(error) from None


@router.post("/api/admin/users/{user_id}/sessions/revoke")
async def revoke_user_sessions(
    user_id: UUID, request: Request, response: Response, actor: User = Depends(require_admin)
) -> dict[str, int]:
    require_not_demo(request)
    _no_store(response)
    return {"revoked": await service.revoke_user_sessions(actor, user_id)}


@router.post("/api/admin/invitations", response_model=InvitationResult)
async def create_invitation(
    body: InvitationRequest,
    request: Request,
    response: Response,
    actor: User = Depends(require_admin),
) -> InvitationResult:
    require_not_demo(request)
    _no_store(response)
    email = body.email.strip()
    if not _valid_invitation_email(email):
        raise HTTPException(status_code=422, detail="a valid email address is required")
    result = await service.create_invitation(actor, email=email, role=body.role)
    mailer = getattr(request.app.state, "mailer", None)
    if mailer is not None:
        accept_url = f"{str(request.base_url).rstrip('/')}{result.accept_path}"
        try:
            sent = await mailer(
                to=email,
                subject="Your Hireex invitation",
                body=(
                    "You were invited to Hireex. "
                    f"Accept your invitation here: {accept_url}?token={result.token}\n"
                    "The invitation link is single-use and expires."
                ),
            )
        except MailError:
            # Best-effort: the invitation row is authoritative. The admin
            # already receives the token in this response and can share it
            # by a channel they trust; a flaky relay must not orphan the
            # row. The failure is logged by the transport, never echoed.
            sent = False
        _ = sent
    return result


@router.get("/api/admin/invitations", response_model=list[AdminInvitation])
async def list_invitations(
    response: Response,
    limit: int = Query(default=50, ge=1, le=200),  # noqa: B008
    actor: User = Depends(require_admin),
) -> list[AdminInvitation]:
    _no_store(response)
    return await service.list_invitations(actor, limit=limit)


@router.get("/api/admin/jobs", response_model=JobPage)
async def list_jobs(
    response: Response,
    search: str | None = Query(default=None, max_length=200),  # noqa: B008
    page: int = Query(default=1, ge=1),  # noqa: B008
    page_size: int = Query(default=20, ge=1, le=100),  # noqa: B008
    actor: User = Depends(require_admin),
) -> JobPage:
    _no_store(response)
    return await service.list_jobs(
        actor,
        search=search.strip() if search else None,
        page=page,
        page_size=page_size,
    )


@router.get("/api/admin/discovery/runs", response_model=RunPage)
async def list_discovery_runs(
    response: Response,
    status_filter: str | None = Query(default=None, alias="status", max_length=32),  # noqa: B008
    page: int = Query(default=1, ge=1),  # noqa: B008
    page_size: int = Query(default=20, ge=1, le=100),  # noqa: B008
    actor: User = Depends(require_admin),
) -> RunPage:
    _no_store(response)
    return await service.list_discovery_runs(
        actor, status_filter=status_filter, page=page, page_size=page_size
    )


@router.post("/api/admin/discovery/runs/{run_id}/stop", response_model=AdminRun)
async def stop_discovery_run(
    run_id: UUID,
    body: StopRunRequest,
    request: Request,
    response: Response,
    actor: User = Depends(require_admin),
) -> AdminRun:
    require_not_demo(request)
    _no_store(response)
    try:
        return await service.stop_discovery_run(actor, run_id, reason=body.reason)
    except AdminError as error:
        raise _failure(error) from None


@router.get("/api/admin/audit", response_model=list[AuditEntry])
async def list_audit(
    response: Response,
    target_user_id: UUID | None = Query(default=None, alias="target_user_id"),  # noqa: B008
    limit: int = Query(default=100, ge=1, le=500),  # noqa: B008
    actor: User = Depends(require_admin),
) -> list[AuditEntry]:
    _no_store(response)
    return await service.list_audit(actor, target_user_id=target_user_id, limit=limit)


@router.get("/api/admin/monitoring", response_model=Monitoring)
async def get_monitoring(
    request: Request, response: Response, actor: User = Depends(require_admin)
) -> Monitoring:
    settings: Settings = request.app.state.settings
    _no_store(response)
    return await service.monitoring(actor, redis_configured=bool(settings.redis_url))


__all__ = ["router"]
