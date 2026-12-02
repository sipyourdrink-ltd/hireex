"""Admin dashboard route — six revenue/cost tiles (MT-19).

``GET /admin/dashboard?window_days=30`` returns the aggregates the
dashboard tab renders. The handler is a thin wrapper around
:func:`core.admin.dashboard.get_dashboard_snapshot`; the SQL + 60s
TTLCache live in core/.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from api.dependencies import get_db
from api.deps.auth import CurrentUser
from core.admin import write_audit
from core.admin.dashboard import get_dashboard_snapshot, get_today_snapshot

router = APIRouter(prefix="/dashboard", tags=["admin", "dashboard"])


@router.get("")
async def dashboard_get(
    session: Annotated[AsyncSession, Depends(get_db)],
    actor: CurrentUser,
    window_days: Annotated[int, Query(ge=1, le=365)] = 30,
) -> dict[str, Any]:
    """Return the cached dashboard snapshot (60s TTL).

    MT-628: the dashboard exposes the same class of privacy-sensitive
    aggregates (MRR, paying users, wallet float, OR cost) that
    ``users_list`` audits. Polling at ~30s without a paper trail let
    an offboarded admin scrape revenue snapshots silently. The audit
    row stays best-effort (``required=False``) — we never want a
    flaky audit table to 500 the operator's read view.
    """
    snapshot = await get_dashboard_snapshot(session, window_days=window_days)
    await write_audit(
        session,
        actor_user_id=str(actor.id),
        actor_email=actor.email,
        action="view_dashboard",
        target=None,
        payload={"window_days": window_days},
    )
    await session.commit()
    return snapshot


@router.get("/today")
async def dashboard_today(
    session: Annotated[AsyncSession, Depends(get_db)],
    actor: CurrentUser,
) -> dict[str, Any]:
    """Return the MT-967 "today" status strip (5 KPI cards).

    Five cheap aggregates: ``collected_today`` (job_listings landed
    today), ``scored_today`` (job_scores written today),
    ``drain_backlog`` (job_listings with no matching score),
    ``time_to_score_p50_seconds`` (median scorer latency for today),
    and a ``by_source`` breakdown of today's ingest. Cached behind a
    30s TTL — the operator's polling cadence does not need fresher
    data and the median percentile is the heaviest read.

    Audit row is best-effort like ``/admin/dashboard`` — a flaky
    audit table never 500s the operator's read view.
    """
    snapshot = await get_today_snapshot(session)
    await write_audit(
        session,
        actor_user_id=str(actor.id),
        actor_email=actor.email,
        action="view_dashboard_today",
        target=None,
        payload=None,
    )
    await session.commit()
    return snapshot
