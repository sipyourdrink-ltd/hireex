"""Stats aggregate route — BI storytelling data for the homepage + /stats page.

Exposes a single endpoint, ``GET /stats/aggregate``, with a ``window`` selector
(``today`` / ``7d`` / ``30d`` / ``lifetime``). The response bundles every
shape the dashboard's narrative block and the seven Recharts panels on
``/stats`` need, computed in one fan-out of independent SQL queries via
``asyncio.gather`` and TTL-cached (60 s per window) in memory.

Design constraints (see dev/tickets/open/2026-04-24-T-504-stats-
storytelling-and-stats-page.md):

* **Read-only** — no schema changes, no materialised views, no mutation.
* **SQL-heavy, Python-light** — aggregates use ``CASE WHEN`` + ``GROUP BY``
  + ``width_bucket`` so the DB returns already-rolled-up rows and the
  app never loops over > 1 k rows.
* **Bind-param safe** — ``window`` enters the query as a computed
  ``since`` timestamp, not a raw string; tokenised tier / axis / step
  fragments are fixed string literals so user input never reaches SQL.
* **Cost-telemetry optional** — if the DB has no cost tracking, the
  ``cost_trend`` field returns ``[]`` and the chart renders "Not tracked
  yet". Everything else must still work.
* **Latency target** — < 300 ms on a 10 k-row dev DB for any window.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Annotated, Any, cast

from fastapi import APIRouter, Query
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession

from api.cache import TTLCache
from api.dependencies import DBDep
from api.deps.auth import CurrentUser
from api.schemas import (
    AxisDistribution,
    ConversionPoint,
    CostPoint,
    FunnelStep,
    HeatmapCell,
    ScoreBin,
    StatsAggregateResponse,
    StatsHeadline,
    StatsWeekSummary,
    TierOverTimePoint,
)

# Either a session or a bare connection is acceptable — both expose
# ``async def execute(stmt, params)`` with the same surface the helpers
# call. The route hands in a session (unit tests) or a connection
# (production parallel fan-out).
_ExecProtocol = AsyncSession | AsyncConnection

router = APIRouter(prefix="/stats", tags=["stats"])


class StatsWindow(StrEnum):
    """Time-window selector for ``GET /stats/aggregate``.

    Values are closed-form enum members so FastAPI validates the input
    before any SQL runs; the concrete ``since`` timestamp is derived in
    :func:`_window_since` and reaches SQL only as a bound ``:since``
    parameter.
    """

    today = "today"
    seven_d = "7d"
    thirty_d = "30d"
    lifetime = "lifetime"


# 60 s TTL matches the dashboard's 30 s poll cadence + a factor-of-two
# safety margin so bursts of two identical requests in the same second
# don't hammer Postgres while still surfacing fresh counts within a
# minute of ingest.
_STATS_AGG_CACHE: TTLCache = TTLCache(ttl_seconds=60)


# Score threshold for the "worth your time today" headline. Mirrors the
# 70-point bar the operator's triage rules already use (see
# ``JobBucketCounts``: applied >= 86, next >= 70).
_WORTH_THRESHOLD: int = 70


def _window_since(window: StatsWindow, now: datetime) -> datetime | None:
    """Return the ``since`` lower bound for a window, or ``None`` for lifetime.

    ``today`` anchors at UTC midnight so a refresh at 14:00 Z uses the
    same bound as one at 23:59 Z — the headline reads "today" and the
    cache key stays stable across a ten-minute cluster of polls.
    """
    if window == StatsWindow.lifetime:
        return None
    if window == StatsWindow.today:
        return now.replace(hour=0, minute=0, second=0, microsecond=0)
    days = 7 if window == StatsWindow.seven_d else 30
    return now - timedelta(days=days)


async def _fetch_headline(
    session: _ExecProtocol,
    now: datetime,
    user_id: str,
) -> StatsHeadline:
    """Compute the narrative headline block for ONE tenant.

    MT-511: rolls up over ``job_scores`` filtered by ``user_id`` so
    User B's scoring activity never appears in User A's payload. The
    legacy variant queried ``job_listings.unified_score`` — a column
    dropped by migration ``2026_04_25_0004`` — so the bug compounded
    into a 500. ``js.updated_at`` is the per-(user, job) anchor MT-04
    rebased onto.
    """
    start_today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    start_yesterday = start_today - timedelta(days=1)
    result = await session.execute(
        text(
            """
            SELECT
                COUNT(*) FILTER (
                    WHERE js.unified_score IS NOT NULL
                      AND js.updated_at >= :start_today
                ) AS scored_today,
                COUNT(*) FILTER (
                    WHERE js.unified_score >= :threshold
                      AND js.updated_at >= :start_today
                ) AS worth_today,
                COUNT(*) FILTER (
                    WHERE js.unified_score >= :threshold
                      AND js.updated_at >= :start_yesterday
                      AND js.updated_at <  :start_today
                ) AS worth_yesterday
              FROM job_scores js
              JOIN job_listings jl ON jl.id = js.job_id
              WHERE js.user_id = CAST(:user_id AS uuid)
                AND (COALESCE(js.is_archived, FALSE) OR jl.is_archived) = FALSE
            """,
        ),
        {
            "user_id": user_id,
            "start_today": start_today,
            "start_yesterday": start_yesterday,
            "threshold": _WORTH_THRESHOLD,
        },
    )
    row: dict[str, Any] = dict(result.mappings().first() or {})
    worth_today = int(row.get("worth_today") or 0)
    worth_yesterday = int(row.get("worth_yesterday") or 0)
    return StatsHeadline(
        worth_today=worth_today,
        delta_vs_yesterday=worth_today - worth_yesterday,
        scored_today=int(row.get("scored_today") or 0),
        threshold=_WORTH_THRESHOLD,
    )


async def _fetch_week_summary(
    session: _ExecProtocol,
    now: datetime,
    user_id: str,
) -> StatsWeekSummary:
    """Last-7-day reviewed / applied / conversion for ONE tenant.

    MT-511: rolls up ``js.user_action`` rather than the dropped
    ``job_listings.user_action`` column.
    """
    since = now - timedelta(days=7)
    result = await session.execute(
        text(
            """
            SELECT
                COUNT(*) FILTER (
                    WHERE js.user_action IS NOT NULL
                      AND js.user_action_ts >= :since
                ) AS reviewed,
                COUNT(*) FILTER (
                    WHERE js.user_action = 'applied'
                      AND js.user_action_ts >= :since
                ) AS applied
              FROM job_scores js
              JOIN job_listings jl ON jl.id = js.job_id
              WHERE js.user_id = CAST(:user_id AS uuid)
                AND (COALESCE(js.is_archived, FALSE) OR jl.is_archived) = FALSE
            """,
        ),
        {"user_id": user_id, "since": since},
    )
    row: dict[str, Any] = dict(result.mappings().first() or {})
    reviewed = int(row.get("reviewed") or 0)
    applied = int(row.get("applied") or 0)
    conversion = (applied / reviewed) if reviewed else 0.0
    return StatsWeekSummary(
        reviewed=reviewed,
        applied=applied,
        conversion=round(conversion, 4),
    )


async def _fetch_score_hist(
    session: _ExecProtocol,
    since: datetime | None,
    user_id: str,
) -> list[ScoreBin]:
    """Score distribution as 10 fixed-width bins across 0-100, per tenant.

    MT-511: bucketing pulls from ``js.unified_score`` filtered by
    ``user_id`` so each tenant sees their own histogram, never
    everyone's stacked together.
    """
    where = (
        "WHERE js.user_id = CAST(:user_id AS uuid) "
        "AND js.unified_score IS NOT NULL "
        "AND (COALESCE(js.is_archived, FALSE) OR jl.is_archived) = FALSE"
    )
    params: dict[str, object] = {"user_id": user_id}
    if since is not None:
        where += " AND js.updated_at >= :since"
        params["since"] = since
    result = await session.execute(
        text(
            f"""
            SELECT
                LEAST(width_bucket(js.unified_score, 0, 100, 10), 10) AS bin,
                COUNT(*) AS n
              FROM job_scores js
              JOIN job_listings jl ON jl.id = js.job_id
              {where}
             GROUP BY bin
             ORDER BY bin
            """,  # noqa: S608 — ``where`` is a fixed fragment, all user
            # inputs reach SQL via ``:since`` / ``:user_id``.
        ),
        params,
    )
    # Densify so every bin is represented even with a zero count — the
    # chart should show flat columns, not gaps, for empty buckets.
    counts = {int(r["bin"]): int(r["n"]) for r in result.mappings() if r["bin"]}
    bins: list[ScoreBin] = []
    for i in range(1, 11):
        lo = (i - 1) * 10
        hi = i * 10 - 1 if i < 10 else 100
        bins.append(ScoreBin(bin=f"{lo}-{hi}", count=counts.get(i, 0)))
    return bins


async def _fetch_tier_over_time(
    session: _ExecProtocol,
    now: datetime,
    since: datetime | None,
    user_id: str,
) -> list[TierOverTimePoint]:
    """Per-day tier mix for the last 30 d for ONE tenant.

    MT-511: aggregates ``js.unified_score`` rolled up by per-(user, job)
    score-update day so cross-tenant scoring activity stays segregated.
    """
    _ = since  # tier-over-time uses its own 30-day window for readability
    start = now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=30)
    result = await session.execute(
        text(
            """
            SELECT
                date_trunc('day', js.updated_at)::date AS day,
                COUNT(*) FILTER (WHERE js.unified_score >= 86) AS applied,
                COUNT(*) FILTER (
                    WHERE js.unified_score >= 70 AND js.unified_score < 86
                ) AS "next",
                COUNT(*) FILTER (
                    WHERE js.unified_score >= 50 AND js.unified_score < 70
                ) AS maybe,
                COUNT(*) FILTER (
                    WHERE js.unified_score < 50
                ) AS skip
              FROM job_scores js
              JOIN job_listings jl ON jl.id = js.job_id
              WHERE js.user_id = CAST(:user_id AS uuid)
                AND js.unified_score IS NOT NULL
                AND (COALESCE(js.is_archived, FALSE) OR jl.is_archived) = FALSE
                AND js.updated_at >= :start
             GROUP BY day
             ORDER BY day ASC
            """,
        ),
        {"user_id": user_id, "start": start},
    )
    return [
        TierOverTimePoint(
            date=r["day"].isoformat(),
            applied=int(r["applied"] or 0),
            next=int(r["next"] or 0),
            maybe=int(r["maybe"] or 0),
            skip=int(r["skip"] or 0),
        )
        for r in result.mappings()
    ]


async def _fetch_funnel(
    session: _ExecProtocol,
    since: datetime | None,
    user_id: str,
) -> list[FunnelStep]:
    """Funnel counts for ONE tenant.

    MT-511: ``Fetched`` / ``Deduped`` come off ``job_listings`` (the
    SHARED corpus a user has access to — every tenant sees the same
    pool), but ``Scored`` / ``Inbox`` / ``Applied`` / ``Interview`` /
    ``Offer`` are per-(user, job) on ``job_scores`` and filtered by
    ``user_id`` so a tenant's funnel reflects their own progression,
    not the platform-wide aggregate.
    """
    where_clauses = ["jl.is_archived = FALSE"]
    params: dict[str, object] = {"user_id": user_id}
    if since is not None:
        where_clauses.append(
            "COALESCE(jl.first_seen, jl.collection_date) >= :since",
        )
        params["since"] = since
    where_sql = " AND ".join(where_clauses)
    # Two-stage fold: corpus-wide counts on jl + per-user scoring counts
    # via LEFT JOIN to js. The LEFT JOIN keeps un-scored rows visible to
    # the Fetched/Deduped tally; FILTER predicates then narrow per-step.
    result = await session.execute(
        text(
            f"""
            SELECT
                COUNT(*) AS fetched,
                COUNT(*) FILTER (WHERE jl.duplicate_of IS NULL) AS deduped,
                COUNT(*) FILTER (WHERE js.unified_score IS NOT NULL) AS scored,
                COUNT(*) FILTER (
                    WHERE js.unified_score >= {_WORTH_THRESHOLD}
                ) AS inbox,
                COUNT(*) FILTER (WHERE js.user_action = 'applied') AS applied,
                COUNT(*) FILTER (WHERE js.user_action = 'interview') AS interview,
                COUNT(*) FILTER (WHERE js.user_action = 'offer') AS offer
              FROM job_listings jl
              LEFT JOIN job_scores js
                ON js.job_id = jl.id AND js.user_id = CAST(:user_id AS uuid)
              WHERE {where_sql}
            """,  # noqa: S608 — only fixed fragments + bound params
        ),
        params,
    )
    row: dict[str, Any] = dict(result.mappings().first() or {})
    return [
        FunnelStep(step="Fetched", count=int(row.get("fetched") or 0)),
        FunnelStep(step="Deduped", count=int(row.get("deduped") or 0)),
        FunnelStep(step="Scored", count=int(row.get("scored") or 0)),
        FunnelStep(step="Inbox", count=int(row.get("inbox") or 0)),
        FunnelStep(step="Applied", count=int(row.get("applied") or 0)),
        FunnelStep(step="Interview", count=int(row.get("interview") or 0)),
        FunnelStep(step="Offer", count=int(row.get("offer") or 0)),
    ]


async def _fetch_conversion_trend(
    session: _ExecProtocol,
    now: datetime,
    user_id: str,
) -> list[ConversionPoint]:
    """Daily applied/scored ratio for ONE tenant for the last 30 days.

    MT-511: rolls up the per-(user, job) ``job_scores`` rows so each
    tenant's conversion trend is their own.
    """
    start = now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=30)
    result = await session.execute(
        text(
            """
            SELECT
                date_trunc('day', js.updated_at)::date AS day,
                COUNT(*) FILTER (WHERE js.unified_score IS NOT NULL) AS scored,
                COUNT(*) FILTER (WHERE js.user_action = 'applied') AS applied
              FROM job_scores js
              JOIN job_listings jl ON jl.id = js.job_id
              WHERE js.user_id = CAST(:user_id AS uuid)
                AND js.updated_at >= :start
                AND (COALESCE(js.is_archived, FALSE) OR jl.is_archived) = FALSE
             GROUP BY day
             ORDER BY day ASC
            """,
        ),
        {"user_id": user_id, "start": start},
    )
    points: list[ConversionPoint] = []
    for r in result.mappings():
        scored = int(r["scored"] or 0)
        applied = int(r["applied"] or 0)
        conv = (applied / scored) if scored else None
        points.append(
            ConversionPoint(
                date=r["day"].isoformat(),
                scored=scored,
                applied=applied,
                conversion=round(conv, 4) if conv is not None else None,
            ),
        )
    return points


async def _fetch_hour_heatmap(
    session: _ExecProtocol,
    since: datetime | None,
    user_id: str,
) -> list[HeatmapCell]:
    """Day-of-week x hour-of-day arrival counts for jobs the tenant has scored.

    MT-511: heatmap counts only the rows the calling tenant has a
    ``job_scores`` row for so cross-tenant ingest spikes do not bleed
    into one user's "when do my jobs arrive?" view.
    """
    where_clauses = ["jl.is_archived = FALSE", "js.user_id = CAST(:user_id AS uuid)"]
    params: dict[str, object] = {"user_id": user_id}
    if since is not None:
        where_clauses.append(
            "COALESCE(jl.first_seen, jl.collection_date) >= :since",
        )
        params["since"] = since
    where_sql = " AND ".join(where_clauses)
    result = await session.execute(
        text(
            f"""
            SELECT
                EXTRACT(
                    dow FROM COALESCE(jl.first_seen, jl.collection_date)
                )::int AS dow,
                EXTRACT(
                    hour FROM COALESCE(jl.first_seen, jl.collection_date)
                )::int AS hour,
                COUNT(*) AS n
              FROM job_scores js
              JOIN job_listings jl ON jl.id = js.job_id
              WHERE {where_sql}
                AND COALESCE(jl.first_seen, jl.collection_date) IS NOT NULL
             GROUP BY dow, hour
             ORDER BY dow, hour
            """,  # noqa: S608
        ),
        params,
    )
    return [
        HeatmapCell(
            dow=int(r["dow"]),
            hour=int(r["hour"]),
            count=int(r["n"] or 0),
        )
        for r in result.mappings()
    ]


async def _fetch_axis_distributions(
    session: _ExecProtocol,
    since: datetime | None,
    user_id: str,
) -> dict[str, list[AxisDistribution]]:
    """Per-axis 0-10 score distribution for ONE tenant.

    MT-511: histograms are computed over ``job_scores`` rows owned by
    the calling user so each tenant gets their own axis spread.
    """
    where_clauses = ["js.user_id = CAST(:user_id AS uuid)", "jl.is_archived = FALSE"]
    params: dict[str, object] = {"user_id": user_id}
    if since is not None:
        where_clauses.append("js.updated_at >= :since")
        params["since"] = since
    where_sql = " AND ".join(where_clauses)
    axis_names = ("role_fit", "stack_match", "ai_depth", "salary_potential", "growth")
    # Fold five histograms into one UNION ALL so the dispatcher sees one
    # query, not five. Axis names are hardcoded identifiers — the list
    # comes from a tuple literal — so no user input reaches SQL.
    sub_parts = [
        f"""
        SELECT
            '{axis}' AS axis,
            LEAST(FLOOR(js.{axis})::int, 10) AS bucket,
            COUNT(*) AS n
          FROM job_scores js
          JOIN job_listings jl ON jl.id = js.job_id
          WHERE {where_sql} AND js.{axis} IS NOT NULL
         GROUP BY bucket
        """  # noqa: S608 — axis names are a fixed tuple literal
        for axis in axis_names
    ]
    sql = " UNION ALL ".join(sub_parts) + " ORDER BY axis, bucket"
    result = await session.execute(text(sql), params)
    out: dict[str, list[AxisDistribution]] = {a: [] for a in axis_names}
    for r in result.mappings():
        axis = str(r["axis"])
        if axis in out:
            out[axis].append(
                AxisDistribution(
                    bucket=int(r["bucket"]),
                    count=int(r["n"] or 0),
                ),
            )
    return out


async def _fetch_cost_trend(
    session: _ExecProtocol,
    since: datetime | None,
    user_id: str,
) -> list[CostPoint]:
    """Per-day scoring cost in USD for ONE tenant.

    MT-511: ``cost_cents_charged`` already lives on ``job_scores``
    (see ``core.db.models.JobScore``) — read it filtered by
    ``user_id`` so each tenant sees their own ledger and never the
    fleet's. ``scoring_cost_usd`` on ``job_listings`` was never
    populated; the legacy probe returned ``[]`` 100 % of the time.
    """
    where = "WHERE js.user_id = CAST(:user_id AS uuid) AND js.cost_cents_charged IS NOT NULL"
    params: dict[str, object] = {"user_id": user_id}
    if since is not None:
        where += " AND js.updated_at >= :since"
        params["since"] = since
    rows = await session.execute(
        text(
            f"""
            SELECT
                date_trunc('day', js.updated_at)::date AS day,
                SUM(js.cost_cents_charged) / 100.0 AS usd
              FROM job_scores js
              {where}
             GROUP BY day
             ORDER BY day ASC
            """,  # noqa: S608
        ),
        params,
    )
    return [
        CostPoint(date=r["day"].isoformat(), usd=float(r["usd"] or 0.0))
        for r in rows.mappings()
    ]


@router.get("/aggregate", response_model=StatsAggregateResponse)
async def get_stats_aggregate(
    session: Annotated[AsyncSession, DBDep],
    current_user: CurrentUser,
    window: StatsWindow = Query(  # noqa: B008 — FastAPI Query default
        StatsWindow.thirty_d,
        description="Time window: today | 7d | 30d | lifetime.",
    ),
) -> StatsAggregateResponse:
    """Return the composite stats payload for ONE tenant.

    MT-511: requires ``CurrentUser`` and threads ``user_id`` through
    every aggregate so the homepage + /stats page render the calling
    tenant's activity, never the fleet roll-up. The cache key now
    includes the user_id so tenant A's payload cannot poison tenant B's
    next read.
    """
    user_id = str(current_user.id)
    cache_key = _STATS_AGG_CACHE.key(
        {
            "route": "stats/aggregate",
            "window": window.value,
            "user_id": user_id,
        },
    )
    cached, hit = _STATS_AGG_CACHE.get(cache_key)
    if hit and isinstance(cached, dict):
        return StatsAggregateResponse.model_validate({**cached, "cached": True})

    now = datetime.now(tz=UTC)
    since = _window_since(window, now)

    # Fan-out nine independent queries across parallel connections. The
    # ``AsyncSession`` serialises ``execute`` on its own connection, so
    # we pull the bind engine and open fresh ``AsyncConnection``
    # contexts per task — one round-trip per query becomes one
    # wall-clock cost instead of nine. On a session backed by a mock
    # (unit tests) the bind is absent and we fall back to sequential
    # execution on the fake session.
    (
        headline,
        week,
        score_hist,
        tier_ot,
        funnel,
        conv,
        heatmap,
        axis,
        cost,
    ) = await _gather_aggregates(session, now, since, user_id)

    # Date range indicator for the frontend — UTC ISO strings so the
    # client renders whatever local representation it prefers. Lifetime
    # surfaces ``from: null``.
    range_from = since.isoformat() if since is not None else None
    payload = StatsAggregateResponse(
        window=window.value,
        generated_at=now.isoformat(),
        range_from=range_from,
        range_to=now.isoformat(),
        headline=headline,
        week=week,
        score_hist=score_hist,
        tier_over_time=tier_ot,
        funnel=funnel,
        conversion_trend=conv,
        hour_heatmap=heatmap,
        axis_distributions=_axis_map(axis),
        cost_trend=cost,
        cached=False,
    )
    _STATS_AGG_CACHE.set(cache_key, payload.model_dump(mode="json"))
    return payload


async def _gather_aggregates(
    session: AsyncSession,
    now: datetime,
    since: datetime | None,
    user_id: str,
) -> tuple[
    StatsHeadline,
    StatsWeekSummary,
    list[ScoreBin],
    list[TierOverTimePoint],
    list[FunnelStep],
    list[ConversionPoint],
    list[HeatmapCell],
    dict[str, list[AxisDistribution]],
    list[CostPoint],
]:
    """Run the nine aggregate queries concurrently on separate connections.

    MT-511: every helper now takes ``user_id`` so the fan-out is per
    tenant. SQLAlchemy's ``AsyncSession`` serialises ``execute`` calls
    through a single connection; we pull the bind engine off the
    session and open one fresh ``AsyncConnection`` per task for true
    concurrency. On a test session backed by an AsyncMock the bind is
    absent, and we fall back to sequential execution on the fake
    session — tests don't care about latency and the mocks dispatch by
    SQL fingerprint anyway.
    """
    bind = getattr(session, "bind", None)
    if bind is None or not hasattr(bind, "connect"):
        # Test / mocked session: sequential execute calls on the same
        # fake object. The mock dispatches by SQL fingerprint so order
        # doesn't matter.
        headline = await _fetch_headline(session, now, user_id)
        week = await _fetch_week_summary(session, now, user_id)
        score_hist = await _fetch_score_hist(session, since, user_id)
        tier_ot = await _fetch_tier_over_time(session, now, since, user_id)
        funnel = await _fetch_funnel(session, since, user_id)
        conv = await _fetch_conversion_trend(session, now, user_id)
        heatmap = await _fetch_hour_heatmap(session, since, user_id)
        axis = await _fetch_axis_distributions(session, since, user_id)
        cost = await _fetch_cost_trend(session, since, user_id)
        return (
            headline,
            week,
            score_hist,
            tier_ot,
            funnel,
            conv,
            heatmap,
            axis,
            cost,
        )

    # Production path: nine concurrent connections. SQLAlchemy's
    # ``AsyncEngine.connect()`` returns a context manager that hands
    # back an ``AsyncConnection`` compatible with ``execute`` — the
    # same surface the helpers call on the session, so the helpers
    # don't need to be rewritten.
    async def _run_headline() -> StatsHeadline:
        async with bind.connect() as conn:
            return await _fetch_headline(conn, now, user_id)

    async def _run_week() -> StatsWeekSummary:
        async with bind.connect() as conn:
            return await _fetch_week_summary(conn, now, user_id)

    async def _run_score_hist() -> list[ScoreBin]:
        async with bind.connect() as conn:
            return await _fetch_score_hist(conn, since, user_id)

    async def _run_tier_ot() -> list[TierOverTimePoint]:
        async with bind.connect() as conn:
            return await _fetch_tier_over_time(conn, now, since, user_id)

    async def _run_funnel() -> list[FunnelStep]:
        async with bind.connect() as conn:
            return await _fetch_funnel(conn, since, user_id)

    async def _run_conv() -> list[ConversionPoint]:
        async with bind.connect() as conn:
            return await _fetch_conversion_trend(conn, now, user_id)

    async def _run_heatmap() -> list[HeatmapCell]:
        async with bind.connect() as conn:
            return await _fetch_hour_heatmap(conn, since, user_id)

    async def _run_axis() -> dict[str, list[AxisDistribution]]:
        async with bind.connect() as conn:
            return await _fetch_axis_distributions(conn, since, user_id)

    async def _run_cost() -> list[CostPoint]:
        async with bind.connect() as conn:
            return await _fetch_cost_trend(conn, since, user_id)

    results = await asyncio.gather(
        _run_headline(),
        _run_week(),
        _run_score_hist(),
        _run_tier_ot(),
        _run_funnel(),
        _run_conv(),
        _run_heatmap(),
        _run_axis(),
        _run_cost(),
    )
    return (
        cast("StatsHeadline", results[0]),
        cast("StatsWeekSummary", results[1]),
        cast("list[ScoreBin]", results[2]),
        cast("list[TierOverTimePoint]", results[3]),
        cast("list[FunnelStep]", results[4]),
        cast("list[ConversionPoint]", results[5]),
        cast("list[HeatmapCell]", results[6]),
        cast("dict[str, list[AxisDistribution]]", results[7]),
        cast("list[CostPoint]", results[8]),
    )


def _axis_map(
    raw: dict[str, list[AxisDistribution]],
) -> dict[str, list[AxisDistribution]]:
    """Ensure every axis key is present in the response, even if empty.

    The frontend renders one chart per axis regardless of the incoming
    shape; a missing key would turn into a render-time TypeError. Keeping
    the defaulting here (rather than in Pydantic) means the response
    schema stays a plain dict.
    """
    keys = ("role_fit", "stack_match", "ai_depth", "salary_potential", "growth")
    return {k: raw.get(k, []) for k in keys}


# Re-exports for tests that want to clear the cache between runs —
# mirrors the pattern already used by ``api.routes.jobs`` (``_LIST_CACHE``,
# ``_STATS_CACHE``, ``_FACETS_CACHE``).
__all__ = ["_STATS_AGG_CACHE", "StatsWindow", "router"]
