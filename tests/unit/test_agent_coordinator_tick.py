"""Unit tests for the A-14 :class:`Coordinator` tick loop.

Drives ``run_one_tick`` / ``run_daemon`` / ``run_session`` through an
in-memory stub stack (stub scheduler + stub audit + fake session
factory) so the tests run without Postgres and Redis. ``respx`` is used
to assert the §14.2 invariant — the coordinator must not originate any
OpenRouter traffic; every probe hop runs through the injected probes
which are themselves stubbed.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
import respx

from core.agents.boot_schemas import BootPlan, SeedCompany
from core.agents.config import AgentBudgets, AgentConfig
from core.agents.coordinator import (
    AgentDisabledError,
    Coordinator,
    TickReport,
)
from core.agents.scheduler import PriorityScheduler
from core.agents.tasks import Task, TaskKind

# --------------------------------------------------------------------------- #
# Fixtures & stubs.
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


class _NullSession:
    """No-op async session stand-in for tests that never touch SQL."""

    async def __aenter__(self) -> _NullSession:
        return self

    async def __aexit__(self, *args: object) -> None:
        return None

    async def commit(self) -> None:
        return None

    async def flush(self) -> None:
        return None


def _session_factory() -> _NullSession:
    """Factory returning a new :class:`_NullSession` per call."""
    return _NullSession()


def _make_coord(
    *,
    enabled: bool = True,
    budgets: AgentBudgets | None = None,
    scheduler: PriorityScheduler | None = None,
    audit: _AuditSpy | None = None,
) -> tuple[Coordinator, _AuditSpy, PriorityScheduler]:
    """Build a :class:`Coordinator` with stub collaborators."""
    cfg = AgentConfig(enabled=enabled, budgets=budgets or AgentBudgets())
    sched = scheduler or PriorityScheduler(config=cfg)
    spy = audit or _AuditSpy()
    coord = Coordinator(
        config=cfg,
        backend=object(),  # type: ignore[arg-type] — dispatch never calls backend
        state=object(),  # type: ignore[arg-type]
        scheduler=sched,
        audit=spy,  # type: ignore[arg-type]
        session_factory=_session_factory,
    )
    return coord, spy, sched


def _verify_task(
    *,
    apply_url: str = "https://example.com/apply",
    priority: float = 1.0,
) -> Task:
    """Build a VERIFY_JOBPOSTING task with a stub URL. No LLM touched."""
    return Task(
        priority=priority,
        due_ts=datetime.now(tz=UTC),
        kind=TaskKind.VERIFY_JOBPOSTING,
        target_id=uuid4(),
        metadata={"apply_url": apply_url},
    )


# --------------------------------------------------------------------------- #
# Happy path.
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
@respx.mock
async def test_run_one_tick_three_tasks() -> None:
    """Three verify tasks → 3 task_completed + 1 tick_start + 1 tick_end."""
    # Verify dispatch does a plain GET — mock it so the test is hermetic.
    respx.get("https://example.com/apply").mock(
        return_value=httpx.Response(200, text="still hiring"),
    )
    coord, spy, sched = _make_coord()
    for _ in range(3):
        sched.push(_verify_task())

    report = await coord.run_one_tick()

    assert report.tasks_completed == 3
    events = [e["event"] for e in spy.events]
    assert events.count("tick_start") == 1
    assert events.count("tick_end") == 1
    assert events.count("task_completed") == 3
    assert report.stopped_reason == "normal"


@pytest.mark.asyncio
async def test_fire_query_new_postings_counted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Regression: ``_tally_outcome`` must fold ``fire_query.new`` counts.

    Without the fold, ``TickReport.new_postings`` stays at 0 even when
    the LinkedIn fan-out inserts rows, which silently breaks the §13.2
    diminishing-returns detector in ``run_session``.
    """

    async def _stub_dispatch(
        coord: Coordinator,
        task: Task,
    ) -> dict[str, Any]:
        """Return the canonical fire_query outcome shape."""
        del coord, task
        return {
            "outcome": "ok",
            "kind": "fire_query",
            "new": 7,
            "dup": 3,
            "channel": "linkedin",
        }

    monkeypatch.setattr(
        "core.agents.coordinator.dispatch_task",
        _stub_dispatch,
    )
    coord, _spy, sched = _make_coord()
    sched.push(
        Task(
            priority=5.0,
            due_ts=datetime.now(tz=UTC),
            kind=TaskKind.FIRE_QUERY,
            target_id=uuid4(),
            metadata={"text": "AI Engineer", "channel": "linkedin"},
        ),
    )

    report = await coord.run_one_tick()

    assert report.tasks_completed == 1
    assert report.new_postings == 7


# --------------------------------------------------------------------------- #
# Budget exhaustion.
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
@respx.mock
async def test_budget_exhaustion_mid_tick() -> None:
    """Zero-token budget → tick exits with ``stopped_reason='budget_tokens'``."""
    # Any outbound OpenRouter traffic would fail here — intentionally
    # left unmocked so a spurious LLM call blows up.
    budgets = AgentBudgets(
        tick_token_ceiling=0,
        tick_http_ceiling=10,
        tick_wall_seconds=5,
    )
    coord, spy, sched = _make_coord(budgets=budgets)
    for _ in range(3):
        sched.push(_verify_task())

    report = await coord.run_one_tick()

    # Zero tokens → we stop before dispatching any task; the pre-pop
    # gate fires on the first iteration.
    assert report.tasks_completed == 0
    assert report.stopped_reason == "budget_tokens"
    assert any(e["event"] == "tick_end" for e in spy.events)


# --------------------------------------------------------------------------- #
# Stop event.
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
@respx.mock
async def test_stop_during_tick() -> None:
    """``stop()`` mid-tick exits the loop with ``stopped_reason='stop_called'``."""
    respx.get("https://example.com/apply").mock(
        return_value=httpx.Response(200, text=""),
    )
    coord, spy, sched = _make_coord()
    sched.push(_verify_task())
    sched.push(_verify_task())

    # Set stop *before* the tick — the first pre-pop check exits.
    await coord.stop()
    report = await coord.run_one_tick()
    assert report.stopped_reason == "stop_called"
    assert report.tasks_completed == 0
    assert any(e["event"] == "tick_end" for e in spy.events)


# --------------------------------------------------------------------------- #
# Agent disabled.
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_agent_disabled_raises() -> None:
    """``[agent].enabled=false`` → every ``run_*`` raises."""
    coord, _spy, _sched = _make_coord(enabled=False)
    with pytest.raises(AgentDisabledError):
        await coord.run_daemon()
    with pytest.raises(AgentDisabledError):
        await coord.run_session()
    with pytest.raises(AgentDisabledError):
        await coord.boot()


# --------------------------------------------------------------------------- #
# §14.2 invariant — zero LLM traffic during non-LLM dispatch.
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
@respx.mock
async def test_zero_llm_in_dispatch_of_non_llm_tasks() -> None:
    """VERIFY_JOBPOSTING dispatch must never hit openrouter.ai."""
    openrouter = respx.post(
        "https://openrouter.ai/api/v1/chat/completions",
    ).mock(return_value=httpx.Response(200, json={"choices": []}))
    respx.get("https://example.com/apply").mock(
        return_value=httpx.Response(200, text="still hiring"),
    )
    coord, _spy, sched = _make_coord()
    for _ in range(4):
        sched.push(_verify_task())

    await coord.run_one_tick()
    assert openrouter.call_count == 0


# --------------------------------------------------------------------------- #
# boot() wires the scheduler from a seeded plan.
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_boot_seeds_scheduler_from_plan(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``boot()`` calls the A-07 probe once and seeds the scheduler."""
    cfg = AgentConfig(enabled=True)
    sched = PriorityScheduler(config=cfg)
    spy = _AuditSpy()
    plan = BootPlan(
        seed_companies=[SeedCompany(domain="foo.com", reason="test")],
        seed_queries=[],
        signal_channels=[],
        expansion_rules=[],
        negative_filters=[],
    )
    probe_stub = AsyncMock(return_value=plan)
    coord = Coordinator(
        config=cfg,
        backend=object(),  # type: ignore[arg-type]
        state=object(),  # type: ignore[arg-type]
        scheduler=sched,
        audit=spy,  # type: ignore[arg-type]
        session_factory=_session_factory,
    )
    monkeypatch.setattr(coord, "_boot_probe", probe_stub)

    await coord.boot()

    probe_stub.assert_called_once()
    assert len(sched) >= 1
    assert any(e["event"] == "boot_complete" for e in spy.events)


# --------------------------------------------------------------------------- #
# run_daemon cadence + stop.
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
@respx.mock
async def test_run_daemon_stops_cleanly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Daemon loop respects stop() and writes tick rows each iteration."""
    cfg = AgentConfig(enabled=True, tick_interval_seconds=0)
    sched = PriorityScheduler(config=cfg)
    spy = _AuditSpy()
    plan = BootPlan(
        seed_companies=[],
        seed_queries=[],
        signal_channels=[],
        expansion_rules=[],
        negative_filters=[],
    )
    probe_stub = AsyncMock(return_value=plan)
    coord = Coordinator(
        config=cfg,
        backend=object(),  # type: ignore[arg-type]
        state=object(),  # type: ignore[arg-type]
        scheduler=sched,
        audit=spy,  # type: ignore[arg-type]
        session_factory=_session_factory,
    )
    monkeypatch.setattr(coord, "_boot_probe", probe_stub)

    async def _stop_after_delay() -> None:
        await asyncio.sleep(0.05)
        await coord.stop()

    await asyncio.gather(coord.run_daemon(), _stop_after_delay())
    tick_ends = [e for e in spy.events if e["event"] == "tick_end"]
    assert len(tick_ends) >= 1


# --------------------------------------------------------------------------- #
# TickReport aliases used by A-03 consumers.
# --------------------------------------------------------------------------- #


def test_tick_report_legacy_aliases() -> None:
    """``tasks_run`` mirrors ``tasks_completed``; ``budget_hit`` exposes budget."""
    now = datetime.now(tz=UTC)
    r = TickReport(
        tick_id=uuid4(),
        started_at=now,
        ended_at=now,
        tasks_completed=5,
        stopped_reason="budget_tokens",
    )
    assert r.tasks_run == 5
    assert r.budget_hit == "budget_tokens"


def test_tick_report_budget_hit_none_when_normal() -> None:
    """``budget_hit`` is ``None`` for non-budget stop reasons."""
    now = datetime.now(tz=UTC)
    r = TickReport(
        tick_id=uuid4(),
        started_at=now,
        ended_at=now,
        tasks_completed=1,
        stopped_reason="normal",
    )
    assert r.budget_hit is None
