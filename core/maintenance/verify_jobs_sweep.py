"""MT-802 — scheduler adapter for the URL-verification flow.

Pre-MT-802 ``flows.verify_jobs.verify_jobs`` was implemented but never
wired into ``core/maintenance/scheduler.py``, so prod had 6,590 listings
and 0 verified rows. This adapter was the entry-point the scheduler's
``_register_jobs`` called every 6 hours; that scheduler is removed
(not-available-in-this-version).

Why a thin adapter and not a direct call:
  * ``with_advisory_lock`` in the removed ``core.maintenance.scheduler``
    resolved ``spec.body(session)`` for every job. ``flows.verify_jobs.verify_jobs``
    accepts ``(batch_size, max_concurrent, dry_run)`` instead — it owns
    its own ``get_session()`` calls inside the per-row helpers because
    the HTTP fan-out runs concurrently and a single session per row is
    correct.
  * The scheduler's session is taken solely so the advisory lock holds
    for the duration of the body. We accept the session, ignore it for
    the body, and let the flow open its own short-lived sessions.

Returns a ``VerifyJobsSweepStats`` whose ``rows_touched`` attribute is
the count of rows the scheduler should record in ``maintenance_runs``
(``verified + closed_404 + closed_content`` — ``errors`` and
``skipped_dry`` are not "touched" rows).

Test gate: when ``PYTEST_CURRENT_TEST`` is in the environment OR the env
override ``HIREEX_VERIFY_JOBS_SWEEP_ENABLED`` is set to a falsy value,
the body is a no-op. Default test config therefore never makes outbound
HEAD/GET calls.
"""

from __future__ import annotations

from dataclasses import dataclass
import logging
import os
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

log = logging.getLogger(__name__)


# MT-802 batch defaults — match the recommendation in the ticket: 200
# rows per cycle, 8 max-concurrent HTTP probes. The flow caps per-host
# QPS at 1 req/s already, so 8 concurrent is safe across most ATS hosts.
_DEFAULT_BATCH_SIZE: int = 200
_DEFAULT_MAX_CONCURRENT: int = 8

_ENABLED_ENV: str = "HIREEX_VERIFY_JOBS_SWEEP_ENABLED"


@dataclass(slots=True)
class VerifyJobsSweepStats:
    """Result of one :func:`run_verify_jobs_sweep` pass.

    Attributes:
        rows_touched: ``verified + closed_404 + closed_content``. The
            scheduler records this in ``maintenance_runs.rows_touched``
            so the operator panel reports real progress per tick.
    """

    rows_touched: int = 0


def _is_disabled_in_test_env() -> bool:
    """Return ``True`` when the sweep should no-op for the current process.

    Two gates:
      * ``PYTEST_CURRENT_TEST`` set by pytest itself — pytest test runs
        never make outbound network calls from the sweep.
      * ``HIREEX_VERIFY_JOBS_SWEEP_ENABLED`` env override — set to
        ``"false"`` / ``"0"`` to silently disable in any environment
        (e.g. a maintenance window where verification should pause).
    """
    if os.getenv("PYTEST_CURRENT_TEST"):
        return True
    raw = os.getenv(_ENABLED_ENV)
    if raw is None:
        return False
    return raw.strip().lower() in ("0", "false", "no", "off")


async def run_verify_jobs_sweep(
    session: AsyncSession,
    *,
    batch_size: int = _DEFAULT_BATCH_SIZE,
    max_concurrent: int = _DEFAULT_MAX_CONCURRENT,
) -> VerifyJobsSweepStats:
    """Run one URL-verification cycle under the maintenance scheduler.

    The scheduler's ``with_advisory_lock`` wrapper opens ``session`` and
    holds the advisory lock for the duration. The verification flow
    itself opens its own short-lived sessions for the per-row updates
    because the outer fan-out is HTTP-bound and we don't want one
    long-running transaction across hundreds of HEAD/GET probes.

    Args:
        session: Held by the caller for advisory-lock purposes only.
        batch_size: Rows considered per cycle (default 200, matches the
            MT-802 recommendation).
        max_concurrent: Concurrent HTTP probes (default 8, matches the
            flow's own default).

    Returns:
        :class:`VerifyJobsSweepStats` with the count of rows whose
        ``is_archived`` or ``last_verified_ts`` was mutated.
    """
    del session  # the flow owns its own sessions; we hold the lock only.

    if _is_disabled_in_test_env():
        log.info("verify_jobs_sweep.skip reason=disabled_in_env")
        return VerifyJobsSweepStats(rows_touched=0)

    # Defer the import so test collection stays cheap and the flow's
    # httpx dependency only loads on the first real tick.
    from flows.verify_jobs import verify_jobs

    stats = await verify_jobs(
        batch_size=batch_size,
        max_concurrent=max_concurrent,
        dry_run=False,
    )
    rows_touched = (
        int(stats.get("verified", 0))
        + int(stats.get("closed_404", 0))
        + int(stats.get("closed_content", 0))
    )
    log.info(
        "verify_jobs_sweep.ok checked=%d verified=%d closed_404=%d "
        "closed_content=%d errors=%d wall_ms=%d",
        int(stats.get("checked", 0)),
        int(stats.get("verified", 0)),
        int(stats.get("closed_404", 0)),
        int(stats.get("closed_content", 0)),
        int(stats.get("errors", 0)),
        int(stats.get("wall_ms", 0)),
    )
    return VerifyJobsSweepStats(rows_touched=rows_touched)


__all__ = (
    "VerifyJobsSweepStats",
    "run_verify_jobs_sweep",
)
