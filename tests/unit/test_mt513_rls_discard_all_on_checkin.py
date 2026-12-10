"""MT-513 — DISCARD ALL on connection checkin wipes RLS session vars.

The pgbouncer-leak ticket cannot be tested end-to-end without a real
pgbouncer in the loop, but the two contracts that drive defence-in-
depth ARE testable in isolation:

1. :func:`set_session_user` flips a ``hireex_rls_touched`` flag on
   the underlying DBAPI connection's ``info`` dict so the engine's
   checkin listener can decide whether ``DISCARD ALL`` is needed.
2. The listener installed by :func:`_install_discard_all_on_checkin`
   fires ``DISCARD ALL`` exactly when the flag is set, and clears
   the flag after a successful execute so the next checkout starts
   clean. Connections that never carried RLS state pay zero cost.

Together these guarantee that even if the explicit
:func:`clear_session_user` call in the request epilogue is skipped
(crash, unhandled exception, transaction-pool mid-request swap), the
pool return path wipes the session-var leak before the connection is
handed to another request — matching the MT-513 acceptance for the
session-leak symptom.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from core.db.rls import (
    _RLS_TOUCHED_KEY,
    _install_discard_all_on_checkin,
    clear_session_user,
    set_session_user,
)


class _DBAPIConn:
    """Minimal DBAPI conn stand-in carrying ``info`` + ``cursor()``."""

    def __init__(self) -> None:
        self.info: dict[str, Any] = {}
        self.cursor_calls: list[str] = []

    def cursor(self) -> _Cursor:
        return _Cursor(self)


class _Cursor:
    """Tracks ``execute(...)`` calls so the test can assert
    ``DISCARD ALL`` fired."""

    def __init__(self, parent: _DBAPIConn) -> None:
        self.parent = parent

    def execute(self, sql: str) -> None:
        self.parent.cursor_calls.append(sql)

    def close(self) -> None:
        return None


class _SyncSession:
    """Minimal stand-in for ``async_session.sync_session``."""

    def __init__(self, dbapi_conn: _DBAPIConn) -> None:
        self._sa_conn = MagicMock()
        self._sa_conn.connection = dbapi_conn

    def connection(self) -> Any:
        return self._sa_conn


class _AsyncSession:
    """Captures the SQL emitted by ``set_session_user`` AND wraps a
    sync session graph deep enough that
    :func:`_resolve_dbapi_connection` finds the DBAPI conn.
    """

    def __init__(self, dbapi_conn: _DBAPIConn) -> None:
        self.sync_session = _SyncSession(dbapi_conn)
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def execute(self, stmt: Any, params: dict[str, Any]) -> Any:
        self.calls.append((str(stmt), dict(params)))
        return None


@pytest.mark.asyncio
async def test_set_session_user_marks_connection_touched() -> None:
    """``set_session_user`` MUST tag the DBAPI conn so checkin acts."""
    dbapi = _DBAPIConn()
    session = _AsyncSession(dbapi)
    await set_session_user(session, uuid4(), is_admin=False)
    assert dbapi.info.get(_RLS_TOUCHED_KEY) is True


@pytest.mark.asyncio
async def test_clear_session_user_does_not_unset_touched() -> None:
    """The flag survives ``clear_session_user`` — we still need DISCARD
    ALL on pool return because the explicit clear may have failed
    silently (connection in error state). The listener resets the
    flag after the actual ``DISCARD ALL`` round-trip."""
    dbapi = _DBAPIConn()
    session = _AsyncSession(dbapi)
    await set_session_user(session, uuid4(), is_admin=False)
    await clear_session_user(session)
    # The explicit clear stamps blanks but does not reset the flag —
    # only the listener (post-DISCARD ALL) does that.
    assert dbapi.info.get(_RLS_TOUCHED_KEY) is True


def test_checkin_listener_fires_discard_all_when_touched() -> None:
    """The installed listener fires ``DISCARD ALL`` and clears the flag.

    We run the listener directly (no real engine) by attaching it
    to a dummy SA-event source — sqlalchemy's event system tolerates
    arbitrary targets via ``event.listens_for`` if we also dispatch
    manually. Simpler path: extract the inner closure by wrapping a
    minimal engine stub.
    """
    # Minimal engine stub that supports SA's event registration.
    # We mock the dispatch to capture the registered callback.
    from sqlalchemy.engine import Engine

    eng = MagicMock(spec=Engine)
    captured: dict[str, Any] = {}

    def _capture_listens(target: Any, name: str, **kw: Any) -> Any:
        def _decorator(fn: Any) -> Any:
            captured["fn"] = fn
            captured["event"] = name
            return fn

        return _decorator

    # Patch ``sqlalchemy.event.listens_for`` for the duration of the
    # install call. We skip the real event-registration round-trip —
    # we only need to capture the closure body to exercise it.
    import core.db.rls as rls_mod

    original = rls_mod.event.listens_for
    rls_mod.event.listens_for = _capture_listens  # type: ignore[assignment]
    try:
        _install_discard_all_on_checkin(eng)
    finally:
        rls_mod.event.listens_for = original  # type: ignore[assignment]

    assert captured.get("event") == "checkin"
    listener = captured["fn"]

    # Touched connection — listener must fire DISCARD ALL.
    touched = _DBAPIConn()
    touched.info[_RLS_TOUCHED_KEY] = True
    listener(touched, MagicMock())
    assert touched.cursor_calls == ["DISCARD ALL"]
    # Flag reset after listener ran so next checkout is clean.
    assert touched.info[_RLS_TOUCHED_KEY] is False

    # Untouched connection — listener no-ops (zero cost path).
    untouched = _DBAPIConn()
    listener(untouched, MagicMock())
    assert untouched.cursor_calls == []


@pytest.mark.asyncio
async def test_two_requests_do_not_leak_user_id_via_pool_checkin() -> None:
    """Session-leak regression: two simulated requests with their own
    DBAPI conns, where conn A is checked in after request 1, then
    re-used for request 2. After the listener fires DISCARD ALL on
    checkin, request 2 must NOT see request 1's identity attached.
    """
    # Capture the listener.
    from sqlalchemy.engine import Engine

    eng = MagicMock(spec=Engine)
    captured: dict[str, Any] = {}

    def _capture_listens(target: Any, name: str, **kw: Any) -> Any:
        def _decorator(fn: Any) -> Any:
            captured["fn"] = fn
            return fn

        return _decorator

    import core.db.rls as rls_mod

    original = rls_mod.event.listens_for
    rls_mod.event.listens_for = _capture_listens  # type: ignore[assignment]
    try:
        _install_discard_all_on_checkin(eng)
    finally:
        rls_mod.event.listens_for = original  # type: ignore[assignment]

    listener = captured["fn"]

    # Request 1 — user A logs in, conn gets tagged.
    user_a = uuid4()
    dbapi = _DBAPIConn()
    sess_a = _AsyncSession(dbapi)
    await set_session_user(sess_a, user_a, is_admin=False)
    assert dbapi.info[_RLS_TOUCHED_KEY] is True
    # The request hands the connection back to the pool — listener fires.
    listener(dbapi, MagicMock())
    # Listener wiped the flag and issued DISCARD ALL.
    assert dbapi.info[_RLS_TOUCHED_KEY] is False
    assert dbapi.cursor_calls == ["DISCARD ALL"]

    # Request 2 — same physical conn, brand-new request that has not
    # yet stamped a user. The flag MUST be clean so the next checkin
    # only fires DISCARD ALL if THIS request stamped a var.
    listener(dbapi, MagicMock())
    # No new DISCARD ALL — only the prior one.
    assert dbapi.cursor_calls == ["DISCARD ALL"]
