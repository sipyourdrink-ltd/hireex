"""Revenue + cost aggregates for the admin dashboard (MT-19).

Six SQL aggregates over the existing billing + wallet substrate. Each
result is a small int / Decimal — the dashboard renders one tile per
metric. All queries are read-only and parameterised, with explicit
``LIMIT`` clauses where row-shaped results are returned. Cached behind
a 60s TTLCache keyed on the time-window so a busy dashboard refresh
loop hits one query per minute, not per click.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import time
from typing import Any

from cachetools import TTLCache
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

# 60s TTL is enough latency for an operator click — they aren't trading
# off this dashboard. Keyed on (metric_name, since_ts_int) where the
# timestamp is floored to a 60s boundary (MT-626) so two callers inside
# the same minute share a cache hit + see the exact same ``since``
# binding (deterministic SQL).
_CACHE_TTL_SECONDS: int = 60
_CACHE: TTLCache = TTLCache(maxsize=64, ttl=_CACHE_TTL_SECONDS, timer=time.time)


def _floor_to_bucket(when: datetime, bucket_seconds: int) -> datetime:
    """Snap ``when`` down to the nearest ``bucket_seconds`` boundary.

    Aligning the per-call ``since`` to the same boundary as the cache
    TTL keeps key density at one entry per (window, minute) bucket
    instead of per-call. Without this, the UI's 30s polling cadence
    produced different keys every request and the cache was effectively
    useless (MT-626).
    """
    epoch = int(when.timestamp())
    floored = epoch - (epoch % bucket_seconds)
    return datetime.fromtimestamp(floored, tz=UTC)


def _bucket_key(metric: str, since: datetime) -> tuple[str, int]:
    """Stable cache key — pre-bucketed ``since`` is already integer-second."""
    return (metric, int(since.timestamp()))


async def _query_int(
    session: AsyncSession,
    sql: str,
    params: dict[str, Any] | None = None,
) -> int:
    """Run a scalar-int query, coalescing ``NULL`` to 0."""
    bound = text(sql)
    if params:
        bound = bound.bindparams(**params)
    result = await session.execute(bound)
    raw = result.scalar_one_or_none()
    return int(raw or 0)


async def get_dashboard_snapshot(
    session: AsyncSession,
    *,
    window_days: int = 30,
) -> dict[str, Any]:
    """Return the six dashboard tiles as a flat dict.

    Args:
        session: Per-request ``AsyncSession``. Read-only; no commit.
        window_days: Look-back window for revenue / cost aggregates.
            Default 30; the route accepts a query-string override.

    Returns:
        Flat dict with these keys (all int cents unless noted):

        * ``mrr_cents``                  — last-30d invoiced revenue.
        * ``paying_users``               — count of users on plus/pro.
        * ``churn_rate_30d``             — 0..1 float.
        * ``wallet_float_cents``         — sum of wallet balances.
        * ``or_cost_cents_actual``       — sum of model_calls cost.
        * ``or_cost_cents_charged``      — sum of model_calls charged.
        * ``implied_margin_cents``       — charged − actual.
        * ``window_days``                — echoed for the UI.
    """
    # MT-626: floor ``now`` to the cache-TTL boundary before subtracting
    # the window. This makes ``since`` (and therefore the cache key)
    # stable for every call inside a single TTL window, regardless of
    # the operator's UI polling cadence.
    now_bucketed = _floor_to_bucket(
        datetime.now(UTC),
        _CACHE_TTL_SECONDS,
    )
    since = now_bucketed - timedelta(days=window_days)
    cache_key = _bucket_key(f"snapshot::{window_days}", since)
    cached = _CACHE.get(cache_key)
    if cached is not None:
        return cached

    # MT-205: collapse the previous six sequential round-trips into one
    # CTE-driven query. ``window_calls`` materialises the in-window
    # ``model_calls`` slice exactly once so the actual / charged sums
    # share a single page read. The remaining tile aggregates
    # (``paying_users``, ``wallet_float``, MRR, cancellations) are inline
    # scalar subselects — the planner runs them in parallel with the CTE
    # and we still get a single network round-trip on a cold cache
    # instead of six.
    #
    # MT-620: MRR sources from ``invoice_snapshots.amount_paid_cents``
    # (status IN ('paid','succeeded'), captured_at >= :since). The
    # ``subscription_snapshots`` table is status-only — it has no money
    # column, so the previous ``SUM(cost_cents)`` over ``latest_subs``
    # 500'd against live Postgres. ``cancellations`` keeps reading
    # ``subscription_snapshots.status`` (column exists).
    snapshot_sql = """
    WITH window_calls AS (
        SELECT cost_cents_actual, cost_cents_charged
          FROM model_calls
         WHERE created_at >= :since
    )
    SELECT
        (SELECT COALESCE(SUM(amount_paid_cents), 0)
           FROM invoice_snapshots
          WHERE captured_at >= :since
            AND status IN ('paid','succeeded'))                       AS mrr_cents,
        (SELECT COUNT(*) FROM users
          WHERE plan IN ('plus','pro')
            AND deleted_at IS NULL)                                   AS paying_users,
        (SELECT COUNT(DISTINCT user_id)
           FROM subscription_snapshots
          WHERE captured_at >= :since
            AND status IN ('cancelled','expired'))                    AS cancellations,
        (SELECT COALESCE(SUM(wallet_balance_cents), 0)
           FROM users WHERE deleted_at IS NULL)                       AS wallet_float,
        (SELECT COALESCE(SUM(cost_cents_actual),  0) FROM window_calls) AS or_cost_actual,
        (SELECT COALESCE(SUM(cost_cents_charged), 0) FROM window_calls) AS or_cost_charged
    """
    result = await session.execute(text(snapshot_sql), {"since": since})
    # ``one_or_none`` so an empty / stubbed session degrades to all-zero
    # tiles instead of raising — keeps the admin gate test green and
    # mirrors the route's "tiles cannot 500" SLO (MT-620).
    row = result.mappings().one_or_none() or {}
    mrr_cents = int(row.get("mrr_cents") or 0)
    paying_users = int(row.get("paying_users") or 0)
    cancellations = int(row.get("cancellations") or 0)
    wallet_float = int(row.get("wallet_float") or 0)
    or_cost_actual = int(row.get("or_cost_actual") or 0)
    or_cost_charged = int(row.get("or_cost_charged") or 0)

    churn_rate = cancellations / paying_users if paying_users > 0 else 0.0
    snapshot: dict[str, Any] = {
        "mrr_cents": mrr_cents,
        "paying_users": paying_users,
        "churn_rate_30d": round(churn_rate, 4),
        "wallet_float_cents": wallet_float,
        "or_cost_cents_actual": or_cost_actual,
        "or_cost_cents_charged": or_cost_charged,
        "implied_margin_cents": or_cost_charged - or_cost_actual,
        "window_days": window_days,
    }
    _CACHE[cache_key] = snapshot
    return snapshot


def _clear_dashboard_cache() -> None:
    """Test-only helper: drop every cached snapshot."""
    _CACHE.clear()


# ---------------------------------------------------------------------------
# MT-967 — "today" status strip (collected / scored / drain backlog / p50).
# ---------------------------------------------------------------------------
#
# Distinct from the 30-day revenue dashboard above: this is a "right
# now" status block that ports the legacy local-dashboard at-a-glance
# row to /admin/dashboard. Five aggregates packed into one CTE round
# trip + a 30s TTL so the operator's polling cadence does not hammer
# the DB. The ``percentile_cont`` median join is the heaviest read so
# we cap the time-to-score window to today (UTC) — the existing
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
