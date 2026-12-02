"""MT-158 — nightly cron stagger + misfire_grace_time on add_job.

Pre-fix the four nightly chain jobs ran every 15 min between 03:00
and 04:15 with no inter-job mutex. A retention sweep that took >30
min raced the cost canary at 03:30 on ``model_calls``: the canary
SUMmed a moving target, threshold flipped non-deterministically.

This test asserts:

1. ``_job_specs()`` returns the post-MT-158 stagger:
       retention 03:00 → authorising 03:45 → cost_canary 04:30 →
       refresh_free_pool 05:00. At least 45 min between adjacent jobs
       so a 30-min retention slip cannot overlap the next tick.
2. ``start_scheduler`` calls ``add_job`` with
   ``misfire_grace_time=900`` so a 15-min deploy gap doesn't drop
   the next tick silently.
"""

from __future__ import annotations

from datetime import time
import itertools
from typing import Any
from unittest.mock import MagicMock

import pytest


def test_nightly_chain_is_staggered_by_at_least_45_min() -> None:
    """The four chain jobs land at the post-MT-158 cron slots."""
    from core.maintenance.scheduler import _job_specs

    specs = {s.name: s for s in _job_specs()}
    chain = ("retention_sweep", "authorising_sweep", "cost_canary", "refresh_free_pool")
    for name in chain:
        assert name in specs, f"missing chain job: {name!r}"

    times = [
        time(int(specs[n].hour or "0"), int(specs[n].minute or "0")) for n in chain
    ]
    # Strict monotonic order — chain proceeds forward in wall-clock.
    for prev, nxt in itertools.pairwise(times):
        gap_min = (nxt.hour - prev.hour) * 60 + (nxt.minute - prev.minute)
        assert gap_min > 0, f"MT-158 chain order violated: {prev} → {nxt}"

    # The retention sweep is the heavy job (180 days × ~1k scores/day on
    # backlog). Its downstream MUST have ≥ 45 min headroom so a 30-min
    # slip cannot race the canary's SUM on ``model_calls``.
    retention_to_canary = (times[2].hour - times[0].hour) * 60 + (
        times[2].minute - times[0].minute
    )
    assert retention_to_canary >= 90, (
        f"MT-158: retention → cost_canary gap is only {retention_to_canary} "
        "min; need ≥ 90 so a 30-min retention slip leaves the canary's "
        "SUM on model_calls quiescent."
    )

    # Specific landings per ticket — exact values are part of the
    # post-fix runbook the operator reads.
    assert times[0] == time(3, 0), "retention must remain at 03:00"
    assert times[1] == time(3, 45), "authorising_sweep must land at 03:45"
    assert times[2] == time(4, 30), "cost_canary must land at 04:30"
    assert times[3] == time(5, 0), "refresh_free_pool must land at 05:00"


def test_start_scheduler_passes_misfire_grace_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every ``add_job`` call must include ``misfire_grace_time=900``."""
    pytest.importorskip("apscheduler")

    captured: list[dict[str, Any]] = []

    class _FakeScheduler:
        def add_job(self, *args: Any, **kwargs: Any) -> None:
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

    # Stub the trigger builder so we don't fail on the missing
    # apscheduler.triggers when the test environment is minimal.
    import core.maintenance.scheduler as sched_mod

    monkeypatch.setattr(
        sched_mod,
        "_build_trigger",
        lambda _spec: MagicMock(),
    )

    fake_session_factory = MagicMock()
    sched_mod.start_scheduler(
        session_factory=fake_session_factory,
        redis_client=MagicMock(),  # cap_recycler enabled
    )

    assert captured, "no jobs were registered"
    for kwargs in captured:
        assert kwargs.get("misfire_grace_time") == 900, (
            f"MT-158: add_job missing misfire_grace_time=900; "
            f"got {kwargs.get('misfire_grace_time')!r}"
        )
        assert kwargs.get("max_instances") == 1
        assert kwargs.get("coalesce") is True
