"""MT-24: Row-Level Security session helpers.

Postgres RLS is the SECOND defence layer behind app-side ``WHERE
user_id = …`` filters. Every authenticated request opens an
``AsyncSession``, sets two session vars, and yields. Policies on every
user-scoped table read those session vars via ``current_setting()``
and either gate the row or wave it through:

* ``app.current_user_id``       — the resolved ``users.id`` (UUID).
* ``app.current_user_is_admin`` — ``'true'`` for admins, ``'false'``
  otherwise (default ``'false'`` when unset, see policy template).

The vars use ``set_config(..., false)`` (MT-63): **session-scoped**, so
they survive any COMMIT / ROLLBACK the request body issues. The
previous ``is_local=true`` form was a latent footgun — any stray
``session.commit()`` between :func:`set_session_user` and the route's
first user-scoped read silently blanked the vars and turned every
RLS-gated query into an empty result set with no error log. The
session-scoped form requires :func:`clear_session_user` in the
``get_db`` epilogue so a pooled connection is never handed to the
next checkout with another user's identity still attached.

MT-513 — pgbouncer-leak hardening
---------------------------------
Even with the explicit clear-on-finally, a request that crashes
mid-flight (or a pooled connection that briefly hosts a transaction
boundary the operator did not anticipate) can leave a stale identity
attached. The defence-in-depth here is a SQLAlchemy ``checkin``
listener (:func:`_install_discard_all_on_checkin`) that emits
``DISCARD ALL`` on every connection that ever touched
:func:`set_session_user`. The flag lives on the asyncpg connection's
``info`` dict (``hireex_rls_touched``) so we only pay the round-trip
on connections that genuinely need it. On a 1-replica deploy this is
a no-op cost; when pgbouncer arrives the same flag wires straight
into the ``server_reset_query`` story without code change.

Maintenance jobs and Alembic migrations connect as ``app_admin``
(``BYPASSRLS``); they neither call these helpers nor depend on the
session vars.
"""

from __future__ import annotations

import contextlib
import logging
from typing import TYPE_CHECKING, Any
from uuid import UUID

from sqlalchemy import event, text

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from sqlalchemy.engine import Engine
    from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)


# is_local=false: session-scoped so commits inside the request do NOT
# clear the RLS context. Cleared explicitly via ``clear_session_user``
# at the request epilogue (poolable connection hygiene).
_SET_USER_SQL = text(
    "SELECT set_config('app.current_user_id', :uid, false)",
)
_SET_ADMIN_SQL = text(
    "SELECT set_config('app.current_user_is_admin', :flag, false)",
)
_DISCARD_ALL_SQL = "DISCARD ALL"

# MT-513 — connection-level flag. Set by :func:`set_session_user` on the
# underlying asyncpg connection's ``info`` dict; consumed by the engine
# checkin listener so DISCARD ALL only fires on connections that
# actually carry RLS state.
_RLS_TOUCHED_KEY = "hireex_rls_touched"


def _resolve_dbapi_connection(session: AsyncSession) -> Any:
    """Return the underlying asyncpg DBAPI connection or ``None``.

    The async session wraps a sync session, which wraps a connection
    proxy, which wraps the asyncpg-bound DBAPI conn. Each layer is
    optional in test stubs — we duck-type our way down and return
    ``None`` on the first missing layer so callers can no-op.
    """
    sync_session = getattr(session, "sync_session", None)
    if sync_session is None:
        return None
    # ``sync_session.connection()`` returns the active SA connection;
    # its ``connection`` attribute (DBAPI proxy) carries ``.info``.
    sa_conn_getter = getattr(sync_session, "connection", None)
    sa_conn = None
    if callable(sa_conn_getter):
        try:
            sa_conn = sa_conn_getter()
        except Exception:
            return None
    elif sa_conn_getter is not None:
        sa_conn = sa_conn_getter
    if sa_conn is None:
        return None
    return getattr(sa_conn, "connection", None)


def _mark_connection_rls_touched(session: AsyncSession) -> None:
    """Tag the underlying asyncpg connection with the RLS-touched flag.

    Best-effort: stub sessions used in unit tests rarely expose the
    full SQLAlchemy stack. Failures are silently ignored — the
    explicit :func:`clear_session_user` epilogue is still the primary
    defence; the DISCARD ALL hook is defence-in-depth.
    """
    dbapi_conn = _resolve_dbapi_connection(session)
    if dbapi_conn is None:
        return
    try:
        info = getattr(dbapi_conn, "info", None)
        if info is None:
            return
        info[_RLS_TOUCHED_KEY] = True
    except Exception:
        pass


def _install_discard_all_on_checkin(engine: Engine) -> None:
    """Install a ``DISCARD ALL`` checkin listener on ``engine``.

    MT-513: when a SQLAlchemy connection returns to the pool, fire
    ``DISCARD ALL`` if it ever held an RLS session var. Wipes
    ``app.current_user_id`` / ``app.current_user_is_admin`` along with
    every other session-level state (prepared statements, ``LISTEN``/
    ``NOTIFY`` channels, advisory locks held on the connection, etc.)
    so the next checkout always starts clean.

    On a 1-replica deploy this is cheap (one round-trip per checkin
    that touched RLS — typically every authenticated request). When
    pgbouncer joins, the same listener doubles as defence-in-depth
    against the pooler routing the next statement to a different
    physical backend before the explicit clear lands.

    Args:
        engine: The sync :class:`Engine` (asyncpg engines expose
            ``.sync_engine`` for event registration).
    """

    @event.listens_for(engine, "checkin")
    def _discard_all_if_touched(
        dbapi_conn: Any,
        conn_record: Any,
    ) -> None:
        """Fire ``DISCARD ALL`` on the bare DBAPI conn at checkin."""
        try:
            info = getattr(dbapi_conn, "info", None)
            touched = bool(info.get(_RLS_TOUCHED_KEY, False)) if info else False
        except Exception:
            return
        if not touched:
            return
        try:
            cur = dbapi_conn.cursor()
            try:
                cur.execute(_DISCARD_ALL_SQL)
            finally:
                with contextlib.suppress(Exception):
                    cur.close()
        except Exception as exc:
            logger.debug(
                "rls.discard_all_failed err=%s — pool will reap on TTL",
                exc,
            )
            return
        with contextlib.suppress(Exception):
            info[_RLS_TOUCHED_KEY] = False


async def set_session_user(
    session: AsyncSession,
    user_id: UUID | str | None,
    *,
    is_admin: bool = False,
) -> None:
    """Stamp the per-request RLS context onto ``session``.

    Args:
        session: Live :class:`AsyncSession`.
        user_id: The authenticated user's UUID. ``None`` is allowed and
            stamps an empty string — RLS policies treat that as
            "no current user" and reject every row unless
            ``current_user_is_admin = 'true'``.
        is_admin: When ``True``, sets the admin bypass flag. The runtime
            check still requires the request to satisfy the
            ``require_admin`` dep before reaching here.

    Notes:
        Both ``set_config`` calls use ``is_local = false`` (MT-63):
        the value is **session-scoped**, so any commit inside the
        request body cannot accidentally clear the RLS context.
        :func:`clear_session_user` MUST be called from the request
        epilogue (``get_db`` finally-block) so the next checkout from
        the connection pool starts with a clean slate.

        MT-513: the underlying asyncpg connection is also tagged with
        ``hireex_rls_touched=True`` so the engine's checkin listener
        can fire ``DISCARD ALL`` on pool return as defence-in-depth
        against missed-clear paths (uncaught exceptions, mid-request
        connection swap under pgbouncer transaction-pool mode).
    """
    uid_param = "" if user_id is None else str(user_id)
    await session.execute(_SET_USER_SQL, {"uid": uid_param})
    await session.execute(
        _SET_ADMIN_SQL,
        {"flag": "true" if is_admin else "false"},
    )
    # MT-513: tag the connection so the checkin listener fires
    # ``DISCARD ALL`` on pool return.
    _mark_connection_rls_touched(session)


async def clear_session_user(session: AsyncSession) -> None:
    """Wipe the RLS session vars before returning a connection to the pool.

    With session-scoped vars (MT-63) the next checkout would otherwise
    inherit the previous request's identity. Stamps both vars with empty
    / 'false' inside their own transaction so a pooled connection is
    safely re-usable. Any swallowed error is logged at debug — the
    caller MUST already be tearing down the request, and a partially-
    cleared context still fails closed (empty result sets) rather than
    leaking another user's rows.

    MT-513: ``DISCARD ALL`` on the engine checkin listener is the
    second line of defence — even when this explicit clear cannot run
    (connection in error state, request crashed before the finally),
    the pool-return hook wipes the session-var state on the way back.
    """
    try:
        await session.execute(_SET_USER_SQL, {"uid": ""})
        await session.execute(_SET_ADMIN_SQL, {"flag": "false"})
    except Exception:
        # Connection may already be closed/aborted; the engine's
        # ``DISCARD ALL`` checkin listener (MT-513) is the safety net.
        # Best-effort here, never raise from the epilogue.
        pass


@contextlib.asynccontextmanager
async def pg_admin_rls_scope(session: AsyncSession) -> AsyncIterator[None]:
    """Temporarily stamp ``app.current_user_is_admin = 'true'`` for one check.

    Allows authentication and unauthenticated invite-redemption paths to read
    admin-only RLS tables (``user_admin_states``, ``operator_invites``,
    ``approved_invitations``) under a ``NOBYPASSRLS`` runtime role without
    depending on ``BYPASSRLS`` or leaking elevated privileges onto the rest of
    the request.

    Uses ``set_config(..., true)`` inside a savepoint so an error automatically
    reverts the flag on rollback, and explicitly restores the previous setting
    on normal exit. No-op on non-PostgreSQL backends and lightweight test
    doubles without ``get_bind`` / ``begin_nested``.
    """
    get_bind = getattr(session, "get_bind", None)
    if not callable(get_bind) or not callable(getattr(session, "begin_nested", None)):
        yield
        return
    try:
        bind = get_bind()
    except Exception:
        yield
        return
    if getattr(getattr(bind, "dialect", None), "name", "") != "postgresql":
        yield
        return

    async with session.begin_nested():
        prev_admin = (
            await session.execute(
                text("SELECT current_setting('app.current_user_is_admin', true)"),
            )
        ).scalar_one_or_none()
        await session.execute(
            text("SELECT set_config('app.current_user_is_admin', 'true', true)"),
        )
        _mark_connection_rls_touched(session)
        yield
        await session.execute(
            text("SELECT set_config('app.current_user_is_admin', :prev, true)"),
            {"prev": prev_admin if prev_admin is not None else ""},
        )


__all__ = (
    "_RLS_TOUCHED_KEY",
    "_install_discard_all_on_checkin",
    "clear_session_user",
    "pg_admin_rls_scope",
    "set_session_user",
)
