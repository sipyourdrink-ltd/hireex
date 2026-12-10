"""Aggregates for the admin dashboard "today" status strip (MT-967).

All queries are read-only. Cached behind a short TTLCache so a busy
dashboard refresh loop hits one query per half-minute, not per click.
"""

from __future__ import annotations

import time
from typing import Any

from cachetools import TTLCache
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

# ---------------------------------------------------------------------------
# MT-967 — "today" status strip (collected / scored / drain backlog / p50).
# ---------------------------------------------------------------------------
#
# A "right now" status block that ports the legacy local-dashboard
# at-a-glance row to /admin/dashboard. Five aggregates packed into one
# CTE round trip + a 30s TTL so the operator's polling cadence does not
# hammer the DB. The ``percentile_cont`` median join is the heaviest read
# so we cap the time-to-score window to today (UTC) — the existing
# operator dashboard already buckets per-day so 24 h is the meaningful
# horizon for "is the scorer keeping up?".
_TODAY_CACHE_TTL_SECONDS: int = 30
_TODAY_CACHE: TTLCache = TTLCache(
    maxsize=4,
    ttl=_TODAY_CACHE_TTL_SECONDS,
    timer=time.time,
)

# MT-961: ``:name::type`` triggers an asyncpg ``syntax error at or near
# ":"`` when SQLAlchemy rewrites the bind — see api/routes/admin/kpis.
# We only need ``current_date`` here so the SQL is parameter-free.
_TODAY_SQL = """
WITH today AS (
    SELECT current_date AS d
),
today_listings AS (
    SELECT source, COUNT(*) AS n
      FROM job_listings, today
     WHERE created_at::date = d
     GROUP BY source
),
today_scored AS (
    SELECT COUNT(*) AS n
      FROM job_scores, today
     WHERE created_at::date = d
),
backlog AS (
    SELECT COUNT(*) AS n
      FROM job_listings j
      LEFT JOIN job_scores js ON js.job_id = j.id
     WHERE js.id IS NULL
),
ttf AS (
    SELECT percentile_cont(0.5) WITHIN GROUP (
        ORDER BY EXTRACT(EPOCH FROM (js.created_at - j.created_at))
    ) AS p50
      FROM job_scores js
      JOIN job_listings j ON j.id = js.job_id, today
     WHERE js.created_at::date = d
)
SELECT
    (SELECT COALESCE(SUM(n), 0) FROM today_listings)::bigint AS collected_today,
    (SELECT n FROM today_scored)::bigint                     AS scored_today,
    (SELECT n FROM backlog)::bigint                          AS drain_backlog,
    (SELECT p50 FROM ttf)                                    AS time_to_score_p50_seconds
"""

_TODAY_BY_SOURCE_SQL = """
SELECT source, COUNT(*)::bigint AS n
  FROM job_listings
 WHERE created_at::date = current_date
 GROUP BY source
"""


async def get_today_snapshot(session: AsyncSession) -> dict[str, Any]:
    """Return the MT-967 "today" status strip values.

    Cached behind a 30s TTL so the dashboard's TanStack polling lands
    one DB round trip per half-minute regardless of the number of open
    operator tabs. The aggregates are intentionally cheap (one CTE +
    one per-source ``GROUP BY``) — the heaviest read is the
    ``percentile_cont`` join which is bounded by ``today's`` partition.

    Args:
        session: Per-request ``AsyncSession`` (read-only, no commit).

    Returns:
        Flat dict shaped for the today-strip: ``collected_today``,
        ``scored_today``, ``drain_backlog`` (all int), the median
        time-to-score in seconds (float | None), and a
        ``by_source`` dict mapping each source slug to today's count.
    """
    cached = _TODAY_CACHE.get("today")
    if cached is not None:
        return cached
    aggregates = (
        await session.execute(text(_TODAY_SQL))
    ).mappings().one_or_none() or {}
    by_source_rows = (
        await session.execute(text(_TODAY_BY_SOURCE_SQL))
    ).mappings().all()
    p50_raw = aggregates.get("time_to_score_p50_seconds")
    snapshot: dict[str, Any] = {
        "collected_today": int(aggregates.get("collected_today") or 0),
        "scored_today": int(aggregates.get("scored_today") or 0),
        "drain_backlog": int(aggregates.get("drain_backlog") or 0),
        "time_to_score_p50_seconds": (
            float(p50_raw) if p50_raw is not None else None
        ),
        "by_source": {
            str(row.get("source") or "unknown"): int(row.get("n") or 0)
            for row in by_source_rows
        },
    }
    _TODAY_CACHE["today"] = snapshot
    return snapshot


def _clear_today_cache() -> None:
    """Test-only helper: drop the today-strip cache."""
    _TODAY_CACHE.clear()
