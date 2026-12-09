"""Unit tests for ``api.supervisor``.

Keep the inner loop deterministic: we monkeypatch ``asyncio.sleep`` so the
supervisor tick is driven by the test, not wall-clock. Each assertion
exercises one branch:

- happy path: clean exit resets the fast-fail counter.
- fast-fail: non-zero rc in <10s bumps the counter + backoff.
- cancel: loop exits cleanly on ``asyncio.CancelledError``.

The production loop never terminates on its own; every test cancels the task.
"""

from __future__ import annotations

import asyncio
import logging

import pytest

from api import supervisor
from core import proc_manager
from core.proc_manager import ProcName, ProcStatus


class _FakeManager:
    """Minimal ProcManager stand-in sequenced by the test."""

    def __init__(self, script: list[tuple[str, int | None]]) -> None:
        # ``script`` is consumed round-robin per tick: (state, exit_code).
        # States cycle: idle -> running -> exited (or idle when the sup
        # decides to call start()). We track calls in ``self.starts``.
        self._script = list(script)
        self._idx = 0
        self.starts = 0

    def status(self, name: ProcName) -> ProcStatus:
        state, rc = self._script[self._idx % len(self._script)]
        self._idx += 1
        return ProcStatus(
            name="ingest",
            state=state,  # type: ignore[arg-type]
            pid=None,
            started_at=None,
            exit_code=rc,
            args=[],
        )

    def start(self, name: ProcName, args: list[str] | None = None) -> ProcStatus:
        self.starts += 1
        return self.status(name)


@pytest.fixture(autouse=True)
def _reset_manager() -> None:
    proc_manager.set_manager(None)


@pytest.fixture(autouse=True)
def _mute_cycle_audit(monkeypatch: pytest.MonkeyPatch) -> None:
    """MT-800 FIX B — neutralise ``maintenance_runs`` heart-beat writes.

    Without this fixture the unit tests trip the DB engine on every
    ``ingest-start`` because the supervisor now emits a ``cycle audit``
    INSERT. The contract is fail-silent on a missing table, but
    swallowing the INSERT here keeps unit-test logs clean.
    """

    async def _noop_open(_name: Any) -> int | None:
        return None

    async def _noop_close(_run_id: int, *, ok: bool) -> None:
        return None

    monkeypatch.setattr(supervisor, "_open_cycle_run", _noop_open)
    monkeypatch.setattr(supervisor, "_close_cycle_run", _noop_close)


@pytest.mark.asyncio
async def test_fast_fail_triggers_backoff(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """rc=1 in <10s must bump the consecutive-fast-fail counter."""
    # Script: status() returns exited with rc=1 twice in a row so the sup
    # sees an exit immediately, then a second one on re-entry.
    fake = _FakeManager([("exited", 1), ("exited", 1), ("exited", 1), ("exited", 1)])
    monkeypatch.setattr(supervisor, "get_manager", lambda: fake)
    # The pipeline is off by default (no auto LLM calls on a fresh install).
    monkeypatch.setenv("HIREEX_AUTO_PIPELINE", "1")

    sleep_calls: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleep_calls.append(seconds)
        # Kill the task after the first post-cycle sleep so the test
        # terminates — the backoff value is what we care about.
        if len(sleep_calls) >= 3:
            raise asyncio.CancelledError

    monkeypatch.setattr(supervisor.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(supervisor, "_FAST_FAIL_THRESHOLD_SECS", 10_000.0)
    caplog.set_level(logging.WARNING, logger="api.supervisor")

    with pytest.raises(asyncio.CancelledError):
        await supervisor._supervise("ingest")

    # The supervisor must log a "fast-fail" backoff warning.
    assert any("fast-fail" in rec.message for rec in caplog.records), caplog.records


@pytest.mark.asyncio
async def test_slow_fail_is_logged_and_alerts_after_n_consecutive(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """MT-571: rc=1 above the fast-fail threshold logs WARNING + alerts.

    Pre-fix an 11s rc=1 sat at INFO and reset the failure counter, so
    a flow that died silently every cycle never paged. Now every
    non-zero rc bumps a separate ``consecutive_failures`` counter and
    after N=3 consecutive non-zero cycles the supervisor writes a
    maintenance_runs row so the alert dispatcher fires.
    """
    fake = _FakeManager([("exited", 1)] * 12)
    monkeypatch.setattr(supervisor, "get_manager", lambda: fake)
    # The pipeline is off by default (no auto LLM calls on a fresh install).
    monkeypatch.setenv("HIREEX_AUTO_PIPELINE", "1")

    # Force every cycle into the slow-crash branch by setting the
    # threshold to a tiny value. monotonic() advances by ~0 in the test,
    # so any threshold above 0 still falls into the fast-fail branch;
    # set it to 0.0 so cycle_dur >= threshold lands as slow-fail.
    monkeypatch.setattr(supervisor, "_FAST_FAIL_THRESHOLD_SECS", 0.0)

    # Capture the alert helper call rather than touching the DB.
    alerted: list[dict[str, Any]] = []

    async def _spy(**kwargs: Any) -> None:
        alerted.append(kwargs)

    monkeypatch.setattr(supervisor, "_record_supervisor_alert", _spy)

    sleep_calls: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleep_calls.append(seconds)
        # Each cycle = 1 inner-poll sleep + 1 post-cycle sleep, plus a
        # leading stagger sleep. Run enough sleeps to cover ≥4 cycles
        # so we cross the 3-failure alert threshold and the 4th cycle
        # confirms no second alert is emitted.
        if len(sleep_calls) >= 12:
            raise asyncio.CancelledError

    monkeypatch.setattr(supervisor.asyncio, "sleep", fake_sleep)
    caplog.set_level(logging.WARNING, logger="api.supervisor")

    with pytest.raises(asyncio.CancelledError):
        await supervisor._supervise("ingest")

    # Slow-fail produces a WARNING with the counter for at least the
    # first 3 cycles (alert threshold). The exit log itself is also
    # WARNING now — both shapes are acceptable.
    slow_fail_records = [r for r in caplog.records if "slow-fail" in r.message]
    assert slow_fail_records, "slow-fail WARNING never emitted"

    # Exactly one alert per burst.
    assert len(alerted) == 1
    payload = alerted[0]
    assert payload["consecutive_failures"] >= 3
    assert payload["last_rc"] == 1


from typing import Any  # noqa: E402 — used by the test above


@pytest.mark.asyncio
async def test_interval_floor_enforced(monkeypatch: pytest.MonkeyPatch) -> None:
    """HIREEX_AUTO_*_INTERVAL below 30 is clamped."""
    monkeypatch.setenv("HIREEX_AUTO_INGEST_INTERVAL", "5")
    assert supervisor._interval_for("ingest") == 30


@pytest.mark.asyncio
async def test_is_enabled_matches_truthy(monkeypatch: pytest.MonkeyPatch) -> None:
    for val in ("1", "true", "yes", "on", "TRUE"):
        monkeypatch.setenv("HIREEX_AUTO_PIPELINE", val)
        assert supervisor.is_enabled() is True, val
    for val in ("", "0", "false", "no"):
        monkeypatch.setenv("HIREEX_AUTO_PIPELINE", val)
        assert supervisor.is_enabled() is False, val
