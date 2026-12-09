"""MT-574: 1-min liveness heartbeat for the maintenance scheduler.

The admin "Maintenance Flows" panel reads ``maintenance_runs`` row
counts in the last hour to render the per-job traffic-light. Pre-fix
the table could go silent for hours while the ``api-worker`` process
was wedged or every periodic job had paused (e.g. ``cap_recycler``
skipped because ``redis_client is None``, ``health_snapshot`` paused
because the MT-14 module returned ``captured=False`` silently). The
panel rendered "no recent rows" but could not distinguish that from
"the process is alive and the jobs ran cleanly with no rows touched".

This job writes one trivial row per minute so the panel always has a
definite ``process is alive`` signal. The body is intentionally a
no-op — the row insert itself IS the signal.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession


@dataclass(slots=True)
class HeartbeatStats:
    """Result of a single :func:`run_scheduler_heartbeat` pass.

    Returned with ``rows_touched=0`` because the heartbeat itself does
    not mutate any business state — the ``maintenance_runs`` row that
    wraps this call IS the signal the dashboard reads.
    """

    rows_touched: int = 0


async def run_scheduler_heartbeat(
    session: AsyncSession,
) -> HeartbeatStats:
    """Return a ``HeartbeatStats`` so the wrapper writes a maintenance row.

    Args:
        session: Active :class:`AsyncSession`. Unused — the wrapper's
            ``maintenance_runs`` row write is the only side-effect we
            need for liveness detection.

    Returns:
        :class:`HeartbeatStats` with ``rows_touched=0``.
    """
    return HeartbeatStats()


__all__ = ("HeartbeatStats", "run_scheduler_heartbeat")
