"""MT-574: scheduler emits a 1-min liveness heartbeat to ``maintenance_runs``.

Pre-fix the table could go silent for hours when the api-worker process
was wedged or every periodic job had paused (e.g. cap_recycler skipped
because redis_client is None, health_snapshot paused because the MT-14
module returned captured=False silently). The admin "Maintenance Flows"
panel could not distinguish that from "the process is alive and the
jobs ran cleanly with no rows touched".
"""

from __future__ import annotations

import pytest

from core.maintenance.scheduler_heartbeat import (
    HeartbeatStats,
    run_scheduler_heartbeat,
)


@pytest.mark.asyncio
async def test_run_scheduler_heartbeat_returns_zero_rows() -> None:
    """The heartbeat body is a no-op; the row write itself is the signal."""
    stats = await run_scheduler_heartbeat(session=None)  # type: ignore[arg-type]
    assert isinstance(stats, HeartbeatStats)
    assert stats.rows_touched == 0
