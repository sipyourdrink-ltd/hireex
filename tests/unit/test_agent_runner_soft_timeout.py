"""MT-573: ``_drive_coordinator_with_cancel`` enforces a soft wall-clock cap.

Pre-fix a wedged paid tick (slow LLM 5xx loop, hung httpx call,
coordinator stuck inside a single tick) blocked the only paid worker
for up to 4 hours — every other paid user's tick sat queued behind it.

The soft cap fires after ``_TICK_SOFT_TIMEOUT_SECONDS``: ``coord.stop()``
is called and the function returns ``"failed"`` so the worker frees up
while ops gets a structured ``agent.tick.wall_clock_breach`` warning
before the hard RQ ``job_timeout`` reaps the whole job.
"""

from __future__ import annotations

import asyncio
import logging

import pytest

from core.runners import agent_runner


class _WedgedCoord:
    """Coordinator stub whose ``run_one_tick`` never returns."""

    def __init__(self) -> None:
        self.stop_called = 0

    async def run_one_tick(self) -> None:
        # Sleep forever — simulates a hung LLM 5xx loop.
        await asyncio.sleep(86_400)

    async def stop(self) -> None:
        self.stop_called += 1


@pytest.mark.asyncio
async def test_one_shot_breach_returns_failed_and_calls_stop(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A wedged single-shot tick stops + returns failed within the soft cap."""
    monkeypatch.setattr(
        agent_runner,
        "_TICK_SOFT_TIMEOUT_SECONDS",
        0.05,
    )
    coord = _WedgedCoord()
    caplog.set_level(logging.WARNING, logger="core.runners.agent_runner")

    rc = await agent_runner._drive_coordinator_with_cancel(
        coord,
        lambda: False,
        daemon=False,
    )

    assert rc == "failed"
    assert coord.stop_called == 1
    assert any("wall_clock_breach" in r.message for r in caplog.records)


@pytest.mark.asyncio
async def test_daemon_breach_returns_failed_and_logs_warning(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The daemon path also enforces the soft cap and emits the breach log."""
    monkeypatch.setattr(
        agent_runner,
        "_TICK_SOFT_TIMEOUT_SECONDS",
        0.05,
    )
    monkeypatch.setattr(
        agent_runner,
        "_TICK_BREACH_WARN_SECONDS",
        0.0,
    )
    monkeypatch.setattr(
        agent_runner,
        "_CANCEL_POLL_SECONDS",
        1.0,
    )
    coord = _WedgedCoord()
    caplog.set_level(logging.WARNING, logger="core.runners.agent_runner")

    # Cap test wall-clock at 2s via outer wait_for so a regression in
    # the cap logic does not hang CI. The internal soft timeout is
    # 0.05s and the inner-tick wait_for clamps to ``max(1.0, ...)``,
    # so a wedged tick is bounded at ~1s on the daemon path.
    rc = await asyncio.wait_for(
        agent_runner._drive_coordinator_with_cancel(
            coord,
            lambda: False,
            daemon=True,
        ),
        timeout=3.0,
    )

    assert rc == "failed"
    assert coord.stop_called >= 1
    assert any("wall_clock_breach" in r.message for r in caplog.records)


class _FastCoord:
    """Coordinator stub whose ``run_one_tick`` returns immediately."""

    def __init__(self) -> None:
        self.tick_calls = 0
        self.stop_called = 0

    async def run_one_tick(self) -> None:
        self.tick_calls += 1

    async def stop(self) -> None:
        self.stop_called += 1


@pytest.mark.asyncio
async def test_one_shot_within_cap_succeeds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A fast tick under the cap returns ``"succeeded"`` without stop()."""
    monkeypatch.setattr(
        agent_runner,
        "_TICK_SOFT_TIMEOUT_SECONDS",
        1.0,
    )
    coord = _FastCoord()
    rc = await agent_runner._drive_coordinator_with_cancel(
        coord,
        lambda: False,
        daemon=False,
    )
    assert rc == "succeeded"
    assert coord.stop_called == 0
