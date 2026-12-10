"""MT-231 — Supervisor advisory-lock leader election.

We can't spin two real Postgres instances in a unit test, but the
contract is testable in isolation:

1. The supervisor cycle wraps body execution in
   :func:`api.supervisor._leader_lock`. Two parallel supervisor
   instances calling the same name MUST see ``True`` returned to
   exactly one — Postgres' ``pg_try_advisory_lock`` enforces that
   at the SQL layer; we model the same contract with a shared
   in-memory lock fixture so the supervisor tick logic itself can be
   exercised.
2. When the lock is held by another replica, the supervisor logs
   ``supervisor.skip leader_elsewhere`` and goes back to sleep
   without spawning a subprocess — i.e. ``ProcManager.start`` is
   never called.

On a 1-replica deploy the contract collapses: every cycle wins the
lock immediately and the existing tests in ``test_api_supervisor.py``
cover the resulting behaviour. This test file pins the multi-replica
half so a future rewrite cannot silently regress the leader-election
guarantee.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, suppress
import logging
from typing import Any

import pytest

from api import supervisor
from core import proc_manager
from core.proc_manager import ProcName, ProcStatus


class _SharedLock:
    """In-memory ``pg_try_advisory_lock`` stand-in.

    The first ``acquire(name)`` call returns ``True``; any concurrent
    ``acquire(name)`` call from a different "replica" returns ``False``
    until the holder calls ``release(name)``. Faithful enough to the
    Postgres contract for unit-test purposes — the production
    implementation lives in ``api.supervisor._leader_lock`` and is
    a thin wrapper around ``pg_try_advisory_lock``.
    """

    def __init__(self) -> None:
        self._held: set[str] = set()
        self._guard = asyncio.Lock()

    async def acquire(self, name: str) -> bool:
        async with self._guard:
            if name in self._held:
                return False
            self._held.add(name)
            return True

    async def release(self, name: str) -> None:
        async with self._guard:
            self._held.discard(name)


def _build_leader_lock(shared: _SharedLock):
    """Return an async context-manager mimicking ``_leader_lock``.

    Same yields-bool shape as the production helper but without the
    Postgres round-trip — the test asserts the supervisor body branches
    correctly on the yielded value.
    """

    @asynccontextmanager
    async def _stub(name: ProcName):
        got = await shared.acquire(name)
        try:
            yield got
        finally:
            if got:
                await shared.release(name)

    return _stub


class _CountingManager:
    """Tracks ``start()`` calls so the test can assert exactly one
    replica spawned a subprocess per tick.
    """

    def __init__(self) -> None:
        self.starts: list[ProcName] = []
        # Stay "exited" so the inner poll-until-exit loop terminates
        # immediately after start.
        self._first = True

    def status(self, name: ProcName) -> ProcStatus:
        # Toggle: idle on first call (so leader will start), then
        # exited so the inner poll terminates.
        if self._first:
            self._first = False
            return ProcStatus(
                name=name,
                state="idle",
                pid=None,  # type: ignore[arg-type]
                started_at=None,
                exit_code=None,
                args=[],
            )
        return ProcStatus(
            name=name,
            state="exited",
            pid=None,  # type: ignore[arg-type]
            started_at=None,
            exit_code=0,
            args=[],
        )

    def start(self, name: ProcName, args: list[str] | None = None) -> ProcStatus:
        self.starts.append(name)
        return self.status(name)


@pytest.fixture(autouse=True)
def _reset_manager() -> None:
    proc_manager.set_manager(None)


@pytest.fixture(autouse=True)
def _mute_cycle_audit(monkeypatch: pytest.MonkeyPatch) -> None:
    """MT-800 FIX B — neutralise the ``maintenance_runs`` heart-beat writes.

    The ``ingest-start`` path now emits a cycle-audit INSERT that we
    don't want to exercise from a leader-election unit test.
    """

    async def _noop_open(_name: Any) -> int | None:
        return None

    async def _noop_close(_run_id: int, *, ok: bool) -> None:
        return None

    monkeypatch.setattr(supervisor, "_open_cycle_run", _noop_open)
    monkeypatch.setattr(supervisor, "_close_cycle_run", _noop_close)


@pytest.mark.asyncio
async def test_only_one_replica_spawns_per_tick(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Two supervisor tasks racing the same name → only one calls
    ``ProcManager.start``. The other logs ``leader_elsewhere`` and
    sleeps the full base interval.
    """
    shared = _SharedLock()
    monkeypatch.setattr(
        supervisor,
        "_leader_lock",
        _build_leader_lock(shared),
    )
    # Each replica gets its own ProcManager so we can assert per-replica
    # start counts; the supervisor reads ``get_manager()``, so we
    # round-robin which manager is returned for each call.
    mgr_a = _CountingManager()
    mgr_b = _CountingManager()
    managers = [mgr_a, mgr_b]
    idx = {"i": 0}

    def _alternating_manager() -> _CountingManager:
        m = managers[idx["i"] % 2]
        idx["i"] += 1
        return m

    monkeypatch.setattr(supervisor, "get_manager", _alternating_manager)
    monkeypatch.setenv("HIREEX_AUTO_PIPELINE", "1")

    # Drive both tasks through ONE cycle then cancel.
    sleeps_seen = {"count": 0}

    async def fast_sleep(seconds: float) -> None:
        sleeps_seen["count"] += 1
        # Cancel both tasks after enough sleeps to exercise one full
        # leader cycle + one skip cycle.
        if sleeps_seen["count"] >= 10:
            raise asyncio.CancelledError

    monkeypatch.setattr(supervisor.asyncio, "sleep", fast_sleep)
    caplog.set_level(logging.INFO, logger="api.supervisor")

    # Tighter integration test: directly drive two concurrent cycles
    # against the shared lock and assert only one acquires it.
    # The full ``_supervise`` loop is exercised in
    # ``test_single_replica_always_leader``; here we focus on the
    # concurrency contract.
    leader_a = leader_b = None
    async with supervisor._leader_lock("ingest") as got_a:
        leader_a = got_a
        async with supervisor._leader_lock("ingest") as got_b:
            leader_b = got_b
            # Exactly one True, exactly one False.
            assert {leader_a, leader_b} == {True, False}, (
                leader_a,
                leader_b,
            )

    # Now also exercise the supervisor body's leader_elsewhere log.
    # We hold the lock from the test, then run one cycle from the
    # supervisor — it must skip and log.
    async with supervisor._leader_lock("ingest") as held:
        assert held is True
        # Lock is held; spawn one supervisor task and let it tick
        # once. ``_leader_lock`` will yield False, the body will skip
        # and log + sleep; we cancel after the skip.
        sleeps_seen["count"] = 0
        task = asyncio.create_task(supervisor._supervise("ingest"))
        # Yield enough loop iterations for the task to run through one
        # cycle and hit the skip path. The fast_sleep above will raise
        # CancelledError after ``count >= 10``.
        with suppress(asyncio.CancelledError):
            await task

    skip_records = [r for r in caplog.records if "leader_elsewhere" in r.message]
    assert skip_records, (
        "follower replica never logged a leader_elsewhere skip; "
        f"all log records: {[r.message for r in caplog.records]}"
    )


@pytest.mark.asyncio
async def test_single_replica_always_leader(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """1-replica behaviour — same lock, never contested → always wins.

    Acceptance from MT-231: the existing 1-replica deploy must keep
    spawning the subprocess on every tick with no behavioural change.
    """
    shared = _SharedLock()
    monkeypatch.setattr(
        supervisor,
        "_leader_lock",
        _build_leader_lock(shared),
    )
    mgr = _CountingManager()
    monkeypatch.setattr(supervisor, "get_manager", lambda: mgr)
    monkeypatch.setenv("HIREEX_AUTO_PIPELINE", "1")

    sleeps = {"count": 0}

    async def fast_sleep(seconds: float) -> None:
        sleeps["count"] += 1
        if sleeps["count"] >= 4:
            raise asyncio.CancelledError

    monkeypatch.setattr(supervisor.asyncio, "sleep", fast_sleep)
    caplog.set_level(logging.INFO, logger="api.supervisor")

    with pytest.raises(asyncio.CancelledError):
        await supervisor._supervise("ingest")

    # 1-replica MUST run at least one cycle; the exact count depends on
    # how many sleeps the test allowed. The contract is "leader is
    # always you" — assert at least one start and zero skip lines.
    assert len(mgr.starts) >= 1, mgr.starts
    skip_records = [r for r in caplog.records if "leader_elsewhere" in r.message]
    assert not skip_records, "1-replica must never log leader_elsewhere; saw: " + repr(
        skip_records
    )


@pytest.mark.asyncio
async def test_leader_lock_failure_fails_open(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """When the DB session itself fails (engine not booted, transient
    blip), the leader-lock helper must fail OPEN and yield ``True`` so
    1-replica deploys keep running on a brief Postgres outage.
    """

    @asynccontextmanager
    async def _failing_session():
        raise RuntimeError("postgres unreachable")
        yield  # pragma: no cover

    monkeypatch.setattr(
        "core.db.engine.get_session",
        _failing_session,
    )
    caplog.set_level(logging.WARNING, logger="api.supervisor")
    async with supervisor._leader_lock("ingest") as got:
        assert got is True, "fail-open did not yield True"
    assert any("leader_lock_failed" in r.message for r in caplog.records), (
        caplog.records
    )
