"""Integration test — real ``TickBudget`` + real ``PriorityScheduler``.

Blueprint §3.3 backpressure scenario: FIRE_QUERY tasks exhaust the
token ceiling, the budget pauses the kind, subsequent ``pop()`` calls
skip paused tasks and surface a different kind (or return ``None``).

Runs without Redis — the budget's token-bucket is unused because each
token charge is a pure in-memory counter mutation.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest

from core.agents.budgets import make_tick_budget
from core.agents.config import AgentBudgets, AgentConfig
from core.agents.scheduler import PriorityScheduler
from core.agents.tasks import Task, TaskKind

pytestmark = pytest.mark.asyncio


async def test_fire_query_ceiling_pauses_kind_and_surfaces_poll_ats() -> None:
    """Five FIRE_QUERY tasks x 1000 tokens on a 3000-token budget.

    Expected:

    * three charges succeed,
    * the fourth charge fails and pauses FIRE_QUERY,
    * the next ``pop()`` returns a POLL_ATS task (or None if the heap
      holds nothing else).
    """
    cfg = AgentConfig()
    scheduler = PriorityScheduler(config=cfg)

    budget_cfg = AgentBudgets(tick_token_ceiling=3000)
    budget = make_tick_budget("daemon", budget_cfg)
    scheduler.bind_budget(budget)

    now = datetime.now(tz=UTC)
    # Five FIRE_QUERY tasks — priority 5.0 each so they outrank POLL_ATS.
    for _ in range(5):
        scheduler.push(
            Task(
                priority=5.0,
                due_ts=now,
                kind=TaskKind.FIRE_QUERY,
                target_id=uuid4(),
            ),
        )
    # One lower-priority POLL_ATS — will surface after FIRE_QUERY pauses.
    scheduler.push(
        Task(
            priority=1.0,
            due_ts=now,
            kind=TaskKind.POLL_ATS,
            target_id=uuid4(),
        ),
    )

    dispatched: list[Task] = []
    # Simulate three successful FIRE_QUERY charges (1000 tokens each).
    for _ in range(3):
        head = scheduler.pop()
        assert head is not None
        assert head.kind == TaskKind.FIRE_QUERY
        assert await budget.charge_tokens(1000, kind=head.kind) is True
        dispatched.append(head)

    # Fourth charge exceeds the ceiling → FIRE_QUERY paused.
    next_task = scheduler.pop()
    assert next_task is not None
    assert next_task.kind == TaskKind.FIRE_QUERY
    ok = await budget.charge_tokens(1000, kind=next_task.kind)
    assert ok is False
    assert TaskKind.FIRE_QUERY in budget.paused_kinds
    # Task stays out; caller pushes it back for the next tick.
    scheduler.push(next_task)

    # Pop now skips FIRE_QUERY and returns the POLL_ATS (budget is
    # still above the POLL_ATS default token cost since no tokens were
    # charged for the paused attempt).
    surfaced = scheduler.pop()
    assert surfaced is not None
    assert surfaced.kind == TaskKind.POLL_ATS


async def test_tick_reset_reinstates_paused_fire_query() -> None:
    """A fresh tick (``tick_reset``) lets the paused kind dispatch again."""
    cfg = AgentConfig()
    scheduler = PriorityScheduler(config=cfg)

    budget = make_tick_budget("daemon", AgentBudgets(tick_token_ceiling=500))
    scheduler.bind_budget(budget)

    now = datetime.now(tz=UTC)
    scheduler.push(
        Task(
            priority=5.0,
            due_ts=now,
            kind=TaskKind.FIRE_QUERY,
            target_id=uuid4(),
        ),
    )

    head = scheduler.pop()
    assert head is not None
    # Over-charge — pauses the kind.
    ok = await budget.charge_tokens(1000, kind=head.kind)
    assert ok is False
    assert TaskKind.FIRE_QUERY in budget.paused_kinds

    # Push the rejected task back; pop skips it while paused.
    scheduler.push(head)
    assert scheduler.pop() is None

    # Tick boundary — reset the budget + heap.
    scheduler.tick_reset()
    assert budget.paused_kinds == set()
    # The token bucket is still drained for this tick; caller refreshes
    # the budget object in real use. For this test, force a fresh
    # budget to simulate the next-tick state.
    fresh_budget = make_tick_budget(
        "daemon",
        AgentBudgets(tick_token_ceiling=2000),
    )
    scheduler.bind_budget(fresh_budget)

    resumed = scheduler.pop()
    assert resumed is not None
    assert resumed.kind == TaskKind.FIRE_QUERY
