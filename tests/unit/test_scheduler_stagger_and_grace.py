"""MT-158 — misfire_grace_time on add_job.

``start_scheduler`` calls ``add_job`` with ``misfire_grace_time=900``
so a 15-min deploy gap doesn't drop the next tick silently.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest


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
