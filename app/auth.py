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

from fastapi import HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.db import set_current_user
from app.tables.identity import User, get_or_create_owner

AuthMode = Literal["local", "authenticated"]


class CredentialVerifier(Protocol):
    """Authenticated-mode extension point owned by the multi-user auth task.

    A verifier either returns the ``User`` proven by the request's credential or
    ``None`` when the credential is missing or invalid. It must not invent an
    identity and must never return the local owner as a fallback.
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

    In local mode this is always the single owner, created on first use. Any
    database failure propagates; it is never converted into an anonymous or
    default identity.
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


def require_admin(user: User) -> User:
    """Return ``user`` when it may administer the installation.

    The local owner is the admin. Accounts without the owner flag are rejected
    with ``403``; richer role vocabulary arrives with the admin work.
    """

    if not user.is_owner:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin access required",
        )
    return user
