"""Session authentication: magic links, invitation acceptance, and logout.

Authenticated deployments are invite-only. A login request is only honored when
the server has an explicit mail transport installed on ``app.state.mailer``; the
handler never pretends a message was sent, never logs a token, and returns the
same generic ``202`` whether or not the address belongs to an active account
(no account enumeration). Invitation acceptance creates the invited account with
the invitation's scoped role and signs it in.

Local single-user mode is an explicit configuration: these routes answer
``409`` there instead of silently falling back to the synthetic owner.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.auth import (
    SESSION_COOKIE,
    auth_mode,
    clear_session_cookies,
    generate_secret,
    hash_secret,
    identity,
    issue_session,
    resolve_presented_session,
    revoke_presented_session,
    set_session_cookies,
    stamp_identity,
)
from app.config import Settings
from app.db import session_scope, set_current_user
from app.demo import is_demo, require_not_demo
from app.services.mail import MailError
from app.tables.identity import User

router = APIRouter()

MAGIC_LINK_TTL = timedelta(minutes=15)
INVITATION_TTL = timedelta(days=7)
_LOOKUP_SETTING = "app.auth_lookup_token"

Role = Literal["owner", "admin", "member"]


class SessionAccount(BaseModel):
    id: UUID
    role: Role
    auth_mode: Literal["local", "authenticated"]
    created_at: datetime

    @classmethod
    def from_user(cls, user: User, mode: Literal["local", "authenticated"]) -> SessionAccount:
        role: Role = "owner" if user.is_owner else ("admin" if user.role == "admin" else "member")
        return cls(id=user.id, role=role, auth_mode=mode, created_at=user.created_at)


class MagicLinkRequest(BaseModel):
    email: str = Field(min_length=3, max_length=320)


class TokenRequest(BaseModel):
    token: str = Field(min_length=8, max_length=256)


def _require_authenticated_mode(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    if settings.local_single_user:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="session authentication is disabled in local single-user mode",
        )
    return settings


def _require_demo_mode(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    if not is_demo(settings):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found")
    return settings


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


def _mailer(request: Request) -> object:
    mailer = getattr(request.app.state, "mailer", None)
    if mailer is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="email delivery is not configured",
        )
    return mailer


async def _set_lookup(session: object, value: str) -> None:
    await session.execute(  # type: ignore[attr-defined]
        text("SELECT set_config(:setting, :value, true)"),
        {"setting": _LOOKUP_SETTING, "value": value},
    )


@router.post("/api/auth/magic-link/request", status_code=202)
async def request_magic_link(
    body: MagicLinkRequest, request: Request, response: Response
) -> dict[str, str]:
    require_not_demo(request)
    _require_authenticated_mode(request)
    _no_store(response)
    mailer = _mailer(request)
    token = generate_secret()
    digest = hash_secret(token)
    expires_at = datetime.now(UTC) + MAGIC_LINK_TTL
    created = False
    async with session_scope() as session:
        await _set_lookup(session, digest)
        await session.execute(
            text("SELECT set_config('app.login_email', :email, true)"),
            {"email": body.email.strip()},
        )
        created_row = (
            await session.execute(
                text(
                    "INSERT INTO user_login_tokens (user_id, token_hash, expires_at) "
                    "SELECT id, :digest, :expires_at FROM users "
                    "WHERE email IS NOT NULL AND lower(email) = lower(:email) "
                    "AND status = 'active' AND deleted_at IS NULL "
                    "RETURNING id"
                ),
                {
                    "digest": digest,
                    "expires_at": expires_at,
                    "email": body.email.strip(),
                },
            )
        ).one_or_none()
        created = created_row is not None
    if created:
        link = f"{str(request.base_url).rstrip('/')}/login/consume?token={token}"
        try:
            result = await mailer(  # type: ignore[operator]
                to=body.email.strip(),
                subject="Your Hireex sign-in link",
                body=f"Open this single-use link to sign in: {link}",
            )
        except MailError:
            # Never leak the relay reply: the link was created but not
            # delivered. The caller retries; the token is single-use once
            # consumed, and the generic 503 does not enumerate accounts.
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="email delivery failed; check HIREEX_SMTP_URL and try again",
            ) from None
        if result is False:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="email delivery failed; check HIREEX_SMTP_URL and try again",
            )
    return {"status": "accepted"}


@router.post("/api/auth/magic-link/consume", response_model=SessionAccount)
async def consume_magic_link(
    body: TokenRequest, request: Request, response: Response
) -> SessionAccount:
    require_not_demo(request)
    _require_authenticated_mode(request)
    _no_store(response)
    digest = hash_secret(body.token)
    moment = datetime.now(UTC)
    async with session_scope() as session:
        await _set_lookup(session, digest)
        row = (
            await session.execute(
                text(
                    "UPDATE user_login_tokens SET consumed_at = :now "
                    "WHERE token_hash = :digest AND consumed_at IS NULL "
                    "AND expires_at > :now RETURNING user_id"
                ),
                {"digest": digest, "now": moment},
            )
        ).one_or_none()
        if row is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="sign-in link is invalid or expired",
            )
        await set_current_user(session, row.user_id)
        user = await session.get(User, row.user_id)
        if user is None or not user.is_active():
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="sign-in link is invalid or expired",
            )
        token, csrf, expires_at = await issue_session(session, user)
    set_session_cookies(response, token, csrf, expires_at)
    return SessionAccount.from_user(user, "authenticated")


@router.post("/api/auth/invitations/accept", response_model=SessionAccount)
async def accept_invitation(
    body: TokenRequest, request: Request, response: Response
) -> SessionAccount:
    require_not_demo(request)
    _require_authenticated_mode(request)
    _no_store(response)
    digest = hash_secret(body.token)
    moment = datetime.now(UTC)
    user: User | None = None
    async with session_scope() as session:
        await _set_lookup(session, digest)
        await session.execute(
            text("SELECT set_config('app.invitation_signup', '1', true)")
        )
        invitation = (
            await session.execute(
                text(
                    "UPDATE invitations SET accepted_at = :now "
                    "WHERE token_hash = :digest AND accepted_at IS NULL "
                    "AND revoked_at IS NULL AND expires_at > :now "
                    "RETURNING email, role"
                ),
                {"digest": digest, "now": moment},
            )
        ).one_or_none()
        if invitation is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="invitation is invalid, expired, or already used",
            )
        try:
            created = (
                await session.execute(
                    text(
                        "INSERT INTO users (email, role) VALUES (:email, :role) "
                        "RETURNING id"
                    ),
                    {"email": invitation.email, "role": invitation.role},
                )
            ).one()
        except IntegrityError:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="an account with this email already exists",
            ) from None
        await session.execute(
            text("UPDATE invitations SET accepted_user_id = :user_id WHERE token_hash = :digest"),
            {"user_id": created.id, "digest": digest},
        )
        await set_current_user(session, created.id)
        user = await session.get(User, created.id)
        if user is None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="invitation could not be accepted",
            )
        token, csrf, expires_at = await issue_session(session, user)
    set_session_cookies(response, token, csrf, expires_at)
    assert user is not None
    return SessionAccount.from_user(user, "authenticated")


@router.get("/api/demo/status")
async def demo_status(request: Request, response: Response) -> dict[str, bool]:
    """Read-only demo availability probe; never creates an account.

    Answers ``{"available": true}`` only when the deployment is in demo
    mode. Every other mode answers the generic 404 (via ``_require_demo_mode``)
    with no demo hint and no PII, so unauthenticated browsers can offer the
    explicit demo entry without learning anything about production.
    """

    _require_demo_mode(request)
    _no_store(response)
    return {"available": True}


@router.post("/api/demo/session", response_model=SessionAccount)
async def create_demo_session(request: Request, response: Response) -> SessionAccount:
    """Create one synthetic, read-only demo session.

    Reuse a live demo cookie without issuing another session. New visitors get
    an explicitly marked, one-hour synthetic identity. A database transaction
    removes expired demo identities and enforces a global active-user cap;
    ordinary accounts are never inferred to be demo accounts from their email.
    """

    _require_demo_mode(request)
    _no_store(response)
    user: User | None = None
    async with session_scope() as session:
        existing = await resolve_presented_session(
            session, request.cookies.get(SESSION_COOKIE, "")
        )
        if existing is not None:
            if existing.user.demo_expires_at is None:
                raise HTTPException(status_code=409, detail="an account is already signed in")
            return SessionAccount.from_user(existing.user, "authenticated")
        await _set_lookup(session, "")
        created = (
            await session.execute(
                text("SELECT public.hireex_create_demo_user()")
            )
        ).scalar_one()
        if created is None:
            raise HTTPException(
                status_code=429,
                detail="demo is busy; please try again later",
                headers={"Retry-After": "60", "Cache-Control": "no-store"},
            )
        await set_current_user(session, created)
        user = await session.get(User, created)
        if user is None or not user.is_active():
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="demo session could not be created",
            )
        token, csrf, expires_at = await issue_session(session, user)
    set_session_cookies(response, token, csrf, expires_at)
    assert user is not None
    return SessionAccount.from_user(user, "authenticated")


@router.post("/api/auth/logout")
async def logout(
    request: Request, response: Response, user: User = Depends(identity)
) -> dict[str, str]:
    _require_authenticated_mode(request)
    server_mode = auth_mode(request.app.state.settings)
    _no_store(response)
    async with session_scope() as session:
        await stamp_identity(session, user)
        await revoke_presented_session(session, request.cookies.get(SESSION_COOKIE))
    clear_session_cookies(response)
    return {"status": "signed_out", "auth_mode": server_mode}


__all__ = ["INVITATION_TTL", "router"]
