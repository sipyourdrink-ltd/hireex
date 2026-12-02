"""MT-63 regression — RLS context survives a commit inside the request.

The previous ``is_local=true`` shape made the vars transaction-local;
any ``session.commit()`` between :func:`set_session_user` and the
route's first user-scoped read silently blanked them and turned every
RLS-gated query into an empty result set.

We exercise two contracts here without a live Postgres:

1. The SQL emitted by :func:`set_session_user` requests
   ``set_config(..., false)`` (session-scoped) — not ``true``.
2. :func:`clear_session_user` issues both blanking statements so a
   pooled connection cannot leak the previous request's identity.

The behavioural integration with real RLS policies is covered by
``tests/integration/test_rls_policies.py``.
"""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest

from core.db.rls import clear_session_user, set_session_user


class _CapturingSession:
    """Records every ``execute`` call's compiled SQL + bind params."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def execute(self, stmt: Any, params: dict[str, Any]) -> Any:
        # ``stmt`` is a ``TextClause`` — render its source so the test
        # can grep for the is_local flag without compiling against a
        # real dialect.
        sql = str(stmt)
        self.calls.append((sql, dict(params)))
        return None


@pytest.mark.asyncio
async def test_set_session_user_uses_session_scope_not_transaction() -> None:
    """``set_config(..., false)`` so a commit inside the request keeps the vars.

    The third arg to ``set_config`` is ``is_local``; ``false`` =
    session-scoped, ``true`` = transaction-scoped. The MT-63 fix flipped
    every helper to the session-scoped form and added explicit clearing
    in the request epilogue.
    """
    session = _CapturingSession()
    uid = uuid4()
    await set_session_user(session, uid, is_admin=True)

    assert len(session.calls) == 2, session.calls
    user_sql, user_params = session.calls[0]
    admin_sql, admin_params = session.calls[1]

    # Session-scoped, not transaction-scoped.
    assert "set_config('app.current_user_id'" in user_sql
    assert ", false)" in user_sql, user_sql
    assert ", true)" not in user_sql, (
        "MT-63 regression: vars must survive a commit inside the request"
    )
    assert user_params == {"uid": str(uid)}

    assert "set_config('app.current_user_is_admin'" in admin_sql
    assert ", false)" in admin_sql, admin_sql
    assert admin_params == {"flag": "true"}


@pytest.mark.asyncio
async def test_set_session_user_admin_false_renders_string_false() -> None:
    """The admin flag must serialise as the SQL-readable ``'false'`` literal."""
    session = _CapturingSession()
    await set_session_user(session, uuid4(), is_admin=False)
    assert session.calls[1][1] == {"flag": "false"}


@pytest.mark.asyncio
async def test_set_session_user_none_uid_blanks_explicitly() -> None:
    """``user_id=None`` stamps an empty string — never a Python ``"None"``."""
    session = _CapturingSession()
    await set_session_user(session, None, is_admin=False)
    assert session.calls[0][1] == {"uid": ""}


@pytest.mark.asyncio
async def test_clear_session_user_wipes_both_vars() -> None:
    """Pooled connection hygiene: epilogue must blank both vars.

    With session-scoped vars, skipping the clear would leak the
    previous request's identity to whatever route grabs the connection
    next — exactly the failure mode the MT-63 ticket guards against.
    """
    session = _CapturingSession()
    await clear_session_user(session)
    assert len(session.calls) == 2, session.calls
    assert session.calls[0][1] == {"uid": ""}
    assert session.calls[1][1] == {"flag": "false"}


@pytest.mark.asyncio
async def test_clear_session_user_swallows_errors() -> None:
    """A teardown helper must never raise — caller is already exiting.

    A failure to wipe the vars is logged-and-ignored; the next checkout
    still fails closed because RLS treats a missing var as "no user".
    """

    class _RaisingSession:
        async def execute(self, *_a: Any, **_kw: Any) -> Any:
            raise RuntimeError("connection already closed")

    # Must not propagate — the request is already returning.
    await clear_session_user(_RaisingSession())
