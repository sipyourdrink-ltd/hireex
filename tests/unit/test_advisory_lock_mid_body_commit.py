"""MT-153 — `with_advisory_lock` rejects bodies that commit mid-flow.

The advisory lock is ``pg_try_advisory_xact_lock`` (transaction-scoped),
so a job body that calls ``await session.commit()`` mid-flow ends the
wrapper's transaction and releases the lock — letting a sibling
replica race the same job (double-debit on the OR-probe burst,
corrupted maintenance_runs audit row).

We assert two contracts:

1. The wrapper raises a clear error when the body left the session
   committed.
2. ``free_pool._write_cache`` no longer calls ``commit`` itself —
   the wrapper's session lifecycle handles the final commit.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
import inspect
from typing import Any
from unittest.mock import MagicMock

import pytest

from core.billing import free_pool as fp_mod
from core.maintenance.scheduler import JobSpec, with_advisory_lock


def test_write_cache_does_not_commit_session() -> None:
    """Source-level guard: ``_write_cache`` body must not call commit().

    Static check on the function source — the runtime guard in
    ``with_advisory_lock`` covers behaviour, this catches the regression
    at unit-test time even when nothing exercises the cron.
    """
    src = inspect.getsource(fp_mod._write_cache)
    assert "session.commit" not in src, (
        "MT-153 regression: free_pool._write_cache must not call "
        "session.commit() — the wrapper's transaction must outlive "
        "the body or pg_try_advisory_xact_lock releases mid-flow."
    )


@pytest.mark.asyncio
async def test_advisory_lock_raises_when_body_commits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A hostile body that commits mid-flow must trip the wrapper guard."""

    # Build a fake session that mimics the in_transaction() contract.
    in_tx = {"value": True}

    class _FakeSession:
        async def __aenter__(self) -> _FakeSession:
            return self

        async def __aexit__(self, *_: object) -> None:
            return None

        async def execute(self, *_a: object, **_k: object) -> Any:
            result = MagicMock()
            # _open_run_row expects a row with id; pg_advisory_lock
            # expects a scalar(); SQL strings vary so cover both.
            result.first = lambda: (123,)
            result.scalar = lambda: True  # advisory lock acquired
            return result

        def in_transaction(self) -> bool:
            return in_tx["value"]

        async def commit(self) -> None:
            return None

        async def rollback(self) -> None:
            return None

    @asynccontextmanager
    async def _factory() -> Any:
        yield _FakeSession()

    async def _hostile_body(session: Any) -> int:
        in_tx["value"] = False  # simulate a mid-body commit
        return 42

    spec = JobSpec(
        name="refresh_free_pool",
        hour="4",
        minute="15",
        second=None,
        minute_interval=None,
        body=_hostile_body,
    )

    with pytest.raises(RuntimeError, match="committed mid-body"):
        await with_advisory_lock(_factory, spec)


@pytest.mark.asyncio
async def test_advisory_lock_passes_when_body_keeps_transaction() -> None:
    """Sanity: a well-behaved body that does NOT commit returns cleanly."""

    class _FakeSession:
        async def __aenter__(self) -> _FakeSession:
            return self

        async def __aexit__(self, *_: object) -> None:
            return None

        async def execute(self, *_a: object, **_k: object) -> Any:
            result = MagicMock()
            result.first = lambda: (321,)
            result.scalar = lambda: True
            return result

        def in_transaction(self) -> bool:
            return True

        async def commit(self) -> None:
            return None

        async def rollback(self) -> None:
            return None

    @asynccontextmanager
    async def _factory() -> Any:
        yield _FakeSession()

    async def _good_body(session: Any) -> int:
        return 7  # rows_touched

    spec = JobSpec(
        name="retention_sweep",
        hour="3",
        minute="0",
        second=None,
        minute_interval=None,
        body=_good_body,
    )

    result = await with_advisory_lock(_factory, spec)
    assert result == 7
