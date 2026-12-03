"""5-minute health-snapshot cron (MT-13 → MT-14).

Persists a fresh :class:`core.agents.health.HealthSnapshot` row to
``agent_health_snapshots`` so the operator dashboard and the
set-and-forget recovery flow (MT-14) can replay history without
re-querying every ``agent_*`` table.

Single-tenant in v1 (``user_id=None`` is the production default — see
the docstring on :func:`core.agents.health.capture_health_snapshot`).
The advisory-lock pattern lived in the removed scheduler glue
(``core.maintenance.scheduler``, not-available-in-this-version), so this
module is just the SQL caller.
"""

from __future__ import annotations

from dataclasses import dataclass
import logging
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

log = logging.getLogger(__name__)


@dataclass(slots=True)
class HealthSnapshotStats:
    """Result of a single :func:`run_health_snapshot` pass."""

    rows_touched: int = 0
    captured: bool = False


async def run_health_snapshot(
    session: AsyncSession,
) -> HealthSnapshotStats:
    """Capture a single fresh health snapshot.

    Defensive against a missing MT-14 module (the contract is the
    canonical path; if it disappears or hasn't shipped yet we log + no-op).
    """
    try:
        from core.agents.health import (
            capture_health_snapshot,
        )
    except Exception as exc:
        log.info(
            "maintenance.health_snapshot.skip reason=health_module_missing detail=%s",
            exc,
        )
        return HealthSnapshotStats(rows_touched=0, captured=False)

    try:
        await capture_health_snapshot(session)
    except Exception as exc:
        # Surfacing here would crash the scheduler tick; the
        # ``maintenance_runs`` row is what alerts operators.
        log.warning("maintenance.health_snapshot.failed err=%s", exc)
        raise

    log.info("maintenance.health_snapshot.captured")
    return HealthSnapshotStats(rows_touched=1, captured=True)


__all__ = ("HealthSnapshotStats", "run_health_snapshot")
