"""MT-954 — ``api.routes.admin.agent_monitor`` contract tests.

Pin the four-probe shape, zero-state on missing tables (fresh dev
boot must not 500), the runs/errors caps, that a late-stage probe
failure does not poison earlier successes, and the router prefix +
tags so the URL stays stable.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from api.routes.admin import agent_monitor as agent_monitor_module
from api.routes.admin.agent_monitor import (
    AgentMonitorResponse,
    _ERRORS_CAP,
    _RUNS_CAP,
    agent_monitor,
)


def _scalar(value: int) -> Any:
    out = MagicMock()
    out.scalar = MagicMock(return_value=value)
    out.mappings = MagicMock(return_value=MagicMock(first=lambda: None))
    return out


def _row(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "id": uuid4(),
        "user_id": uuid4(),
        "registry_name": "agent.run_user_tick",
        "status": "running",
        "created_at": datetime(2026, 4, 30, 12, 0, tzinfo=UTC),
        "started_at": datetime(2026, 4, 30, 12, 0, tzinfo=UTC),
        "finished_at": None,
        "exit_code": None,
        "cancel_signaled": False,
    }
    base.update(overrides)
    return base


def _rolling(total: int, failed: int) -> Any:
    out = MagicMock()
    out.mappings = MagicMock(
        return_value=MagicMock(first=lambda: {"total": total, "failed": failed})
    )
    return out


def _rows(rows: list[dict[str, Any]]) -> Any:
    out = MagicMock()
    out.mappings = MagicMock(return_value=iter(rows))
    return out


@pytest.mark.asyncio
async def test_happy_path_aggregates_all_four_probes() -> None:
    session = MagicMock()
    session.execute = AsyncMock(
        side_effect=[
            _scalar(7),
            _rolling(17, 2),
            _rows([_row(), _row(status="failed")]),
            _rows(
                [
                    {
                        "ts": datetime(2026, 4, 30, 11, 0, tzinfo=UTC),
                        "event": "tick_error",
                        "notes": "Tavily 503",
                    }
                ]
            ),
        ]
    )
    out = await agent_monitor(session=session)
    assert isinstance(out, AgentMonitorResponse)
    assert out.queue_depth == 7
    assert out.runs_total_24h == 17 and out.runs_failed_24h == 2
    assert len(out.last_50_runs) == 2
    assert out.last_50_runs[1].status == "failed"
    assert out.recent_errors[0].event == "tick_error"


@pytest.mark.asyncio
async def test_zero_state_when_every_probe_throws() -> None:
    session = MagicMock()
    session.execute = AsyncMock(side_effect=RuntimeError("relation missing"))
    out = await agent_monitor(session=session)
    assert (out.queue_depth, out.runs_total_24h, out.runs_failed_24h) == (0, 0, 0)
    assert out.last_50_runs == [] and out.recent_errors == []


@pytest.mark.asyncio
async def test_runs_and_errors_caps_pinned() -> None:
    session = MagicMock()
    session.execute = AsyncMock(
        side_effect=[_scalar(0), _rolling(0, 0), _rows([]), _rows([])]
    )
    await agent_monitor(session=session)
    assert session.execute.await_args_list[2].args[1] == {"limit": _RUNS_CAP}
    assert session.execute.await_args_list[3].args[1] == {"limit": _ERRORS_CAP}
    assert (_RUNS_CAP, _ERRORS_CAP) == (50, 25)


@pytest.mark.asyncio
async def test_late_probe_failure_does_not_blank_earlier_success() -> None:
    async def execute(stmt: Any, params: Any = None) -> Any:
        execute.calls += 1  # type: ignore[attr-defined]
        if execute.calls == 1:  # type: ignore[attr-defined]
            return _scalar(2)
        if execute.calls == 2:  # type: ignore[attr-defined]
            return _rolling(5, 0)
        if execute.calls == 3:  # type: ignore[attr-defined]
            return _rows([_row()])
        raise RuntimeError("audit chain unavailable")

    execute.calls = 0  # type: ignore[attr-defined]
    session = MagicMock()
    session.execute = execute
    out = await agent_monitor(session=session)
    assert out.queue_depth == 2 and out.runs_total_24h == 5
    assert len(out.last_50_runs) == 1 and out.recent_errors == []


def test_router_prefix_and_tags() -> None:
    assert agent_monitor_module.router.prefix == "/agent-monitor"
    assert "admin" in agent_monitor_module.router.tags
    assert "agent" in agent_monitor_module.router.tags
