"""Session rollback guard: ``get_session`` survives a poisoned-transaction teardown.

Regression for the prod failure where the supervisor's ``_leader_lock``
held an advisory-lock session for the full ingest cycle (~30 minutes),
Postgres' ``idle_in_transaction_session_timeout`` killed the backend at
30 s, and ``get_session.__aexit__`` then raised
:class:`PendingRollbackError` on its unconditional ``await
session.commit()``. The poisoned connection was returned to the pool
and the next checkout re-warned every cycle until MT-800 FIX B reset
the pool ~30 min later (matching the operator-reported "pool resets
every ~30 min" symptom).

The fix in :func:`core.db.engine._safe_commit_or_rollback` swaps the
unconditional commit for a state-aware teardown:

* Session never began a transaction → ``rollback`` (no-op, cheaper than
  commit, idempotent on a closed connection).
* Session in a healthy transaction → ``commit`` (unchanged).
* Session in pending-rollback / connection-invalid state →
  ``rollback`` instead, log at WARNING with the trigger reason.

This test asserts the third branch: a session whose ``commit`` raises a
broken-transaction signature must NOT propagate to the caller, MUST log
a single WARNING, and MUST leave the session rolled back so the next
pool checkout starts clean. Unit-scoped (no DB), so it runs in CI
without Postgres.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
import logging
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy.exc import PendingRollbackError

from core.db import engine as engine_mod


def _broken_txn_session() -> Any:
    """Build a session stub whose commit() raises PendingRollbackError.

    Mirrors the SQLAlchemy 2.0 prod traceback: the session reports it
    is in a transaction, but the underlying connection has been
    invalidated so commit cannot reach the server.
    """
    session = MagicMock()
    session.in_transaction = MagicMock(return_value=True)
    session.commit = AsyncMock(
        side_effect=PendingRollbackError(
            "Can't reconnect until invalid transaction is rolled back. "
            "Please rollback() fully before proceeding.",
            None,
            None,
        ),
    )
    session.rollback = AsyncMock(return_value=None)
    return session


@pytest.mark.asyncio
async def test_safe_commit_or_rollback_swallows_pending_rollback(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A poisoned commit must rollback + log instead of raising."""
    session = _broken_txn_session()
    caplog.set_level(logging.WARNING, logger="core.db.engine")

    # Must not raise — that was the prod bug.
    await engine_mod._safe_commit_or_rollback(session)

    session.commit.assert_awaited_once()
    session.rollback.assert_awaited()
    blip_logs = [
        r for r in caplog.records if "commit_skipped_after_blip" in r.getMessage()
    ]
    assert blip_logs, (
        "_safe_commit_or_rollback must emit a single WARNING when it "
        f"swallows a poisoned commit; messages={[r.getMessage() for r in caplog.records]}"
    )


@pytest.mark.asyncio
async def test_safe_commit_or_rollback_no_txn_skips_commit() -> None:
    """A session never in a transaction must rollback (cheap), not commit."""
    session = MagicMock()
    session.in_transaction = MagicMock(return_value=False)
    session.commit = AsyncMock(return_value=None)
    session.rollback = AsyncMock(return_value=None)

    await engine_mod._safe_commit_or_rollback(session)

    session.commit.assert_not_awaited()
    session.rollback.assert_awaited()


@pytest.mark.asyncio
async def test_safe_commit_or_rollback_propagates_unrelated_failures() -> None:
    """A genuine commit failure (not a broken-txn signature) must surface.

    The fix narrows the swallow to known invalid-transaction markers; a
    constraint violation or serialisation failure during commit must
    still escape so the caller can react.
    """
    session = MagicMock()
    session.in_transaction = MagicMock(return_value=True)
    session.commit = AsyncMock(side_effect=RuntimeError("disk full"))
    session.rollback = AsyncMock(return_value=None)

    with pytest.raises(RuntimeError, match="disk full"):
        await engine_mod._safe_commit_or_rollback(session)
    # Even when we re-raise we MUST still leave the session rolled
    # back so the connection returns clean to the pool.
    session.rollback.assert_awaited()


@pytest.mark.asyncio
async def test_get_session_continues_after_pending_rollback(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """End-to-end: a body that yields fine but whose teardown commit is
    poisoned must NOT surface the PendingRollbackError to the caller.

    Reproduces the supervisor flow: take session, run advisory-lock
    work, idle past the Postgres ``idle_in_transaction_session_timeout``
    (simulated by invalidating commit), exit the ``async with``. Pre-
    fix the exit raised; post-fix it returns silently and the next
    request picks up a clean session from the pool.
    """
    fake_session = _broken_txn_session()

    @asynccontextmanager
    async def _fake_session_maker_call() -> Any:
        yield fake_session

    fake_factory = MagicMock(return_value=_fake_session_maker_call())

    async def _fake_make_session_factory() -> Any:
        return fake_factory

    monkeypatch.setattr(
        engine_mod,
        "get_async_session_maker",
        _fake_make_session_factory,
    )
    caplog.set_level(logging.WARNING, logger="core.db.engine")

    # Body yields cleanly; the post-yield teardown is what used to
    # raise. The contract: caller sees nothing, logs a single warning.
    async with engine_mod.get_session() as sess:
        assert sess is fake_session

    fake_session.rollback.assert_awaited()
    blip_logs = [
        r for r in caplog.records if "commit_skipped_after_blip" in r.getMessage()
    ]
    assert blip_logs, "expected one WARNING describing the swallow path"
