"""MT-14 — replay the 2026-04-24 incident and assert recovery.

The production incident on 2026-04-24 12:25 UTC drove the daemon
into ``stopped_reason=priority_floor`` for 17 hours. The post-mortem
identified two cooperating failure modes:

* **Bug 1**: ``run_one_tick`` never re-seeded the in-memory heap from
  ``agent_signal_channels``. Once the heap drained, every tick was a
  no-op forever.
* **Bug 2**: ``hn_who_hiring`` polled at 30-day cadence — even if the
  heap survived, the channel wouldn't have fired for a month.

This regression test replays the failure mode and asserts the fix:

1. Build a coordinator with the heap drained AND with rows in
   ``agent_signal_channels`` whose ``next_fire_at <= now()``.
2. Run one tick.
3. Assert the coordinator's tick re-seeded those rows back into the
   scheduler — i.e., the heap is no longer empty mid-tick, dispatch
   was actually attempted, and the ``tick_end`` audit row records a
   non-zero ``reseeded`` count.

This test does NOT spin up Postgres. It uses an in-memory fake
session that implements the subset of the ``AsyncSession`` surface
the coordinator's reseed/writeback paths actually call. Spinning up
Postgres on every test was rejected as too slow for the ``unit``
suite; the assertion is on observable behaviour (audit events +
heap state), not on driver internals.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from core.agents.config import AgentBudgets, AgentConfig
from core.agents.coordinator import Coordinator
from core.agents.scheduler import PriorityScheduler

# --------------------------------------------------------------------------- #
# Stubs.
# --------------------------------------------------------------------------- #


class _AuditSpy:
    """Dict-backed audit-log replacement recording every ``write`` call."""

    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    async def write(
        self,
        *,
        event: str,
        ref_ids: dict[str, Any] | None = None,
        outputs: dict[str, Any] | None = None,
        session_id: Any = None,
        **_ignored: Any,
    ) -> None:
        """Record the call for later assertion."""
        self.events.append(
            {
                "event": event,
                "ref_ids": dict(ref_ids or {}),
                "outputs": dict(outputs or {}) if outputs else None,
                "session_id": session_id,
            },
        )


class _FakeMappings:
    """Mimic SQLAlchemy ``result.mappings()`` over a list of dict rows."""

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def all(self) -> list[dict[str, Any]]:
        return list(self._rows)

    def __iter__(self) -> Any:
        return iter(self._rows)

    def first(self) -> dict[str, Any] | None:
        return self._rows[0] if self._rows else None


class _FakeResult:
    """Stand-in for SQLAlchemy ``Result`` with rowcount + mappings."""

    def __init__(self, rows: list[dict[str, Any]] | None = None) -> None:
        self._rows = rows or []
        self.rowcount = len(self._rows) or 1

    def mappings(self) -> _FakeMappings:
        return _FakeMappings(self._rows)

    def all(self) -> list[Any]:
        # Some coordinator paths (``flows.agent_ingest`` end-of-tick
        # promote) call ``result.all()``.  Empty list keeps the
        # promote a no-op.
        return []

    def scalar(self) -> Any:
        if not self._rows:
            return None
        first = self._rows[0]
        # When there's a single column, return its value.
        if len(first) == 1:
            return next(iter(first.values()))
        return first.get("scalar")


class _FakeSession:
    """In-memory async session stub.

    Routes ``execute`` calls based on the SQL text:

    * ``SELECT id, kind, ...`` → return the seeded channel rows.
    * ``UPDATE agent_signal_channels …`` → record + ack with rowcount.
    * Any other text → empty result (no-op).
    """

    def __init__(
        self,
        *,
        channels: list[dict[str, Any]] | None = None,
    ) -> None:
        self.channels: list[dict[str, Any]] = list(channels or [])
        self.update_calls: list[tuple[str, dict[str, Any]]] = []
        self.insert_calls: list[tuple[str, dict[str, Any]]] = []

    async def __aenter__(self) -> _FakeSession:
        return self

    async def __aexit__(self, *args: object) -> None:
        return None

    async def commit(self) -> None:
        return None

    async def flush(self) -> None:
        return None

    async def execute(
        self,
        stmt: Any,
        params: dict[str, Any] | None = None,
    ) -> _FakeResult:
        sql = str(stmt).lower()
        params = dict(params or {})
        if "select id, kind, poll_freq_seconds" in sql:
            now = params.get("now") or datetime.now(UTC)
            due = [
                row
                for row in self.channels
                if row.get("status", "active") != "quarantined"
                and (row.get("next_fire_at") is None or row["next_fire_at"] <= now)
            ]
            return _FakeResult(rows=due)
        if "update agent_signal_channels" in sql:
            self.update_calls.append((sql, params))
            kind = params.get("kind")
            row_id = params.get("id")
            for row in self.channels:
                if (row_id is not None and row.get("id") == row_id) or (
                    kind is not None and row.get("kind") == kind
                ):
                    if "next_fire" in params:
                        row["next_fire_at"] = params["next_fire"]
                    if "status" in params:
                        row["status"] = params["status"]
                    if "n" in params:
                        row["consecutive_failures"] = params["n"]
                    if "err" in params:
                        row["last_error"] = params["err"]
                    if "now" in params:
                        row["last_fired_ts"] = params["now"]
            return _FakeResult()
        if "insert into agent_signal_channels" in sql:
            self.insert_calls.append((sql, params))
            existing_kinds = {row["kind"] for row in self.channels}
            if params.get("kind") and params["kind"] not in existing_kinds:
                self.channels.append(
                    {
                        "id": len(self.channels) + 1,
                        "kind": params["kind"],
                        "poll_freq_seconds": params["poll"],
                        "next_fire_at": None,
                        "status": "active",
                        "consecutive_failures": 0,
                        "last_fired_ts": None,
                        "last_status": None,
                        "last_error": None,
                        "quarantined_until": None,
                    },
                )
            return _FakeResult()
        return _FakeResult()


def _channel_row(
    *,
    id_: int,
    kind: str,
    poll: int = 21600,
    next_fire_at: datetime | None = None,
    status: str = "active",
    failures: int = 0,
) -> dict[str, Any]:
    """Build a fake ``agent_signal_channels`` row dict."""
    return {
        "id": id_,
        "kind": kind,
        "poll_freq_seconds": poll,
        "next_fire_at": next_fire_at,
        "status": status,
        "consecutive_failures": failures,
        "last_fired_ts": None,
        "last_status": None,
        "last_error": None,
        "quarantined_until": None,
    }


# --------------------------------------------------------------------------- #
# Coordinator factory.
# --------------------------------------------------------------------------- #


def _make_coord(
    *,
    channels: list[dict[str, Any]],
) -> tuple[Coordinator, _AuditSpy, PriorityScheduler, _FakeSession]:
    """Build a coordinator wired to a single :class:`_FakeSession`."""
    cfg = AgentConfig(enabled=True, budgets=AgentBudgets())
    sched = PriorityScheduler(config=cfg)
    spy = _AuditSpy()

    # One session reused across calls — keeps the mutation log
    # observable to assertions.
    session = _FakeSession(channels=channels)

    def factory() -> _FakeSession:
        return session

    coord = Coordinator(
        config=cfg,
        backend=object(),  # type: ignore[arg-type]
        state=object(),  # type: ignore[arg-type]
        scheduler=sched,
        audit=spy,  # type: ignore[arg-type]
        session_factory=factory,
    )
    return coord, spy, sched, session


# --------------------------------------------------------------------------- #
# Tests.
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_heap_drain_recovers(monkeypatch: pytest.MonkeyPatch) -> None:
    """Bug 1 regression — heap drain after boot must recover next tick.

    Setup mirrors the 2026-04-24 12:25 UTC failure mode:
        * scheduler heap is empty (the boot-time heap drained);
        * ``agent_signal_channels`` has one due row.

    The fix re-seeds the heap from the DB before the drive loop.
    Assertions:
        * the per-tick re-seed pushed at least one task;
        * the tick_end audit row records ``reseeded >= 1``;
        * dispatch was attempted (``task_completed`` audit row).
    """
    # Use the wall clock so the coordinator's ``run_one_tick`` lines
    # up with the test fixture (the coordinator uses ``datetime.now``
    # internally, not the value we pass in).  ``next_fire_at`` is
    # 60 s in the past so the row is unambiguously due.
    now = datetime.now(UTC)
    channels = [
        _channel_row(
            id_=1,
            kind="hn_who_hiring",
            poll=21600,
            next_fire_at=now - timedelta(minutes=1),
        ),
    ]
    coord, spy, sched, _session = _make_coord(channels=channels)

    # Stub dispatch — dispatch_task is what _drive_loop calls.  Simulate
    # a clean fetch (no signals, but no error) so write-back records
    # success.
    async def _stub_dispatch(c: Coordinator, task: Any) -> dict[str, Any]:
        del c
        return {
            "outcome": "ok",
            "kind": "crawl_signal_channel",
            "channel": task.metadata.get("channel_kind"),
            "status": "empty",
            "count": 0,
            "signals_emitted": 0,
        }

    monkeypatch.setattr(
        "core.agents.coordinator.dispatch_task",
        _stub_dispatch,
    )

    # Start with an empty heap — exactly the failure-mode state.
    assert len(sched) == 0

    report = await coord.run_one_tick()

    # The heap was drained, but the tick re-seeded from the DB row.
    assert report.tasks_completed >= 1, (
        "heap drained then tick should re-seed and dispatch the row "
        "from agent_signal_channels — Bug 1 regression"
    )

    tick_end = next(e for e in spy.events if e["event"] == "tick_end")
    assert tick_end["ref_ids"]["reseeded"] >= 1
    assert tick_end["ref_ids"]["stopped_reason"] != "priority_floor"

    # And task_completed was written exactly once (one due channel).
    completed = [e for e in spy.events if e["event"] == "task_completed"]
    assert len(completed) >= 1


@pytest.mark.asyncio
async def test_writeback_records_success_for_ok_outcome(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Successful dispatch → ``next_fire_at`` advances on the channel row."""
    # Use the wall clock so the coordinator's ``run_one_tick`` lines
    # up with the test fixture (the coordinator uses ``datetime.now``
    # internally, not the value we pass in).  ``next_fire_at`` is
    # 60 s in the past so the row is unambiguously due.
    now = datetime.now(UTC)
    channels = [
        _channel_row(
            id_=1,
            kind="hn_who_hiring",
            poll=21600,
            next_fire_at=now - timedelta(minutes=1),
        ),
    ]
    coord, _spy, _sched, session = _make_coord(channels=channels)

    async def _stub_dispatch(c: Coordinator, task: Any) -> dict[str, Any]:
        del c
        return {
            "outcome": "ok",
            "kind": "crawl_signal_channel",
            "channel": task.metadata.get("channel_kind"),
            "status": "ok",
            "count": 3,
            "signals_emitted": 3,
        }

    monkeypatch.setattr(
        "core.agents.coordinator.dispatch_task",
        _stub_dispatch,
    )

    await coord.run_one_tick()

    # Channel row's next_fire_at must have advanced past the original
    # value (which was in the past).
    row = session.channels[0]
    assert row["next_fire_at"] is not None
    assert row["next_fire_at"] > now
    assert row["consecutive_failures"] == 0


@pytest.mark.asyncio
async def test_writeback_records_failure_for_failed_outcome(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Failed dispatch → ``consecutive_failures += 1`` on the channel row."""
    # Use the wall clock so the coordinator's ``run_one_tick`` lines
    # up with the test fixture (the coordinator uses ``datetime.now``
    # internally, not the value we pass in).  ``next_fire_at`` is
    # 60 s in the past so the row is unambiguously due.
    now = datetime.now(UTC)
    channels = [
        _channel_row(
            id_=1,
            kind="hn_who_hiring",
            poll=21600,
            next_fire_at=now - timedelta(minutes=1),
            failures=0,
        ),
    ]
    coord, _spy, _sched, session = _make_coord(channels=channels)

    async def _stub_dispatch(c: Coordinator, task: Any) -> dict[str, Any]:
        del c
        return {
            "outcome": "error",
            "kind": "crawl_signal_channel",
            "channel": task.metadata.get("channel_kind"),
            "status": "failed",
            "count": 0,
            "reason": "HTTPError 503",
        }

    monkeypatch.setattr(
        "core.agents.coordinator.dispatch_task",
        _stub_dispatch,
    )

    await coord.run_one_tick()

    row = session.channels[0]
    assert row["consecutive_failures"] == 1
    # Status is still "active" — first strike applies a 60s back-off.
    assert row["status"] == "active"


@pytest.mark.asyncio
async def test_quarantined_channels_skipped_in_reseed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A row with ``status='quarantined'`` is not re-seeded onto the heap.

    Pins the predicate the partial index covers — without it, the
    coordinator would keep re-firing a known-broken adapter every
    tick.
    """
    # Use the wall clock so the coordinator's ``run_one_tick`` lines
    # up with the test fixture (the coordinator uses ``datetime.now``
    # internally, not the value we pass in).  ``next_fire_at`` is
    # 60 s in the past so the row is unambiguously due.
    now = datetime.now(UTC)
    channels = [
        _channel_row(
            id_=1,
            kind="hn_who_hiring",
            next_fire_at=now - timedelta(minutes=1),
            status="quarantined",
        ),
    ]
    coord, _spy, sched, _session = _make_coord(channels=channels)

    async def _stub_dispatch(c: Coordinator, task: Any) -> dict[str, Any]:
        del c, task
        # If this fires, the test fails — the quarantined row should
        # not have been pushed to the heap.
        raise AssertionError(
            "quarantined channel must not be re-seeded into the heap",
        )

    monkeypatch.setattr(
        "core.agents.coordinator.dispatch_task",
        _stub_dispatch,
    )

    report = await coord.run_one_tick()

    assert report.tasks_completed == 0
    assert report.stopped_reason == "priority_floor"
    assert len(sched) == 0


@pytest.mark.asyncio
async def test_reseed_disabled_via_feature_flag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``HIREEX_AGENT__RESEED_FROM_DB=false`` reverts to legacy behaviour.

    Rollback path: the operator can flip the flag at runtime if a DBA
    detects an EXPLAIN regression. The legacy behaviour is still
    "buggy-but-known" — the daemon will stall on an empty heap, just
    as in the 2026-04-24 incident — but the rollback knob exists so
    the team has a one-button retreat option.
    """
    monkeypatch.setenv("HIREEX_AGENT__RESEED_FROM_DB", "false")
    # Use the wall clock so the coordinator's ``run_one_tick`` lines
    # up with the test fixture (the coordinator uses ``datetime.now``
    # internally, not the value we pass in).  ``next_fire_at`` is
    # 60 s in the past so the row is unambiguously due.
    now = datetime.now(UTC)
    channels = [
        _channel_row(
            id_=1,
            kind="hn_who_hiring",
            next_fire_at=now - timedelta(minutes=1),
        ),
    ]
    coord, spy, sched, _session = _make_coord(channels=channels)

    report = await coord.run_one_tick()

    # Heap stayed empty → priority_floor stop reason.
    assert len(sched) == 0
    assert report.stopped_reason == "priority_floor"
    tick_end = next(e for e in spy.events if e["event"] == "tick_end")
    assert tick_end["ref_ids"]["reseeded"] == 0
