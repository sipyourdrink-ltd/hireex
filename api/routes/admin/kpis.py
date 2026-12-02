"""Admin KPI surface — six tiles + 30-day series (MT-872).

``GET /admin/kpis`` returns a flat dict the ``/admin/kpis`` page
consumes for the KPI cards plus two 30-day daily-bucketed time series
(OpenRouter spend + new user signups). The handler is a thin SQL
wrapper — the existing ``/admin/dashboard`` covers the revenue tiles,
this surface focuses on growth + drain telemetry the operator needs
at a glance:

* **MAU** — distinct ``model_calls.user_id`` last 30 d.
* **Paid users** — count of ``users.plan IN ('plus','pro')``.
* **MRR** — Σ(``pricing_config.price_cents`` * paid users per plan).
* **OR daily spend** — Σ(``model_calls.cost_cents_actual``) last 24 h.
* **Drain rate** — count of ``job_scores`` rows last 24 h.
* **Free → Paid 30 d** — paid signups in the last 30 d divided by
  total signups in the same window (proxy until a dedicated
  conversion event table lands).

Admin-gated at the ``api.main`` mount via ``Depends(require_admin)``.
The audit row is best-effort so a flaky audit table never 500s the
operator's read view (mirrors ``/admin/dashboard``).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Depends
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from api.dependencies import get_db
from api.deps.auth import CurrentUser
from core.admin import write_audit

router = APIRouter(prefix="/kpis", tags=["admin", "kpis"])


_KPI_SQL = """
WITH window_30d AS (
    SELECT
        CAST(:since_30d AS timestamptz) AS since_30d,
        CAST(:since_24h AS timestamptz) AS since_24h
),
mau AS (
    SELECT COUNT(DISTINCT user_id) AS v
      FROM model_calls, window_30d
     WHERE created_at >= since_30d
),
paid AS (
    SELECT plan, COUNT(*) AS n
      FROM users
     WHERE plan IN ('plus','pro')
       AND deleted_at IS NULL
     GROUP BY plan
),
mrr AS (
    SELECT COALESCE(SUM(p.n * pc.price_cents), 0) AS v
      FROM paid p
      LEFT JOIN pricing_config pc ON pc.slug = p.plan
),
or_24h AS (
    SELECT COALESCE(SUM(cost_cents_actual), 0) AS v
      FROM model_calls, window_30d
     WHERE created_at >= since_24h
),
drain AS (
    SELECT COUNT(*) AS v
      FROM job_scores js, window_30d
     WHERE js.id IS NOT NULL
       AND COALESCE(js.created_at, NOW()) >= since_24h
),
signups AS (
    SELECT COUNT(*) AS total,
           COUNT(*) FILTER (WHERE plan IN ('plus','pro')) AS paid
      FROM users, window_30d
     WHERE created_at >= since_30d
       AND deleted_at IS NULL
)
SELECT
    (SELECT v FROM mau)::bigint     AS mau,
    (SELECT COALESCE(SUM(n),0) FROM paid)::bigint AS paid_users,
    (SELECT v FROM mrr)::bigint     AS mrr_cents,
    (SELECT v FROM or_24h)::bigint  AS or_spend_24h_cents,
    (SELECT v FROM drain)::bigint   AS drain_24h,
    (SELECT total FROM signups)::bigint AS signups_30d_total,
    (SELECT paid  FROM signups)::bigint AS signups_30d_paid
"""

# MT-961: ``:name::type`` is a SQLAlchemy bind followed by a Postgres
# typecast — asyncpg's prepared-statement parser sees the second colon
# and raises ``syntax error at or near ":"``. ``CAST(:name AS type)``
# is the equivalent ANSI form that survives the bind-rewrite step.
_OR_SERIES_SQL = """
WITH days AS (
    SELECT generate_series(
        date_trunc('day', CAST(:since AS timestamptz)),
        date_trunc('day', CAST(:until AS timestamptz)),
        interval '1 day'
    ) AS day
)
SELECT to_char(d.day, 'YYYY-MM-DD') AS day,
       COALESCE(SUM(mc.cost_cents_actual), 0)::bigint AS cents
  FROM days d
  LEFT JOIN model_calls mc
    ON date_trunc('day', mc.created_at) = d.day
   AND mc.created_at >= :since
   AND mc.created_at <  :until + interval '1 day'
 GROUP BY d.day
 ORDER BY d.day
"""

_SIGNUP_SERIES_SQL = """
WITH days AS (
    SELECT generate_series(
        date_trunc('day', CAST(:since AS timestamptz)),
        date_trunc('day', CAST(:until AS timestamptz)),
        interval '1 day'
    ) AS day
)
SELECT to_char(d.day, 'YYYY-MM-DD') AS day,
       COUNT(u.id)::bigint AS count
  FROM days d
  LEFT JOIN users u
    ON date_trunc('day', u.created_at) = d.day
   AND u.created_at >= :since
   AND u.created_at <  :until + interval '1 day'
   AND u.deleted_at IS NULL
 GROUP BY d.day
 ORDER BY d.day
"""


async def _scalars(
    session: AsyncSession,
    sql: str,
    params: dict[str, Any],
) -> dict[str, int]:
    """Run a single-row aggregate SELECT, return integer columns."""
    row = (
        await session.execute(text(sql), params)
    ).mappings().one_or_none() or {}
    return {k: int(row.get(k) or 0) for k in (
        "mau",
        "paid_users",
        "mrr_cents",
        "or_spend_24h_cents",
        "drain_24h",
        "signups_30d_total",
        "signups_30d_paid",
    )}


async def _series(
    session: AsyncSession,
    sql: str,
    params: dict[str, Any],
    value_key: str,
) -> list[dict[str, Any]]:
    """Return ``[{day: 'YYYY-MM-DD', <value_key>: int}, ...]`` rows."""
    rows = (await session.execute(text(sql), params)).mappings().all()
    return [
        {"day": r["day"], value_key: int(r.get(value_key) or 0)}
        for r in rows
    ]


@router.get("")
async def kpis_get(
    session: Annotated[AsyncSession, Depends(get_db)],
    actor: CurrentUser,
) -> dict[str, Any]:
    """Return the six KPI tile values plus two 30-day daily series.

    The conversion rate is computed in Python from the signup totals so
    the SQL stays readable and ``signups_30d_total = 0`` does not blow
    up at the DB layer with a ``DIV/0``.
    """
    now = datetime.now(UTC)
    since_30d = now - timedelta(days=30)
    since_24h = now - timedelta(hours=24)
    aggregates = await _scalars(
        session,
        _KPI_SQL,
        {"since_30d": since_30d, "since_24h": since_24h},
    )
    or_series = await _series(
        session,
        _OR_SERIES_SQL,
        {"since": since_30d, "until": now},
        value_key="cents",
    )
    signup_series = await _series(
        session,
        _SIGNUP_SERIES_SQL,
        {"since": since_30d, "until": now},
        value_key="count",
    )
    total = aggregates["signups_30d_total"]
    paid = aggregates["signups_30d_paid"]
    conv_rate = round(paid / total, 4) if total > 0 else 0.0
    payload: dict[str, Any] = {
        "mau": aggregates["mau"],
        "paid_users": aggregates["paid_users"],
        "mrr_cents": aggregates["mrr_cents"],
        "or_spend_24h_cents": aggregates["or_spend_24h_cents"],
        "drain_24h": aggregates["drain_24h"],
        "free_to_paid_30d": conv_rate,
        "signups_30d_total": total,
        "signups_30d_paid": paid,
        "or_spend_30d_series": or_series,
        "signups_30d_series": signup_series,
        "window_days": 30,
    }
    await write_audit(
        session,
        actor_user_id=str(actor.id),
        actor_email=actor.email,
        action="view_kpis",
        target=None,
        payload={"window_days": 30},
    )
    await session.commit()
    return payload
