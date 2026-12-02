"""MT-13 — APScheduler ticks all 5 maintenance jobs on a fast clock.

The production schedule uses cron triggers; this test replaces them
with sub-second ``IntervalTrigger`` instances so we can assert each
job fires multiple times in a few seconds without waiting for the
real wall clock.

Job bodies are stubbed to record their invocations in an in-memory
list — the body of each real job is exercised by the corresponding
unit test (``test_retention.py``, ``test_caps_recycler.py``, etc.).
This integration test owns the wiring contract: did APScheduler boot,
trigger all five jobs, and stop cleanly.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from typing import Any

import pytest

# APScheduler is in pyproject runtime deps as of MT-13; skip the test
# if it isn't installed (e.g. minimal local envs that haven't run
# ``uv sync`` yet).
apscheduler = pytest.importorskip("apscheduler")
pytest.importorskip("apscheduler.schedulers.asyncio")

from apscheduler.schedulers.asyncio import AsyncIOScheduler  # noqa: E402
from apscheduler.triggers.interval import IntervalTrigger  # noqa: E402

_JOB_NAMES: tuple[str, ...] = (
    "retention_sweep",
    "cap_recycler",
    "billing_reconcile",
    "monthly_credit_refill",
    "health_snapshot",
)


@pytest.fixture
def fired() -> Iterator[dict[str, int]]:
    """Yield a per-job invocation counter."""
    counter: dict[str, int] = dict.fromkeys(_JOB_NAMES, 0)
    return counter


async def test_four_jobs_fire_on_fast_clock(
    fired: dict[str, int],
) -> None:
    """All five jobs tick at least twice within ~2 s on a 200 ms interval."""
    sched = AsyncIOScheduler(timezone="UTC")

    def _make_job(name: str) -> Any:
        async def _job() -> None:
            fired[name] += 1

        return _job

    # 200 ms interval per job — we wait for ~2 s, expect ≥ 5 firings.
    for name in _JOB_NAMES:
        sched.add_job(
            _make_job(name),
            trigger=IntervalTrigger(seconds=0.2),
            id=name,
            replace_existing=True,
            coalesce=True,
            max_instances=1,
        )

    sched.start()
    try:
        await asyncio.sleep(2.0)
    finally:
        sched.shutdown(wait=True)

    # Every job ticked at least twice — accommodates jitter from the
    # event loop's first scheduling cycle.
    for name in _JOB_NAMES:
        assert fired[name] >= 2, (
            f"job {name!r} ticked only {fired[name]}x - expected >= 2"
        )
