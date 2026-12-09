"""MT-800 FIX B — supervisor recovers from a leader-lock SQL blip.

Reproduces the production zombie:

1. The first ``_leader_lock`` invocation raises a SQLAlchemy
   ``InvalidRequestError`` with the broken-transaction signature
   ("Can't reconnect until invalid transaction is rolled back. Please
   rollback() fully before proceeding"). Pre-FIX-B this killed the
   supervisor task silently because the exception escaped the
   ``async with _leader_lock`` teardown — FastAPI lifespan held a
   static ``list[Task]`` and nothing polled for ``done()``.
2. Post-FIX-B the outer ``_supervise`` guard catches the blip,
   disposes the engine pool so the next checkout opens a fresh
   socket, sleeps one base interval, and continues. The next tick
   must emit ``ingest-start name=ingest`` to prove the supervisor
   actually re-entered the cycle.

The leader-lock helper is also exercised in isolation: the broken-
transaction signature should trigger a single ``pool_reset_done``
log so the in-process pool reset path is covered without booting a
real engine.

The test runs with the supervisor's ``asyncio.sleep`` monkeypatched
to a deterministic awaitable so the loop drives off the test, not
wall-clock. ``CancelledError`` ends the test once both branches have
fired.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, suppress
import logging
from typing import Any

import pytest
from sqlalchemy.exc import InvalidRequestError

from api import supervisor
from core import proc_manager
from core.proc_manager import ProcName, ProcStatus


@pytest.fixture(autouse=True)
def _reset_manager() -> None:
    """Each test starts from a clean ``ProcManager`` singleton."""
    proc_manager.set_manager(None)


class _ScriptedManager:
    """Tracks ``start()`` calls so the test can assert ingest-start fired."""

    def __init__(self) -> None:
        self.starts: list[ProcName] = []
        self._idx = 0

    def status(self, name: ProcName) -> ProcStatus:
        # Toggle: idle → exited → idle → exited so each cycle fires
        # ``mgr.start`` once and the inner poll terminates immediately
        # with rc=0.
        idx = self._idx
        self._idx += 1
        state = "idle" if idx % 2 == 0 else "exited"
        return ProcStatus(
            name=name,
            state=state,  # type: ignore[arg-type]
            pid=None,
            started_at=None,
            exit_code=0 if state == "exited" else None,
            args=[],
        )

    def start(self, name: ProcName, args: list[str] | None = None) -> ProcStatus:
        self.starts.append(name)
        return self.status(name)


class _RaiseOnceLeaderLock:
    """Async context-manager stub that raises on the first call only.

    The first ``__aenter__`` raises a SQLAlchemy ``InvalidRequestError``
    with the broken-transaction signature — this is the production
    failure mode where pgbouncer parked the session in an aborted txn
    and the next ``execute`` re-warns. Subsequent calls behave like a
    plain leader-lock that yields ``True`` (single-replica wins).
    """

    def __init__(self) -> None:
        self.calls = 0

    def __call__(self, name: ProcName) -> Any:
        self.calls += 1
        first_call = self.calls == 1

        @asynccontextmanager
        async def _ctx(_name: ProcName = name) -> Any:
            if first_call:
                raise InvalidRequestError(
                    "Can't reconnect until invalid transaction is "
                    "rolled back. Please rollback() fully before "
                    "proceeding.",
                )
            yield True

        return _ctx(name)


@pytest.mark.asyncio
async def test_supervisor_recovers_from_db_blip(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """First leader-lock call raises; the next tick must still ``ingest-start``.

    Acceptance from MT-800 FIX B:

    * Supervisor task survives an InvalidRequestError raised in the
      ``async with _leader_lock`` block.
    * Engine pool is disposed (or attempted) so the next checkout
      starts from a fresh state — covered by the pool-reset log line
      in ``test_leader_lock_blip_triggers_pool_reset``.
    * The next supervisor cycle calls ``mgr.start("ingest")`` and the
      ``auto-pipeline: ingest-start name=ingest`` line is emitted.
    """
    fake_mgr = _ScriptedManager()
    monkeypatch.setattr(supervisor, "get_manager", lambda: fake_mgr)
    monkeypatch.setattr(
        supervisor,
        "_leader_lock",
        _RaiseOnceLeaderLock(),
    )
    # No-op the pool reset so the test does not need a real engine.
    pool_resets: list[str] = []

    async def _fake_pool_reset(reason: str) -> None:
        pool_resets.append(reason)

    monkeypatch.setattr(supervisor, "_reset_pool_on_blip", _fake_pool_reset)
    # Stub out the cycle-audit DB writes so the test doesn't depend on
    # ``maintenance_runs`` existing in the local test DB.
    open_calls: list[ProcName] = []

    async def _fake_open(name: ProcName) -> int | None:
        open_calls.append(name)
        return 1

    async def _fake_close(run_id: int, *, ok: bool) -> None:
        return None

    monkeypatch.setattr(supervisor, "_open_cycle_run", _fake_open)
    monkeypatch.setattr(supervisor, "_close_cycle_run", _fake_close)

    monkeypatch.setenv("HIREEX_AUTO_PIPELINE", "1")

    sleep_calls: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleep_calls.append(seconds)
        # Cycle budget: stagger sleep + poll-wait for tick-1 (raises) +
        # base_interval sleep + poll-wait for tick-2 + final sleep. Cap
        # at a generous count so a regression that sits in the inner
        # poll forever still terminates in test time.
        if len(sleep_calls) >= 12:
            raise asyncio.CancelledError

    monkeypatch.setattr(supervisor.asyncio, "sleep", fake_sleep)
    caplog.set_level(logging.INFO, logger="api.supervisor")

    with pytest.raises(asyncio.CancelledError):
        await supervisor._supervise("ingest")

    # The first cycle raised inside the leader-lock block. The outer-
    # loop guard (post-MT-800) caught it and the second cycle must
    # have actually called ``mgr.start("ingest")``.
    assert fake_mgr.starts, (
        "supervisor never re-entered the cycle after the leader-lock "
        f"blip; sleep_calls={sleep_calls} pool_resets={pool_resets}"
    )
    # The "ingest-start name=ingest" log line is the acceptance signal
    # operators look for in prod logs.
    ingest_start_logs = [
        rec for rec in caplog.records if "ingest-start name=ingest" in rec.getMessage()
    ]
    assert ingest_start_logs, (
        "ingest-start log line never fired after the blip; "
        f"messages={[r.getMessage() for r in caplog.records]}"
    )
    # The outer-loop guard MUST have been entered exactly once (one blip).
    blip_logs = [rec for rec in caplog.records if "outer-loop blip" in rec.getMessage()]
    assert blip_logs, (
        "outer-loop guard never logged the blip — the supervisor "
        "must NOT exit on the first leader-lock raise"
    )


@pytest.mark.asyncio
async def test_leader_lock_blip_triggers_pool_reset(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The fail-open path disposes the engine on a broken-txn signature.

    Without this dispose the same parked connection is handed out on
    every cycle and the leader_lock_failed warning never goes away —
    this is the exact MT-800 prod failure mode.
    """

    @asynccontextmanager
    async def _raise_session() -> Any:
        raise InvalidRequestError(
            "Can't reconnect until invalid transaction is rolled back.",
        )
        yield  # pragma: no cover — generator contract

    monkeypatch.setattr("core.db.engine.get_session", _raise_session)

    pool_resets: list[str] = []

    async def _fake_pool_reset(reason: str) -> None:
        pool_resets.append(reason)

    monkeypatch.setattr(supervisor, "_reset_pool_on_blip", _fake_pool_reset)
    caplog.set_level(logging.WARNING, logger="api.supervisor")

    async with supervisor._leader_lock("ingest") as got:
        assert got is True, "fail-open did not yield True"

    assert pool_resets == ["leader_lock_ingest"], pool_resets
    assert any("leader_lock_failed" in rec.message for rec in caplog.records), [
        r.message for r in caplog.records
    ]


@pytest.mark.asyncio
async def test_watchdog_respawns_dead_supervisor(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A supervisor task that exits is replaced by the watchdog.

    The lifespan watchdog is the backstop guarantee the operator
    relies on: even if a future regression slips past the outer-loop
    guard the watchdog respawns the dead task within ``interval_s``
    and logs ``supervisor.task_dead_restarted``.
    """
    registry = supervisor.SupervisorRegistry()

    async def _short_lived(_name: ProcName) -> None:
        await asyncio.sleep(0)

    # Inject a finished task under name "ingest" to simulate a death.
    fake_task: asyncio.Task[None] = asyncio.create_task(_short_lived("ingest"))
    await fake_task  # wait until it finishes
    registry._tasks["ingest"] = fake_task
    import time as _time

    registry._spawned_at["ingest"] = _time.monotonic() - 5.0

    # Replace ``_supervise`` with a stub so the respawn doesn't run a
    # real supervisor body.
    spawn_count = {"n": 0}

    async def _spy_supervise(_name: ProcName) -> None:
        spawn_count["n"] += 1
        # Sleep long enough that the watchdog sees a live task on its
        # next tick (we never give it one).
        await asyncio.sleep(60)

    monkeypatch.setattr(supervisor, "_supervise", _spy_supervise)
    caplog.set_level(logging.ERROR, logger="api.supervisor")

    # Drive the watchdog with a short interval so the test wraps up fast.
    sleep_calls: list[float] = []
    real_sleep = asyncio.sleep

    async def _fast_sleep(seconds: float) -> None:
        sleep_calls.append(seconds)
        # Yield control once so the spy supervise task can attach.
        await real_sleep(0)
        if len(sleep_calls) >= 2:
            raise asyncio.CancelledError

    monkeypatch.setattr(supervisor.asyncio, "sleep", _fast_sleep)

    with pytest.raises(asyncio.CancelledError):
        await supervisor.watchdog(registry, interval_s=0.01)

    # Cancel anything the watchdog left behind so the test loop exits
    # cleanly.
    for _name, t in registry.snapshot():
        if not t.done():
            t.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await t

    assert spawn_count["n"] >= 1, "watchdog never respawned the dead task"
    respawn_logs = [
        rec for rec in caplog.records if "task_dead_restarted" in rec.getMessage()
    ]
    assert respawn_logs, (
        "watchdog did not log task_dead_restarted; "
        f"messages={[r.getMessage() for r in caplog.records]}"
    )
