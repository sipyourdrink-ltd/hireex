"""Shared FastAPI dependencies.

``get_db`` yields an ``AsyncSession`` from the per-event-loop engine cache
in ``core.db.engine``. The settings deps split per MT-03:

* ``get_admin_settings`` keeps the legacy process-global behaviour for
  unauthenticated endpoints (health, /metrics, etc.).
* ``get_user_settings`` is the user-scoped variant — once MT-02 lands the
  ``get_current_user`` dep, every authenticated route consumes
  ``Settings`` via this one. Until then it falls back to the admin user
  so the route layer keeps booting.

MT-24: the per-request RLS context (``app.current_user_id`` /
``app.current_user_is_admin``) is stamped by
:func:`api.deps.auth.get_current_user` AFTER it resolves the row,
because that is the only dep that has both the session and the user
identity. ``get_db`` itself stays user-agnostic — wiring it as
``Depends(get_current_user)`` would create a cycle (auth → db → auth).
The Postgres policies treat an unstamped session as "no user" → empty
result sets, which is the correct fail-closed default for any code
path that forgot to depend on the auth gate.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from core.config import (
    Settings,
    _default_user_id,
    get_settings_for_user,
)
from core.db.engine import get_session
from core.db.rls import clear_session_user


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    """Yield an ``AsyncSession`` scoped to a single request.

    The session opens on the runtime ``app_user`` role (RLS applies).
    The MT-24 RLS context is stamped by :func:`get_current_user` once
    auth resolves; until that fires, every user-scoped table is empty
    from this session's point of view, which is the correct
    fail-closed default.

    MT-63: the RLS context is now ``is_local=false`` (session-scoped) so
    a stray ``session.commit()`` inside the route body cannot blank it.
    The epilogue here clears both vars before the connection returns to
    the pool so the next checkout never inherits another user's
    identity.
    """
    async with get_session() as session:
        try:
            yield session
        finally:
            await clear_session_user(session)


def get_admin_settings() -> Settings:
    """Return the admin user's :class:`Settings`.

    Used by routes that genuinely have no user context (boot probes,
    health, /metrics) and by callers MT-04 will rewire to the per-user
    dep below.
    """
    return get_settings_for_user(_default_user_id())


def get_user_settings() -> Settings:
    """Return the current user's :class:`Settings`.

    MT-03 stops short of consuming ``current_user`` because MT-02 owns
    the auth dep. For the transition window the body of this function
    simply returns the admin user's settings; MT-04 swaps in
    ``current_user.email`` once :func:`get_current_user` is wired up.
    """
    # TODO(MT-04): inject ``current_user: User = Depends(get_current_user)``
    # and call ``get_settings_for_user(current_user.email)`` here.
    return get_settings_for_user(_default_user_id())


# Legacy alias retained so existing imports keep compiling. New routes
# should depend on :func:`get_admin_settings` or :func:`get_user_settings`
# explicitly. This alias is removed in MT-04 alongside the deprecated
# ``core.config.get_settings`` shim.
get_settings = get_admin_settings


DBDep = Depends(get_db)
SettingsDep = Depends(get_admin_settings)
UserSettingsDep = Depends(get_user_settings)
