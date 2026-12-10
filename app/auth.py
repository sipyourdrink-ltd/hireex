"""Request identity resolution, session authentication, and role enforcement.

Local Lite mode has exactly one synthetic identity: the owner row created
transaction-safely by :func:`app.tables.identity.get_or_create_owner`. No cookie
or header is consulted, every request resolves to that same row, and
:func:`current_user` stamps its id so subsequent statements in the same
transaction are subject to that row's row-level security context.

Authenticated mode deliberately has no anonymous fallback. The verifier below
resolves the ``__Host-hireex_session`` cookie to a live ``user_sessions`` row,
proves the account is active, and binds every unsafe request to the session's
CSRF token. A bearer string, header or query parameter is never accepted on its
own. Pre-authentication token lookup cannot query ``user_sessions`` under the
self-only row-level-security policy, so it uses the narrow
``app.auth_lookup_token`` setting that matches exactly one presented hash; see
migration ``0013_auth``.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal, Protocol

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import Response

from app.config import Settings
from app.db import session_scope, set_current_user
from app.tables.identity import User, UserSession, get_or_create_owner

AuthMode = Literal["local", "authenticated"]

SESSION_COOKIE = "__Host-hireex_session"
CSRF_COOKIE = "__Host-hireex_csrf"
CSRF_HEADER = "x-csrf-token"
SESSION_TTL = timedelta(days=7)
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "TRACE"})

_LOOKUP_SETTING = "app.auth_lookup_token"
_ROLE_SETTING = "app.current_user_role"


class CredentialVerifier(Protocol):
    """Authenticated-mode verifier owned by the Task 42 auth work.

    A verifier either returns the ``User`` proven by the request's credential or
    ``None`` when the credential is missing or invalid. It must not invent an
    identity and must never return the local owner as a fallback.

    Pre-authentication token lookup cannot simply query ``user_sessions`` under
    the current row-level-security policy: session rows are visible only after an
    identity is stamped on the transaction, and no verifier can stamp one before
    any identity is stamped. Task 42 owns the narrow pre-auth resolver below,
    keyed on a transaction setting matching one token hash; this interface does
    not fake it and no existing table is queried before verification.
    """

    async def __call__(self, request: Request, session: AsyncSession) -> User | None: ...


def auth_mode(settings: Settings) -> AuthMode:
    return "local" if settings.local_single_user else "authenticated"


def hash_secret(value: str) -> str:
    """Return the stored SHA-256 digest for a bearer secret or CSRF token."""

    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def generate_secret() -> str:
    return secrets.token_urlsafe(32)


def _unauthenticated() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Authentication required",
        headers={"WWW-Authenticate": "Bearer"},
    )


def _csrf_rejected() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="CSRF token missing or invalid",
        headers={"Cache-Control": "no-store"},
    )


async def _set_setting(session: AsyncSession, setting: str, value: str) -> None:
    await session.execute(
        text("SELECT set_config(:setting, :value, true)"),
        {"setting": setting, "value": value},
    )


async def set_current_role(session: AsyncSession, role: str) -> None:
    """Stamp the administrative role read by row-level-security policies."""

    await _set_setting(session, _ROLE_SETTING, role)


async def stamp_identity(session: AsyncSession, user: User) -> None:
    """Stamp both the user id and its role on the current transaction."""

    await set_current_user(session, user.id)
    await set_current_role(session, user.effective_role)


@dataclass(frozen=True)
class ResolvedSession:
    user: User
    csrf_hash: str | None


async def resolve_presented_session(
    session: AsyncSession, token: str
) -> ResolvedSession | None:
    """Resolve a raw session token without trusting any other request field.

    The lookup is scoped by the narrow pre-auth policy; the identity is never
    taken from the token itself. A revoked, expired, deactivated or deleted
    account yields ``None``.
    """

    if not token or len(token) > 256:
        return None
    digest = hash_secret(token)
    await _set_setting(session, _LOOKUP_SETTING, digest)
    try:
        row = (
            await session.execute(
                text(
                    "SELECT user_id, csrf_hash FROM user_sessions "
                    "WHERE token_hash = :digest AND revoked_at IS NULL "
                    "AND expires_at > :now"
                ),
                {"digest": digest, "now": datetime.now(UTC)},
            )
        ).one_or_none()
    finally:
        await _set_setting(session, _LOOKUP_SETTING, "")
    if row is None:
        return None
    # The account row itself is self-readable only after the transaction carries
    # its id, so stamp the resolved id before reading it.
    await set_current_user(session, row.user_id)
    user = await session.get(User, row.user_id)
    if user is None or not user.is_active():
        return None
    await set_current_role(session, user.effective_role)
    return ResolvedSession(user=user, csrf_hash=row.csrf_hash)


async def session_verifier(request: Request, session: AsyncSession) -> User | None:
    """Verify the session cookie and bind unsafe requests to their CSRF token.

    A safe request only needs a live session. An unsafe request must present
    ``X-CSRF-Token`` equal to the ``__Host-hireex_csrf`` cookie *and* the digest
    recorded on the server-side session row; otherwise it is rejected with
    ``403`` before any handler code runs. Either cookie alone is insufficient.
    """

    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        return None
    resolved = await resolve_presented_session(session, token)
    if resolved is None:
        return None
    if request.method not in SAFE_METHODS:
        provided = request.headers.get(CSRF_HEADER)
        cookie = request.cookies.get(CSRF_COOKIE)
        stored = resolved.csrf_hash
        if (
            not provided
            or not cookie
            or stored is None
            or not hmac.compare_digest(provided, cookie)
            or not hmac.compare_digest(hash_secret(provided), stored)
        ):
            raise _csrf_rejected()
    return resolved.user


async def issue_session(
    session: AsyncSession,
    user: User,
    *,
    now: datetime | None = None,
) -> tuple[str, str, datetime]:
    """Create a revocable session; return ``(token, csrf_token, expires_at)``.

    The caller must persist the cookies on the response. The raw tokens are
    returned exactly once and only their digests are stored.
    """

    moment = now or datetime.now(UTC)
    token = generate_secret()
    csrf = generate_secret()
    expires_at = moment + SESSION_TTL
    if user.demo_expires_at is not None:
        expires_at = min(expires_at, user.demo_expires_at)
    await stamp_identity(session, user)
    session.add(
        UserSession(
            user_id=user.id,
            token_hash=hash_secret(token),
            csrf_hash=hash_secret(csrf),
            expires_at=expires_at,
        )
    )
    return token, csrf, expires_at


def set_session_cookies(response: Response, token: str, csrf: str, expires_at: datetime) -> None:
    """Attach the hardened session and CSRF cookies to a response."""

    max_age = max(0, int((expires_at - datetime.now(UTC)).total_seconds()))
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=max_age,
        path="/",
        secure=True,
        httponly=True,
        samesite="lax",
    )
    response.set_cookie(
        CSRF_COOKIE,
        csrf,
        max_age=max_age,
        path="/",
        secure=True,
        httponly=False,
        samesite="lax",
    )


def clear_session_cookies(response: Response) -> None:
    for name in (SESSION_COOKIE, CSRF_COOKIE):
        response.delete_cookie(
            name, path="/", secure=True, httponly=name == SESSION_COOKIE, samesite="lax"
        )


async def revoke_presented_session(session: AsyncSession, token: str | None) -> None:
    """Revoke the presented session row for the already-stamped caller."""

    if not token:
        return
    await session.execute(
        text(
            "UPDATE user_sessions SET revoked_at = :now "
            "WHERE token_hash = :digest AND revoked_at IS NULL"
        ),
        {"now": datetime.now(UTC), "digest": hash_secret(token)},
    )


async def _resolve_authenticated_user(request: Request, session: AsyncSession) -> User | None:
    verifier: CredentialVerifier | None = getattr(request.app.state, "credential_verifier", None)
    if verifier is None:
        return None
    return await verifier(request, session)


async def current_user(request: Request, session: AsyncSession) -> User:
    """Return the request's identity or raise ``401``.

    In local mode this is always the single owner. The owner row is deliberately
    upserted on every local request: ``INSERT ... ON CONFLICT DO NOTHING`` makes
    concurrent first requests converge on one row and costs one no-op statement
    afterwards, without introducing a process-local cache that a second worker
    could diverge from. Any database failure propagates; it is never converted
    into an anonymous or default identity.

    The returned ORM object is fully loaded and remains safe to read after this
    session closes because sessions are created with ``expire_on_commit=False``.
    It must not be refreshed or lazily loaded outside a session; read what is
    needed while the session from :func:`identity` is still open.
    """

    settings: Settings = request.app.state.settings
    if settings.local_single_user:
        owner = await get_or_create_owner(session)
        # Local mode stamps only the account id: the synthetic owner is not a
        # blanket row-level-security administrator, so per-user rows stay
        # scoped to that account unless an admin service explicitly asks.
        await set_current_user(session, owner.id)
        return owner

    user = await _resolve_authenticated_user(request, session)
    if user is None:
        raise _unauthenticated()
    await stamp_identity(session, user)
    return user


async def identity(request: Request) -> User:
    """FastAPI dependency that owns the session used to resolve the caller.

    ``session_scope`` is entered here, not in each route, so a route can depend on
    :func:`identity` (or on :func:`require_admin`, whose default uses it) instead
    of opening its own session. The resolved :class:`User` is detached but fully
    loaded on return; see :func:`current_user` for that lifetime contract.

    Authenticated mode without an installed verifier is rejected before any
    session is opened: no credential could be checked, so answering ``401`` must
    not depend on a configured or migrated database. Local mode still opens the
    session because its owner row is the identity.
    """

    settings: Settings = request.app.state.settings
    credential_verifier = getattr(request.app.state, "credential_verifier", None)
    if not settings.local_single_user and credential_verifier is None:
        raise _unauthenticated()
    if (
        not settings.local_single_user
        and credential_verifier is session_verifier
        and SESSION_COOKIE not in request.cookies
    ):
        # No credential was presented: the answer must not depend on a
        # configured or migrated database.
        raise _unauthenticated()
    async with session_scope() as session:
        return await current_user(request, session)


def require_admin(user: User = Depends(identity)) -> User:
    """Return ``user`` when it may administer the installation.

    The local owner is the admin; authenticated accounts need the ``admin``
    role. Every other account receives ``403``. The default makes
    ``Depends(require_admin)`` usable directly, while an explicit ``user``
    argument keeps direct calls working.
    """

    if not user.is_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin access required",
        )
    return user
