"""Request identity resolution and role enforcement.

Local Lite mode has exactly one synthetic identity: the owner row created
transaction-safely by :func:`app.tables.identity.get_or_create_owner`. No cookie
or header is consulted, every request resolves to that same row, and
:func:`current_user` stamps its id so subsequent statements in the same
transaction are subject to that row's row-level security context.

Authenticated mode deliberately has no anonymous fallback. Real credential
verification arrives with the magic-link/session work; until a verifier is
installed, every request is unauthenticated and receives ``401``. A bearer token
string is never accepted on its own.
"""

from __future__ import annotations

from typing import Literal, Protocol

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.db import session_scope, set_current_user
from app.tables.identity import User, get_or_create_owner

AuthMode = Literal["local", "authenticated"]


class CredentialVerifier(Protocol):
    """Authenticated-mode extension point owned by the Task 42 auth work.

    A verifier either returns the ``User`` proven by the request's credential or
    ``None`` when the credential is missing or invalid. It must not invent an
    identity and must never return the local owner as a fallback.

    Pre-authentication token lookup cannot simply query ``user_sessions`` under
    the current row-level-security policy: session rows are visible only after an
    identity is stamped on the transaction, and no verifier can stamp one before
    any identity is stamped. Task 42 therefore owns the migration and the narrow
    pre-auth resolver required to make that lookup possible; this interface does
    not fake it and no existing table is queried before verification.
    """

    async def __call__(self, request: Request, session: AsyncSession) -> User | None: ...


def auth_mode(settings: Settings) -> AuthMode:
    return "local" if settings.local_single_user else "authenticated"


def _unauthenticated() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Authentication required",
        headers={"WWW-Authenticate": "Bearer"},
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
        await set_current_user(session, owner.id)
        return owner

    user = await _resolve_authenticated_user(request, session)
    if user is None:
        raise _unauthenticated()
    await set_current_user(session, user.id)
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
    if not settings.local_single_user and (
        getattr(request.app.state, "credential_verifier", None) is None
    ):
        raise _unauthenticated()
    async with session_scope() as session:
        return await current_user(request, session)


def require_admin(user: User = Depends(identity)) -> User:
    """Return ``user`` when it may administer the installation.

    The local owner is the admin. Accounts without the owner flag are rejected
    with ``403``; richer role vocabulary arrives with the admin work. The default
    makes ``Depends(require_admin)`` usable directly, while an explicit
    ``user`` argument keeps direct calls working.
    """

    if not user.is_owner:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin access required",
        )
    return user
