"""Role-guarded administrative read models, account lifecycle, and audit.

Every function opens its own transaction, stamps the resolved administrator on
it (both the account id and the ``owner``/``admin`` role), and relies on
row-level security for the data boundary. Nothing here can read a user's
profile, jobs, scores or discovery content: the admin surface exposes accounts,
session metadata, the shared jobs corpus, discovery run state, and an
append-only audit trail.

Account lifecycle rules are enforced by ``hireex_set_user_state`` and
``hireex_purge_user``: an administrator cannot change or purge themselves, the
owner account is out of scope, an account must be soft-deleted before purge, and
deactivation or deletion revokes every live session. Each completed mutation
appends one audit row; there is no update or delete path for audit records.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import func, select, text, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.exc import DBAPIError
from sqlalchemy.sql.elements import ColumnElement

from app.auth import generate_secret, hash_secret, stamp_identity
from app.db import session_scope
from app.tables.discovery import DiscoveryRunRow
from app.tables.identity import AuditEvent, Invitation, User, UserSession
from app.tables.jobs import JobPostingRow
from domain.job_query import listed_conditions

INVITATION_TTL = timedelta(days=7)
OPEN_RUN_STATUSES = ("queued", "active", "paused")


class AdminError(Exception):
    """A refused administrative operation with an HTTP status and message."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


class AdminUser(BaseModel):
    id: UUID
    email: str | None
    role: str
    status: str
    is_owner: bool
    created_at: datetime
    deactivated_at: datetime | None
    deleted_at: datetime | None
    active_sessions: int


class AdminSession(BaseModel):
    id: UUID
    user_id: UUID
    created_at: datetime
    expires_at: datetime
    revoked_at: datetime | None


class AdminUserDetail(AdminUser):
    sessions: list[AdminSession]


class UserPage(BaseModel):
    items: list[AdminUser]
    total: int
    page: int
    page_size: int


class AdminJob(BaseModel):
    id: UUID
    title: str
    company: str
    source: str
    url: str
    collected_at: datetime


class JobPage(BaseModel):
    items: list[AdminJob]
    total: int
    page: int
    page_size: int


class AdminRun(BaseModel):
    id: UUID
    user_id: UUID
    user_email: str | None
    status: str
    stop_actor: str | None
    stop_reason: str | None
    created_at: datetime
    stopped_at: datetime | None


class RunPage(BaseModel):
    items: list[AdminRun]
    total: int
    page: int
    page_size: int


class AdminInvitation(BaseModel):
    id: UUID
    email: str
    role: str
    created_at: datetime
    expires_at: datetime
    accepted_at: datetime | None
    revoked_at: datetime | None


class InvitationResult(BaseModel):
    invitation: AdminInvitation
    token: str
    accept_path: str


class AuditEntry(BaseModel):
    id: int
    actor_user_id: UUID | None
    action: str
    target_user_id: UUID | None
    detail: dict[str, Any]
    created_at: datetime


class Monitoring(BaseModel):
    checked_at: datetime
    database_ok: bool
    users_total: int
    users_active: int
    active_sessions: int
    open_discovery_runs: int
    jobs_total: int
    last_audit_at: datetime | None
    redis: dict[str, Any]


def _page_bounds(page: int, page_size: int) -> tuple[int, int]:
    return max(1, page), min(max(1, page_size), 100)


def _like(term: str) -> str:
    escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _sqlstate(error: DBAPIError) -> str | None:
    original = getattr(error, "orig", error)
    return getattr(original, "sqlstate", None)


def _user_view(user: User, active_sessions: int) -> AdminUser:
    return AdminUser(
        id=user.id,
        email=user.email,
        role=user.effective_role,
        status="deleted" if user.deleted_at is not None else user.status,
        is_owner=user.is_owner,
        created_at=user.created_at,
        deactivated_at=user.deactivated_at,
        deleted_at=user.deleted_at,
        active_sessions=active_sessions,
    )


def _session_view(session: UserSession) -> AdminSession:
    return AdminSession(
        id=session.id,
        user_id=session.user_id,
        created_at=session.created_at,
        expires_at=session.expires_at,
        revoked_at=session.revoked_at,
    )


async def _audit(
    session: Any,
    actor: User,
    action: str,
    *,
    target_user_id: UUID | None = None,
    detail: dict[str, Any] | None = None,
) -> None:
    session.add(
        AuditEvent(
            actor_user_id=actor.id,
            action=action,
            target_user_id=target_user_id,
            detail=detail or {},
        )
    )


async def list_users(
    actor: User,
    *,
    search: str | None = None,
    status_filter: str | None = None,
    page: int = 1,
    page_size: int = 20,
) -> UserPage:
    page, page_size = _page_bounds(page, page_size)
    moment = datetime.now(UTC)
    filters: list[ColumnElement[bool]] = []
    if search:
        filters.append(User.email.ilike(_like(search), escape="\\"))
    if status_filter == "active":
        filters.append(User.status == "active")
        filters.append(User.deleted_at.is_(None))
    elif status_filter == "deactivated":
        filters.append(User.status == "deactivated")
        filters.append(User.deleted_at.is_(None))
    elif status_filter == "deleted":
        filters.append(User.deleted_at.is_not(None))
    async with session_scope(user_id=actor.id) as session:
        await stamp_identity(session, actor)
        total = int(
            await session.scalar(select(func.count()).select_from(User).where(*filters)) or 0
        )
        rows = (
            await session.scalars(
                select(User)
                .where(*filters)
                .order_by(User.created_at, User.id)
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
        ).all()
        counts: dict[UUID, int] = {
            row[0]: int(row[1])
            for row in (
                await session.execute(
                    select(UserSession.user_id, func.count().label("count"))
                    .where(UserSession.revoked_at.is_(None), UserSession.expires_at > moment)
                    .group_by(UserSession.user_id)
                )
            ).all()
        }
    return UserPage(
        items=[_user_view(user, counts.get(user.id, 0)) for user in rows],
        total=total,
        page=page,
        page_size=page_size,
    )


async def get_user(actor: User, user_id: UUID) -> AdminUserDetail:
    moment = datetime.now(UTC)
    async with session_scope(user_id=actor.id) as session:
        await stamp_identity(session, actor)
        user = await session.get(User, user_id)
        if user is None:
            raise AdminError(404, "account not found")
        sessions = (
            await session.scalars(
                select(UserSession)
                .where(UserSession.user_id == user_id)
                .order_by(UserSession.created_at.desc())
            )
        ).all()
    active = sum(1 for item in sessions if item.revoked_at is None and item.expires_at > moment)
    view = _user_view(user, active)
    return AdminUserDetail(
        **view.model_dump(),
        sessions=[_session_view(item) for item in sessions],
    )


async def set_user_state(actor: User, user_id: UUID, state: str) -> AdminUser:
    async with session_scope(user_id=actor.id) as session:
        await stamp_identity(session, actor)
        try:
            result = (
                await session.execute(
                    text(
                        "SELECT public.hireex_set_user_state(:actor, :target, :state)"
                    ),
                    {"actor": actor.id, "target": user_id, "state": state},
                )
            ).scalar_one()
        except DBAPIError as error:
            code = _sqlstate(error)
            if code == "P0002":
                raise AdminError(404, "account not found") from None
            if code == "22023":
                raise AdminError(409, str(getattr(error.orig, "args", ["refused"])[0])) from None
            if code == "42501":
                raise AdminError(403, "account cannot be changed") from None
            raise
        await _audit(
            session,
            actor,
            f"user.{state}",
            target_user_id=user_id,
            detail={"state": state, "result": result},
        )
    return await get_user(actor, user_id)


async def purge_user(actor: User, user_id: UUID) -> dict[str, Any]:
    async with session_scope(user_id=actor.id) as session:
        await stamp_identity(session, actor)
        try:
            result = (
                await session.execute(
                    text("SELECT public.hireex_purge_user(:actor, :target)"),
                    {"actor": actor.id, "target": user_id},
                )
            ).scalar_one()
        except DBAPIError as error:
            code = _sqlstate(error)
            if code == "P0002":
                raise AdminError(404, "account not found") from None
            if code == "22023":
                raise AdminError(409, "account must be deleted before it can be purged") from None
            if code == "42501":
                raise AdminError(403, "account cannot be purged") from None
            raise
        await _audit(
            session,
            actor,
            "user.purged",
            target_user_id=user_id,
            detail={"deleted": result.get("deleted", {})},
        )
    return result if isinstance(result, dict) else {"result": result}


async def revoke_session(actor: User, session_id: UUID) -> AdminSession:
    async with session_scope(user_id=actor.id) as session:
        await stamp_identity(session, actor)
        row = (
            await session.execute(
                update(UserSession)
                .where(UserSession.id == session_id, UserSession.revoked_at.is_(None))
                .values(revoked_at=datetime.now(UTC))
                .returning(UserSession)
            )
        ).scalar_one_or_none()
        if row is None:
            raise AdminError(404, "session not found or already revoked")
        await _audit(
            session,
            actor,
            "session.revoked",
            target_user_id=row.user_id,
            detail={"session_id": str(row.id)},
        )
        await session.flush()
    return _session_view(row)


async def revoke_user_sessions(actor: User, user_id: UUID) -> int:
    async with session_scope(user_id=actor.id) as session:
        await stamp_identity(session, actor)
        result = await session.execute(
            update(UserSession)
            .where(UserSession.user_id == user_id, UserSession.revoked_at.is_(None))
            .values(revoked_at=datetime.now(UTC))
        )
        count = int(cast(CursorResult[Any], result).rowcount or 0)
        await _audit(
            session,
            actor,
            "session.revoked_all",
            target_user_id=user_id,
            detail={"revoked": count},
        )
    return count


async def create_invitation(
    actor: User, *, email: str, role: str, now: datetime | None = None
) -> InvitationResult:
    moment = now or datetime.now(UTC)
    token = generate_secret()
    async with session_scope(user_id=actor.id) as session:
        await stamp_identity(session, actor)
        invitation = Invitation(
            email=email.strip().lower(),
            role=role,
            token_hash=hash_secret(token),
            created_by=actor.id,
            expires_at=moment + INVITATION_TTL,
        )
        session.add(invitation)
        await session.flush()
        view = AdminInvitation(
            id=invitation.id,
            email=invitation.email,
            role=invitation.role,
            created_at=invitation.created_at,
            expires_at=invitation.expires_at,
            accepted_at=None,
            revoked_at=None,
        )
        await _audit(
            session,
            actor,
            "invitation.created",
            detail={"email": invitation.email, "role": role},
        )
    return InvitationResult(
        invitation=view, token=token, accept_path="/api/auth/invitations/accept"
    )


async def list_invitations(actor: User, *, limit: int = 50) -> list[AdminInvitation]:
    async with session_scope(user_id=actor.id) as session:
        await stamp_identity(session, actor)
        rows = (
            await session.scalars(
                select(Invitation).order_by(Invitation.created_at.desc()).limit(min(limit, 200))
            )
        ).all()
    return [
        AdminInvitation(
            id=row.id,
            email=row.email,
            role=row.role,
            created_at=row.created_at,
            expires_at=row.expires_at,
            accepted_at=row.accepted_at,
            revoked_at=row.revoked_at,
        )
        for row in rows
    ]


async def list_jobs(
    actor: User, *, search: str | None = None, page: int = 1, page_size: int = 20
) -> JobPage:
    page, page_size = _page_bounds(page, page_size)
    filters = listed_conditions(JobPostingRow)
    if search:
        pattern = _like(search)
        filters.append(
            (JobPostingRow.title.ilike(pattern, escape="\\"))
            | (JobPostingRow.company.ilike(pattern, escape="\\"))
        )
    async with session_scope(user_id=actor.id) as session:
        await stamp_identity(session, actor)
        total = int(
            await session.scalar(
                select(func.count()).select_from(JobPostingRow).where(*filters)
            )
            or 0
        )
        rows = (
            await session.scalars(
                select(JobPostingRow)
                .where(*filters)
                .order_by(JobPostingRow.collected_at.desc(), JobPostingRow.id)
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
        ).all()
    return JobPage(
        items=[
            AdminJob(
                id=row.id,
                title=row.title,
                company=row.company,
                source=row.source,
                url=row.url,
                collected_at=row.collected_at,
            )
            for row in rows
        ],
        total=total,
        page=page,
        page_size=page_size,
    )


async def list_discovery_runs(
    actor: User, *, status_filter: str | None = None, page: int = 1, page_size: int = 20
) -> RunPage:
    page, page_size = _page_bounds(page, page_size)
    filters = []
    if status_filter:
        filters.append(DiscoveryRunRow.status == status_filter)
    async with session_scope(user_id=actor.id) as session:
        await stamp_identity(session, actor)
        total = int(
            await session.scalar(
                select(func.count()).select_from(DiscoveryRunRow).where(*filters)
            )
            or 0
        )
        rows = (
            await session.execute(
                select(DiscoveryRunRow, User.email)
                .join(User, User.id == DiscoveryRunRow.user_id, isouter=True)
                .where(*filters)
                .order_by(DiscoveryRunRow.created_at.desc(), DiscoveryRunRow.id.desc())
                .offset((page - 1) * page_size)
                .limit(page_size)
            )
        ).all()
    return RunPage(
        items=[
            AdminRun(
                id=run.id,
                user_id=run.user_id,
                user_email=email,
                status=run.status,
                stop_actor=run.stop_actor,
                stop_reason=run.stop_reason,
                created_at=run.created_at,
                stopped_at=run.stopped_at,
            )
            for run, email in rows
        ],
        total=total,
        page=page,
        page_size=page_size,
    )


async def stop_discovery_run(
    actor: User, run_id: UUID, *, reason: str
) -> AdminRun:
    cleaned = reason.strip()
    if not cleaned or len(cleaned) > 500:
        raise AdminError(422, "a stop reason between 1 and 500 characters is required")
    async with session_scope(user_id=actor.id) as session:
        await stamp_identity(session, actor)
        run = (
            await session.execute(
                update(DiscoveryRunRow)
                .where(
                    DiscoveryRunRow.id == run_id,
                    DiscoveryRunRow.status.in_(OPEN_RUN_STATUSES),
                )
                .values(
                    status="stopped_by_user",
                    stop_actor="admin",
                    stop_reason=cleaned,
                    stopped_at=datetime.now(UTC),
                    lease_expires_at=None,
                    updated_at=datetime.now(UTC),
                )
                .returning(DiscoveryRunRow)
            )
        ).scalar_one_or_none()
        if run is None:
            raise AdminError(409, "discovery run is not open")
        user_email = await session.scalar(select(User.email).where(User.id == run.user_id))
        await _audit(
            session,
            actor,
            "discovery.stopped",
            target_user_id=run.user_id,
            detail={"run_id": str(run.id), "reason": cleaned},
        )
        await session.flush()
    return AdminRun(
        id=run.id,
        user_id=run.user_id,
        user_email=user_email,
        status=run.status,
        stop_actor=run.stop_actor,
        stop_reason=run.stop_reason,
        created_at=run.created_at,
        stopped_at=run.stopped_at,
    )


async def list_audit(
    actor: User, *, target_user_id: UUID | None = None, limit: int = 100
) -> list[AuditEntry]:
    filters = [AuditEvent.target_user_id == target_user_id] if target_user_id else []
    async with session_scope(user_id=actor.id) as session:
        await stamp_identity(session, actor)
        rows = (
            await session.scalars(
                select(AuditEvent)
                .where(*filters)
                .order_by(AuditEvent.id.desc())
                .limit(min(max(limit, 1), 500))
            )
        ).all()
    return [
        AuditEntry(
            id=row.id,
            actor_user_id=row.actor_user_id,
            action=row.action,
            target_user_id=row.target_user_id,
            detail=row.detail,
            created_at=row.created_at,
        )
        for row in rows
    ]


async def monitoring(actor: User, *, redis_configured: bool) -> Monitoring:
    moment = datetime.now(UTC)
    async with session_scope(user_id=actor.id) as session:
        await stamp_identity(session, actor)
        await session.execute(text("SELECT 1"))
        users_total = int(await session.scalar(select(func.count()).select_from(User)) or 0)
        users_active = int(
            await session.scalar(
                select(func.count())
                .select_from(User)
                .where(User.status == "active", User.deleted_at.is_(None))
            )
            or 0
        )
        active_sessions = int(
            await session.scalar(
                select(func.count())
                .select_from(UserSession)
                .where(UserSession.revoked_at.is_(None), UserSession.expires_at > moment)
            )
            or 0
        )
        open_runs = int(
            await session.scalar(
                select(func.count())
                .select_from(DiscoveryRunRow)
                .where(DiscoveryRunRow.status.in_(OPEN_RUN_STATUSES))
            )
            or 0
        )
        jobs_total = int(
            await session.scalar(select(func.count()).select_from(JobPostingRow).where(
                *listed_conditions(JobPostingRow)
            )) or 0
        )
        last_audit = await session.scalar(select(func.max(AuditEvent.created_at)))
    return Monitoring(
        checked_at=moment,
        database_ok=True,
        users_total=users_total,
        users_active=users_active,
        active_sessions=active_sessions,
        open_discovery_runs=open_runs,
        jobs_total=jobs_total,
        last_audit_at=last_audit,
        redis={
            "configured": redis_configured,
            "probed": False,
            "note": "Redis is not probed by the admin API; queue health is reported by workers",
        },
    )
