"""FastAPI deps for admin-only routes (MT-19, MT-130).

``require_admin`` already exists in :mod:`api.deps.auth`. This module
adds :func:`require_ultra_admin` — a stricter gate used by the mode
toggle and the destructive endpoints (force-delete user,
bulk actions).

MT-130: env is the SOLE authority for ultra-admin promotion. The DB
column ``users.is_ultra_admin`` is a cache that mirrors env on first
login but cannot grant power on its own — a stale row from an offboarded
admin or a Postgres-superuser-bypassed UPDATE no longer qualifies. This
restores the MT-47 invariant ("env is authoritative; row is mirror").
"""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, HTTPException, status

from api.deps.auth import get_current_user, mark_admin_tool
from core.admin import is_ultra_admin_email
from core.config import Settings, get_settings
from core.db.models import User


async def require_ultra_admin(
    user: Annotated[User, Depends(get_current_user)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> User:
    """403 unless the resolved user's email is in the env allowlist.

    Args:
        user: Authenticated user (resolved by ``get_current_user``).
        settings: App settings — provides ``settings.admin.ultra_admins``.

    Returns:
        The same ``User`` row — by-value identity, no mutation.

    Raises:
        HTTPException: 403 when the email is not in
            ``Settings.admin.ultra_admins`` (case-insensitive). The DB
            row flag alone never grants ultra-admin (MT-130).
    """
    # MT-935: when impersonation is active, ``get_current_user`` returns
    # the TARGET user with ``_real_user`` attached as the ultra-admin
    # actor. Pre-fix the gate read ``user.email`` (the target's email)
    # and rejected the operator's "Stop impersonating" click — the only
    # way out of the swap is clearing the cookie by hand in DevTools.
    # ``_real_user`` is set INSIDE :func:`api.deps.auth.get_current_user`
    # from a process-controlled attribute, never user-supplied — gating
    # on its email closes the loop without a new attack surface (the
    # cookie was already validated against the env allowlist on the
    # WRITE side; this is the symmetric READ-side check).
    real_actor = getattr(user, "_real_user", None)
    actor_email = (
        real_actor.email if real_actor is not None else user.email
    )
    if not is_ultra_admin_email(actor_email, settings.admin.ultra_admins):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Ultra-admin only.")
    # Admin tool: model work in this request runs only for the actor's own
    # account, never on another user's key.
    mark_admin_tool(real_actor if real_actor is not None else user)
    return user


__all__ = ["require_ultra_admin"]
