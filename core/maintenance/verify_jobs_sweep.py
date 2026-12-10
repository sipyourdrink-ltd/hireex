"""MT-802 — periodic adapter for the URL-verification flow.

``flows.verify_jobs.verify_jobs`` re-checks open postings and archives
rows whose URL is gone. This adapter is the ``verify_jobs_sweep`` entry
of the periodic table (:mod:`core.discovery.periodic`), every 6 hours.

Why a thin adapter and not a direct call:
  * The periodic runner hands every job its lease session
    (``spec.execute(session)``). ``verify_jobs`` accepts
    ``(batch_size, max_concurrent, dry_run, sources)`` instead and opens
    its own short-lived session per row update, because the HTTP fan-out
    runs concurrently and one long transaction across hundreds of probes
    would be wrong.
  * The lease session is used for one read only: the set of sources the
    sweep may contact (:func:`core.sources.registry.instance_enabled_sources`
    — shipped sources that at least one active user turned on). It is
    held for the rest of the body so the advisory lease covers the run.

Outbound requests follow the ingest path's source guards (compliance C-1):
honest ``HireEx/<version>`` User-Agent, robots.txt per origin, and a
403 / 429 / robots.txt refusal marks the source unavailable for the rest
of the run with no retry. With every source off (the install default) the
sweep makes no request. No model provider and no Tavily is called.

Returns a ``VerifyJobsSweepStats`` whose ``rows_touched`` attribute is
the count of rows the runner records in ``maintenance_runs``
(``verified + closed_404 + closed_content`` — ``errors``, refusals and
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
    import httpx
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
            runner records this in ``maintenance_runs.rows_touched``
            so the operator panel reports real progress per tick.
        sources: Sources the pass was allowed to contact.
        unavailable_sources: Sources that refused (403 / 429 / robots.txt)
            during the pass.
    """

    rows_touched: int = 0
    sources: tuple[str, ...] = ()
    unavailable_sources: tuple[str, ...] = ()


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
    transport: httpx.AsyncBaseTransport | None = None,
) -> VerifyJobsSweepStats:
    """Run one URL-verification cycle under the periodic lease.

    Args:
        session: The lease session; read once for the enabled sources and
            held so the advisory lease covers the run.
        batch_size: Rows considered per cycle (default 200, matches the
            MT-802 recommendation).
        max_concurrent: Concurrent HTTP probes (default 8, matches the
            flow's own default).
        transport: Optional ``httpx`` transport (tests).

    Returns:
        :class:`VerifyJobsSweepStats` with the count of rows whose
        ``is_archived`` or ``last_verified_ts`` was mutated.
    """
    if _is_disabled_in_test_env():
        log.info("verify_jobs_sweep.skip reason=disabled_in_env")
        return VerifyJobsSweepStats(rows_touched=0)

    from core.sources.registry import instance_enabled_sources

    sources = await instance_enabled_sources(session)
    if not sources:
        log.info("verify_jobs_sweep.skip reason=no_enabled_source")
        return VerifyJobsSweepStats(rows_touched=0)

    # Defer the import so test collection stays cheap and the flow's
    # httpx dependency only loads on the first real tick.
    from flows.verify_jobs import verify_jobs

    stats = await verify_jobs(
        batch_size=batch_size,
        max_concurrent=max_concurrent,
        dry_run=False,
        sources=sources,
        transport=transport,
    )
    rows_touched = (
        int(stats.get("verified", 0))
        + int(stats.get("closed_404", 0))
        + int(stats.get("closed_content", 0))
    )
    unavailable = tuple(stats.get("unavailable_sources", ()))
    log.info(
        "verify_jobs_sweep.ok checked=%d verified=%d closed_404=%d "
        "closed_content=%d errors=%d source_unavailable=%d sources=%s "
        "unavailable=%s wall_ms=%d",
        int(stats.get("checked", 0)),
        int(stats.get("verified", 0)),
        int(stats.get("closed_404", 0)),
        int(stats.get("closed_content", 0)),
        int(stats.get("errors", 0)),
        int(stats.get("source_unavailable", 0)),
        ",".join(sources),
        ",".join(unavailable) or "-",
        int(stats.get("wall_ms", 0)),
    )
    return VerifyJobsSweepStats(
        rows_touched=rows_touched,
        sources=tuple(sources),
        unavailable_sources=unavailable,
    )


__all__ = (
    "VerifyJobsSweepStats",
    "run_verify_jobs_sweep",
)
