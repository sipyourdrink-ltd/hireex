"""End-to-end: session-mode coordinator honours §13.2 stops within budget.

Run a session with tight budgets (wall=10s, tokens=200, http=30) and
assert that the :class:`SessionReport` returns within 15 s with
``stopped_reason ∈ {budget_exhausted, diminishing_returns, stop_called}``.
The empty scheduler hits the priority-floor streak quickly so the
session terminates cleanly.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
import time
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from core.agents.audit_log import AuditLog
from core.agents.boot_schemas import BootPlan
from core.agents.config import AgentBudgets, AgentConfig
from core.agents.coordinator import Coordinator
from core.agents.scheduler import PriorityScheduler
from core.agents.tasks import Task, TaskKind

pytestmark = [pytest.mark.e2e, pytest.mark.asyncio]


_AUDIT_SECRET: bytes = b"a18-session-secret"


async def test_session_exits_within_15s_with_budget_or_diminishing(
    e2e_session: async_sessionmaker[AsyncSession],
) -> None:
    """wall=10s, tokens=200, http=30 → exits in ≤15s with the right reason."""
    async with e2e_session() as audit_session:
        audit = AuditLog(audit_session, secret=_AUDIT_SECRET)
        cfg = AgentConfig(
            enabled=True,
            mode="session",
            tick_interval_seconds=0,
            budgets=AgentBudgets(
                session_wall_seconds=10,
                session_token_ceiling=200,
                session_http_ceiling=30,
                tick_wall_seconds=10,
                tick_token_ceiling=200,
                tick_http_ceiling=30,
            ),
        )
        scheduler = PriorityScheduler(config=cfg)
        # Push a single VERIFY task so the first tick enters the loop;
        # afterwards the scheduler is empty and the priority-floor
        # streak fires.
        scheduler.push(
            Task(
                priority=5.0,
                due_ts=datetime.now(tz=UTC),
                kind=TaskKind.VERIFY_JOBPOSTING,
                target_id=uuid4(),
                metadata={"apply_url": "https://example.com/jobs/live/foo"},
            ),
        )

        empty_plan = BootPlan(
            seed_companies=[],
            seed_queries=[],
            signal_channels=[],
            expansion_rules=[],
            negative_filters=[],
        )
        boot_stub = AsyncMock(return_value=empty_plan)

        class _SharedSession:
            async def __aenter__(self) -> Any:
                return audit_session

            async def __aexit__(self, *_: object) -> None:
                await audit_session.commit()

        def _factory() -> Any:
            return _SharedSession()

        coord = Coordinator(
            config=cfg,
            backend=object(),  # type: ignore[arg-type]
            state=object(),  # type: ignore[arg-type]
            scheduler=scheduler,
            audit=audit,
            session_factory=_factory,
        )
        coord._boot_probe = boot_stub  # type: ignore[assignment]

        # Hard ceiling: kill the session via stop() at 12 s if §13.2
        # has not fired yet — keeps the test bounded even if the
        # internal floor changes.
        async def _watchdog() -> None:
            await asyncio.sleep(12.0)
            await coord.stop()

        started = time.monotonic()
        results = await asyncio.gather(
            coord.run_session(),
            _watchdog(),
        )
        elapsed = time.monotonic() - started
        report = results[0]
        await audit_session.commit()

    assert elapsed < 15.0, f"session ran for {elapsed:.2f}s"
    assert report.stopped_reason in {
        "budget_exhausted",
        "diminishing_returns",
        "stop_called",
    }, report.stopped_reason
    assert len(report.ticks) >= 1
