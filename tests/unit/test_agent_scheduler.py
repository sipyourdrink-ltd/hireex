"""Unit tests for the A-12 :class:`PriorityScheduler`.

Covers heap ordering, due_ts tie-break, paused-kind skip, priority
floor, recompute, seed-from-plan, the 8-kind round-trip, and the
§14.2 invariant that no LLM HTTP call is issued during push / pop /
recompute / seed.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import httpx
import respx

from core.agents.config import AgentConfig, AgentScheduler
from core.agents.scheduler import PriorityScheduler
from core.agents.tasks import Task, TaskKind

# --------------------------------------------------------------------------- #
# Local helpers.
# --------------------------------------------------------------------------- #


@dataclass(slots=True)
class _StubBudget:
    """Minimum surface the scheduler calls on the bound budget."""

    paused_kinds: set[TaskKind] = field(default_factory=set)

    def resume_all(self) -> None:
        """Clear ``paused_kinds``. Signature matches TickBudget."""
        self.paused_kinds.clear()


def _task(
    *,
    priority: float = 1.0,
    due_ts: datetime | None = None,
    kind: TaskKind = TaskKind.POLL_ATS,
    metadata: dict[str, Any] | None = None,
) -> Task:
    """Build a bare task for heap tests. Empty metadata skips rescoring."""
    return Task(
        priority=priority,
        due_ts=due_ts or datetime.now(tz=UTC),
        kind=kind,
        target_id=uuid4(),
        metadata=metadata or {},
    )


def _make_scheduler(**overrides: Any) -> PriorityScheduler:
    """Return a fresh scheduler with optional :class:`AgentScheduler` overrides."""
    cfg = AgentConfig(scheduler=AgentScheduler(**overrides))
    return PriorityScheduler(config=cfg)


# --------------------------------------------------------------------------- #
# Heap ordering + tie-break.
# --------------------------------------------------------------------------- #


def test_heap_pops_highest_priority_first() -> None:
    """push(1), push(5), push(3) → pop(5), pop(3), pop(1)."""
    sched = _make_scheduler()
    for pri in (1.0, 5.0, 3.0):
        sched.push(_task(priority=pri))

    popped = [sched.pop(), sched.pop(), sched.pop()]
    assert popped[0] is not None
    assert popped[0].priority == 5.0
    assert popped[1] is not None
    assert popped[1].priority == 3.0
    assert popped[2] is not None
    assert popped[2].priority == 1.0
    assert sched.pop() is None


def test_tie_break_prefers_earliest_due_ts() -> None:
    """Same priority → earliest ``due_ts`` pops first."""
    sched = _make_scheduler()
    now = datetime.now(tz=UTC)
    early = _task(priority=2.0, due_ts=now - timedelta(seconds=10))
    late = _task(priority=2.0, due_ts=now)
    sched.push(late)
    sched.push(early)

    first = sched.pop()
    assert first is early


# --------------------------------------------------------------------------- #
# Paused kinds + budget binding.
# --------------------------------------------------------------------------- #


def test_paused_kind_is_skipped() -> None:
    """Pausing FIRE_QUERY surfaces a POLL_ATS below it on the heap."""
    sched = _make_scheduler()
    budget = _StubBudget()
    sched.bind_budget(budget)

    # Five FIRE_QUERY tasks at priority 2.0 + one POLL_ATS at priority 1.0.
    for _ in range(5):
        sched.push(_task(priority=2.0, kind=TaskKind.FIRE_QUERY))
    sched.push(_task(priority=1.0, kind=TaskKind.POLL_ATS))

    budget.paused_kinds.add(TaskKind.FIRE_QUERY)
    popped = sched.pop()
    assert popped is not None
    assert popped.kind == TaskKind.POLL_ATS
    # Paused tasks stay on the heap.
    assert len(sched) == 5


def test_tick_reset_resumes_paused_kinds() -> None:
    """``tick_reset`` clears paused kinds via the bound budget."""
    sched = _make_scheduler()
    budget = _StubBudget(paused_kinds={TaskKind.FIRE_QUERY})
    sched.bind_budget(budget)
    sched.push(_task(priority=2.0, kind=TaskKind.FIRE_QUERY))

    # Paused: pop returns None (no other kind in the heap).
    assert sched.pop() is None
    assert len(sched) == 1

    sched.tick_reset()
    assert budget.paused_kinds == set()
    after = sched.pop()
    assert after is not None
    assert after.kind == TaskKind.FIRE_QUERY


# --------------------------------------------------------------------------- #
# Priority floor.
# --------------------------------------------------------------------------- #


def test_priority_floor_returns_none_when_all_below() -> None:
    """Every queued task below floor → pop returns None."""
    sched = _make_scheduler(priority_floor=10.0)
    sched.push(_task(priority=0.5))
    sched.push(_task(priority=1.0))
    assert sched.pop() is None
    # Heap keeps the tasks — they may clear the floor on a later tick.
    assert len(sched) == 2


# --------------------------------------------------------------------------- #
# recompute_priorities.
# --------------------------------------------------------------------------- #


def test_recompute_priorities_reflects_metadata_mutation() -> None:
    """Mutating a task's ``hiring_probability`` reshuffles the heap."""
    sched = _make_scheduler()
    a = _task(
        priority=0.0,
        kind=TaskKind.POLL_ATS,
        metadata={"hiring_probability": 0.2, "signal_strength": 0.5},
    )
    b = _task(
        priority=0.0,
        kind=TaskKind.POLL_ATS,
        metadata={"hiring_probability": 0.3, "signal_strength": 0.5},
    )
    sched.push(a)
    sched.push(b)

    # Currently ``b`` wins.
    assert sched.peek() is b

    # Promote ``a`` — simulate live state update from the coordinator.
    a.metadata["hiring_probability"] = 0.95
    sched.recompute_priorities(state=None, plan=None)
    assert sched.peek() is a


# --------------------------------------------------------------------------- #
# seed_from_plan.
# --------------------------------------------------------------------------- #


@dataclass(slots=True)
class _FakeSeedCompany:
    """Stand-in for :class:`SeedCompany` exposing only ``domain`` / ``reason``."""

    domain: str
    reason: str | None = None


@dataclass(slots=True)
class _FakeSeedQuery:
    """Stand-in for :class:`SeedQuery`."""

    text: str
    channel: str
    intent: str = "primary target"


@dataclass(slots=True)
class _FakeChannelSpec:
    """Stand-in for :class:`SignalChannelSpec`."""

    kind: str
    poll_freq: str = "weekly"
    filter: str | None = None


@dataclass(slots=True)
class _FakeBootPlan:
    """Stand-in for :class:`BootPlan` with the three scheduler-seeded buckets."""

    seed_companies: list[_FakeSeedCompany] = field(default_factory=list)
    seed_queries: list[_FakeSeedQuery] = field(default_factory=list)
    signal_channels: list[_FakeChannelSpec] = field(default_factory=list)


def test_seed_from_plan_produces_expected_task_counts() -> None:
    """Heap length == companies + queries + channels after seed."""
    plan = _FakeBootPlan(
        seed_companies=[
            _FakeSeedCompany(domain="foo.com"),
            _FakeSeedCompany(domain="bar.co"),
        ],
        seed_queries=[
            _FakeSeedQuery(text="AI engineer", channel="linkedin"),
            _FakeSeedQuery(text="ML engineer", channel="google"),
            _FakeSeedQuery(text="Applied Scientist", channel="greenhouse"),
        ],
        signal_channels=[
            _FakeChannelSpec(kind="yc_batch"),
            _FakeChannelSpec(kind="funding_rss"),
        ],
    )

    sched = _make_scheduler()
    sched.seed_from_plan(plan)
    assert len(sched) == 2 + 3 + 2


def test_seed_from_plan_emits_correct_kinds() -> None:
    """Companies → POLL_ATS; queries → FIRE_QUERY; channels → CRAWL_SIGNAL_CHANNEL."""
    plan = _FakeBootPlan(
        seed_companies=[_FakeSeedCompany(domain="foo.com")],
        seed_queries=[_FakeSeedQuery(text="AI engineer", channel="linkedin")],
        signal_channels=[_FakeChannelSpec(kind="yc_batch")],
    )
    sched = _make_scheduler()
    sched.seed_from_plan(plan)

    kinds_seen: set[TaskKind] = set()
    while len(sched) > 0:
        task = sched.pop_ignoring_pauses()
        if task is None:
            break
        kinds_seen.add(task.kind)

    assert kinds_seen == {
        TaskKind.POLL_ATS,
        TaskKind.FIRE_QUERY,
        TaskKind.CRAWL_SIGNAL_CHANNEL,
    }


def test_seed_from_plan_empty_plan_is_noop() -> None:
    """Empty plan leaves the heap untouched."""
    sched = _make_scheduler()
    sched.seed_from_plan(_FakeBootPlan())
    assert len(sched) == 0


def test_seed_from_plan_tasks_clear_priority_floor() -> None:
    """Regression: every seed task clears ``priority_floor`` on pop.

    Before the fix, seed FIRE_QUERY tasks (cost 5 * w_cost 1.5) landed
    below the 0.1 floor and the heap drained only the signal-channel
    tasks before :meth:`pop` returned ``None`` with reason
    ``priority_floor`` on the first tick.
    """
    plan = _FakeBootPlan(
        seed_companies=[_FakeSeedCompany(domain="foo.com")],
        seed_queries=[
            _FakeSeedQuery(text="AI engineer", channel="linkedin"),
            _FakeSeedQuery(text="ML engineer", channel="google"),
        ],
        signal_channels=[_FakeChannelSpec(kind="yc_batch")],
    )
    sched = _make_scheduler()
    sched.seed_from_plan(plan)

    floor = 0.1
    drained: list[TaskKind] = []
    while len(sched) > 0:
        task = sched.pop()
        if task is None:
            break
        assert task.priority > floor, (
            f"seed task {task.kind} below priority floor: {task.priority}"
        )
        drained.append(task.kind)

    # All four seed tasks should have popped.
    assert len(drained) == 4
    assert TaskKind.FIRE_QUERY in drained
    assert TaskKind.POLL_ATS in drained
    assert TaskKind.CRAWL_SIGNAL_CHANNEL in drained


# --------------------------------------------------------------------------- #
# §14.2 invariant — zero LLM traffic during scheduler operations.
# --------------------------------------------------------------------------- #


@respx.mock
def test_scheduler_issues_zero_llm_calls() -> None:
    """push / pop / recompute_priorities / seed_from_plan must not hit the LLM."""
    # Any outbound openrouter.ai call would be caught here.
    route = respx.post(
        "https://openrouter.ai/api/v1/chat/completions",
    ).mock(return_value=httpx.Response(200, json={"choices": []}))

    sched = _make_scheduler()

    plan = _FakeBootPlan(
        seed_companies=[_FakeSeedCompany(domain="foo.com")],
        seed_queries=[_FakeSeedQuery(text="Engineer", channel="linkedin")],
        signal_channels=[_FakeChannelSpec(kind="yc_batch")],
    )
    sched.seed_from_plan(plan)

    # Manual push + recompute + pop loop.
    sched.push(
        _task(
            priority=2.0,
            kind=TaskKind.VERIFY_JOBPOSTING,
            metadata={"hiring_probability": 0.7},
        ),
    )
    sched.recompute_priorities(state=None, plan=None)
    for _ in range(5):
        if sched.pop() is None:
            break

    assert route.call_count == 0
    assert not respx.calls, "scheduler made unexpected HTTP calls"


# --------------------------------------------------------------------------- #
# 8-kind round-trip.
# --------------------------------------------------------------------------- #


def test_all_eight_kinds_roundtrip_through_push_pop() -> None:
    """Every TaskKind enumerant survives a push/pop cycle."""
    sched = _make_scheduler()
    for kind in TaskKind:
        sched.push(_task(priority=5.0, kind=kind))

    seen: set[TaskKind] = set()
    while True:
        task = sched.pop()
        if task is None:
            break
        seen.add(task.kind)
    assert seen == set(TaskKind)


# --------------------------------------------------------------------------- #
# peek + length.
# --------------------------------------------------------------------------- #


def test_peek_does_not_mutate_heap() -> None:
    """``peek`` returns the head without removing it."""
    sched = _make_scheduler()
    sched.push(_task(priority=1.0))
    assert sched.peek() is not None
    assert len(sched) == 1


def test_len_reflects_pushes_and_pops() -> None:
    """``len(scheduler)`` increments on push, decrements on pop."""
    sched = _make_scheduler()
    assert len(sched) == 0
    sched.push(_task(priority=1.0))
    sched.push(_task(priority=2.0))
    assert len(sched) == 2
    sched.pop()
    assert len(sched) == 1
