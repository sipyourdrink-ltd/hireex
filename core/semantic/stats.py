"""Semantic-dedup telemetry — cross-process-authoritative via the DB.

The original implementation kept in-memory ``_hits`` / ``_misses`` counters.
That is fine for tests + local logging, but the ingest subprocess and the
API process don't share memory — so every hit incremented in the ingest
proc was invisible to ``/jobs/stats`` running in the API. Operators saw
``Hit rate 0.0%`` forever even when the pipeline was happily folding dups.

Fix: compute the telemetry from the database on read. The signal we need
is already persisted (``duplicate_of``, ``job_embeddings``), so no new
table and no IPC. Callers in the ingest proc still call ``record_hit`` /
``record_miss`` — they feed a per-proc log line and nothing else; the
numbers on the dashboard come from ``get_stats_from_db``.

``TOKENS_SAVED_PER_HIT`` is the rough size of one scoring round-trip
(~1500-token prompt + ~300-token response).
"""

from __future__ import annotations

import logging
import threading
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

log = logging.getLogger(__name__)

TOKENS_SAVED_PER_HIT = 1800
DEFAULT_WINDOW_DAYS = 7


# In-memory counters — kept for per-proc observability / tests, but NOT
# authoritative for the UI. ``/jobs/stats`` must use ``get_stats_from_db``.
_lock = threading.Lock()
_hits: int = 0
_misses: int = 0
_tokens_saved_est: int = 0


def record_hit(tokens_saved: int = TOKENS_SAVED_PER_HIT) -> None:
    """Mark a semantic-dedup hit in this process. Dashboard reads DB."""
    global _hits, _tokens_saved_est
    with _lock:
        _hits += 1
        _tokens_saved_est += int(max(0, tokens_saved))


def record_miss() -> None:
    """Mark a semantic-dedup miss in this process. Dashboard reads DB."""
    global _misses
    with _lock:
        _misses += 1


def get_stats() -> dict[str, float | int]:
    """Snapshot of the process-local counters. Non-authoritative for the UI."""
    with _lock:
        hits = _hits
        misses = _misses
        total = hits + misses
        return {
            "hits": hits,
            "misses": misses,
            "total": total,
            "hit_rate": hits / total if total else 0.0,
            "tokens_saved_est": _tokens_saved_est,
        }


def reset_stats() -> None:
    """Reset process-local counters. Mainly for tests / admin endpoints."""
    global _hits, _misses, _tokens_saved_est
    with _lock:
        _hits = 0
        _misses = 0
        _tokens_saved_est = 0


async def get_stats_from_db(
    session: AsyncSession,
    *,
    days: int = DEFAULT_WINDOW_DAYS,
) -> dict[str, Any]:
    """Dedup telemetry computed from persisted state.

    Window: rows collected in the last ``days`` days.

    * ``hits``   — ``job_listings.duplicate_of IS NOT NULL``.
      These are rows the semantic stage folded into an existing row and
      skipped the scoring LLM for.
    * ``misses`` — ``duplicate_of IS NULL`` AND an embedding was persisted
      for the row. Those went through the semantic stage, didn't find a
      near-duplicate, and paid for scoring normally.

    Rows without embeddings in the window are ignored: they were either
    ingested before the feature flag was flipped on, or landed via a
    bulk-save fallback path that skips ``persist_embedding``. Counting
    them as misses would drag the hit-rate toward zero regardless of
    actual dedup behaviour.

    ``hit_rate = hits / (hits + misses)`` in [0, 1]. Zero when nothing
    has gone through the semantic stage yet.
    """
    try:
        result = await session.execute(
            text(
                """
                SELECT
                    COUNT(*) FILTER (WHERE jl.duplicate_of IS NOT NULL)
                        AS hits,
                    COUNT(*) FILTER (
                        WHERE jl.duplicate_of IS NULL
                          AND je.job_id IS NOT NULL
                    ) AS misses
                FROM job_listings jl
                LEFT JOIN job_embeddings je ON je.job_id = jl.id
                WHERE jl.collection_date
                      >= (now() AT TIME ZONE 'UTC') - make_interval(days => :days)
                """,
            ),
            {"days": days},
        )
        row = result.mappings().first() or {}
        hits = int(row.get("hits") or 0)
        misses = int(row.get("misses") or 0)
    except Exception as exc:
        log.warning("get_stats_from_db failed: %s", exc)
        return {
            "hits": 0,
            "misses": 0,
            "total": 0,
            "hit_rate": 0.0,
            "tokens_saved_est": 0,
        }
    total = hits + misses
    return {
        "hits": hits,
        "misses": misses,
        "total": total,
        "hit_rate": hits / total if total else 0.0,
        "tokens_saved_est": hits * TOKENS_SAVED_PER_HIT,
    }


__all__ = [
    "DEFAULT_WINDOW_DAYS",
    "TOKENS_SAVED_PER_HIT",
    "get_stats",
    "get_stats_from_db",
    "record_hit",
    "record_miss",
    "reset_stats",
]
