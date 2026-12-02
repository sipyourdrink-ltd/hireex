"""Multi-source ingest orchestrator (MT-543).

``ingest_jobs`` is single-source by design. This wrapper enumerates the
sources enabled for ``user_id`` and dispatches each one concurrently so
a single failing provider can no longer dark the whole cycle. The
return shape stays a flat ``stats`` dict for backward compat with
existing supervisor / monitoring hooks; ``per_source`` carries the
expanded breakdown for ``/admin/monitoring``.

Why a wrapper, not a refactor of ``ingest_jobs``:
* The single-source flow has many existing callers (CLI, scripts,
  admin ad-hoc) that should keep working unchanged.
* ``IngestCheckpoint`` is per-source already (MT-256), so concurrent
  per-source dispatches don't collide on the resumable state.
* Concurrency cap of two keeps adapter-side rate limits sane — the
  legacy supervisor only ever ran one source at a time.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import Any

from core.sources import get_enabled_names
from flows.ingest import ingest_jobs

logger = logging.getLogger(__name__)


# Stat keys aggregated across sources. Anything not in this set lives on
# ``per_source`` only — keeps the top-level dict legible.
_SUMMABLE_KEYS = (
    "saved",
    "filtered",
    "failed",
    "skipped",
    "total_fetched",
    "redis_hits",
    "db_hits",
    "source_init_failed",
)


async def _ingest_one(
    *,
    source: str,
    query: str,
    location: str | None,
    limit: int,
    user_id: str | None,
    semaphore: asyncio.Semaphore,
    extra_kwargs: dict[str, Any],
) -> tuple[str, dict[str, Any]]:
    """Run ``ingest_jobs`` for one source under the wave semaphore.

    Returns ``(source, stats)``. Per-source exceptions are caught and
    converted to ``failed=1`` so the gather() never short-circuits the
    other sources.
    """
    async with semaphore:
        try:
            stats = await ingest_jobs(
                query=query,
                location=location,
                source=source,
                limit=limit,
                user_id=user_id,
                **extra_kwargs,
            )
            return source, dict(stats or {})
        except Exception as exc:
            logger.warning(
                "ingest_wave: source %s raised; isolating: %s",
                source,
                exc,
                extra={
                    "ingest_wave.source_failed": True,
                    "ingest_wave.source": source,
                },
            )
            return source, {
                "saved": 0,
                "filtered": 0,
                "failed": 1,
                "source_init_failed": 1,
                "error": str(exc),
            }


async def ingest_wave(
    query: str,
    location: str | None = None,
    *,
    sources: list[str] | None = None,
    limit: int = 25,
    concurrency: int = 2,
    user_id: str | None = None,
    **ingest_kwargs: Any,
) -> dict[str, Any]:
    """Fan-out ``ingest_jobs`` over every enabled source for ``user_id``.

    Args:
        query: Search query, threaded to every source unchanged.
        location: Optional location filter, threaded unchanged.
        sources: Override the set of sources. Defaults to
            ``get_enabled_names(user_id)``.
        limit: Per-source limit. Total wave cap is
            ``limit * len(sources)``.
        concurrency: Max parallel sources. Two keeps adapter-side rate
            limits within the legacy single-source supervisor's blast
            radius.
        user_id: Tenant owner. ``None`` falls back to admin defaults
            inside ``ingest_jobs``.
        **ingest_kwargs: Forwarded to every per-source ``ingest_jobs``
            call (e.g. ``time_filter``, ``prefilter_enabled``).

    Returns:
        Aggregate stats with the same keys as ``ingest_jobs`` plus
        ``per_source`` (dict[name, stats]) and ``sources_failed``
        (count of sources whose ``failed`` or ``source_init_failed``
        is non-zero).
    """
    enabled = sources if sources is not None else get_enabled_names(user_id=user_id)
    if not enabled:
        logger.info("ingest_wave: no enabled sources; nothing to do")
        return {
            "saved": 0,
            "filtered": 0,
            "failed": 0,
            "per_source": {},
            "sources_failed": 0,
        }

    semaphore = asyncio.Semaphore(max(1, concurrency))
    coros = [
        _ingest_one(
            source=name,
            query=query,
            location=location,
            limit=limit,
            user_id=user_id,
            semaphore=semaphore,
            extra_kwargs=ingest_kwargs,
        )
        for name in enabled
    ]
    pairs = await asyncio.gather(*coros)

    aggregate: dict[str, Any] = dict.fromkeys(_SUMMABLE_KEYS, 0)
    per_source: dict[str, dict[str, Any]] = {}
    sources_failed = 0
    for source, stats in pairs:
        per_source[source] = stats
        for key in _SUMMABLE_KEYS:
            v = stats.get(key, 0) or 0
            with contextlib.suppress(TypeError, ValueError):
                aggregate[key] += int(v)
        if int(stats.get("failed", 0) or 0) or int(
            stats.get("source_init_failed", 0) or 0,
        ):
            sources_failed += 1

    aggregate["per_source"] = per_source
    aggregate["sources_failed"] = sources_failed
    aggregate["sources_run"] = len(per_source)
    logger.info(
        "ingest_wave done: sources=%d saved=%d failed_sources=%d",
        len(per_source),
        aggregate["saved"],
        sources_failed,
    )
    return aggregate
