"""MT-802 — ``verify_jobs_sweep`` registration in the maintenance scheduler.

Pre-MT-802 ``flows.verify_jobs.verify_jobs`` was implemented but never
wired into ``core/maintenance/scheduler.py::_register_jobs``, so prod
had 6,590 listings and 0 verified rows. This test asserts the spec is
registered, runs every 6 hours, has the correct misfire grace, and is
idempotent on app restart (``id=spec.name`` + ``replace_existing=True``).
"""

from __future__ import annotations

import os
from typing import Any
from unittest.mock import MagicMock

import pytest


def test_verify_jobs_sweep_is_in_job_specs() -> None:
    """The scheduler advertises ``verify_jobs_sweep`` in its spec tuple."""
    from core.maintenance.scheduler import _job_specs

    specs = {s.name: s for s in _job_specs()}
    assert "verify_jobs_sweep" in specs, (
        "MT-802: verify_jobs_sweep must be wired into _job_specs()"
    )


def test_verify_jobs_sweep_runs_every_6_hours() -> None:
    """Cron landing matches the MT-802 ticket recommendation."""
    from core.maintenance.scheduler import _job_specs

    spec = next(s for s in _job_specs() if s.name == "verify_jobs_sweep")
    # ``hour="*/6"`` is the canonical "every 6 hours" cron form;
    # ``minute="5"`` keeps the sweep clear of the :00 hourly chain.
    assert spec.hour == "*/6", (
        f"MT-802: verify_jobs_sweep hour='*/6' expected, got {spec.hour!r}"
    )
    assert spec.minute == "5"
    # An IntervalTrigger-based job would carry a ``minute_interval``;
    # this is a CronTrigger job so the field MUST stay None.
    assert spec.minute_interval is None


def test_verify_jobs_sweep_registered_with_replace_existing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every ``add_job`` call uses ``id=spec.name`` and ``replace_existing=True``.

    Idempotency-on-restart guarantee: the api-worker can boot, crash,
    and re-boot inside the same Postgres without ever holding two
    parallel verify_jobs_sweep schedules. APScheduler keys jobs by
    ``id``; ``replace_existing=True`` flips an existing ``id`` rather
    than appending a duplicate.
    """
    pytest.importorskip("apscheduler")

    captured: list[dict[str, Any]] = []

    class _FakeScheduler:
        def add_job(self, *_args: Any, **kwargs: Any) -> None:
            captured.append(kwargs)

        def start(self) -> None:
            return None

        def get_jobs(self) -> list[Any]:
            return [MagicMock() for _ in captured]

    import apscheduler.schedulers.asyncio as aps_async

    monkeypatch.setattr(
        aps_async,
        "AsyncIOScheduler",
        lambda **_: _FakeScheduler(),
    )

    import core.maintenance.scheduler as sched_mod

    monkeypatch.setattr(
        sched_mod,
        "_build_trigger",
        lambda _spec: MagicMock(),
    )
    sched_mod.start_scheduler(
        session_factory=MagicMock(),
        redis_client=MagicMock(),
    )

    by_id = {kw.get("id"): kw for kw in captured}
    assert "verify_jobs_sweep" in by_id, (
        "verify_jobs_sweep was not registered at start_scheduler time"
    )
    sweep_kwargs = by_id["verify_jobs_sweep"]
    # Idempotency invariants — same job id can be re-registered without
    # APScheduler refusing or duplicating.
    assert sweep_kwargs.get("replace_existing") is True
    assert sweep_kwargs.get("max_instances") == 1
    assert sweep_kwargs.get("coalesce") is True
    # Misfire grace mirrors the rest of the maintenance jobs (MT-158).
    assert sweep_kwargs.get("misfire_grace_time") == 900


@pytest.mark.asyncio
async def test_verify_jobs_sweep_skips_in_pytest_env() -> None:
    """``run_verify_jobs_sweep`` no-ops while ``PYTEST_CURRENT_TEST`` is set.

    The pytest runner sets ``PYTEST_CURRENT_TEST`` automatically; the
    sweep adapter checks it and short-circuits so test runs never fan
    out HEAD/GET probes against real ATS hosts.
    """
    from core.maintenance.verify_jobs_sweep import (
        VerifyJobsSweepStats,
        run_verify_jobs_sweep,
    )

    # ``PYTEST_CURRENT_TEST`` is set by pytest itself.
    assert os.getenv("PYTEST_CURRENT_TEST") is not None
    stats = await run_verify_jobs_sweep(session=MagicMock())
    assert isinstance(stats, VerifyJobsSweepStats)
    assert stats.rows_touched == 0


@pytest.mark.asyncio
async def test_verify_jobs_sweep_disabled_via_env_kill_switch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``HIREEX_VERIFY_JOBS_SWEEP_ENABLED=false`` disables the sweep at runtime.

    The kill-switch is independent of the pytest gate so an operator
    can pause the sweep during a maintenance window without restarting
    the api-worker. We exercise it by clearing ``PYTEST_CURRENT_TEST``
    so the production gate is the sole one in play.
    """
    from core.maintenance.verify_jobs_sweep import (
        run_verify_jobs_sweep,
    )

    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.setenv("HIREEX_VERIFY_JOBS_SWEEP_ENABLED", "false")
    stats = await run_verify_jobs_sweep(session=MagicMock())
    assert stats.rows_touched == 0
