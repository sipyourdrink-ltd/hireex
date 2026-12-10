"""Admin dashboard route — the "today" status strip (MT-967).

``GET /admin/dashboard/today`` returns the aggregates the dashboard
tab renders. The handler is a thin wrapper around
:func:`core.admin.dashboard.get_today_snapshot`; the SQL + TTLCache
live in core/.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from api.dependencies import get_db
from api.deps.auth import CurrentUser
from core.admin import write_audit
from core.admin.dashboard import get_today_snapshot

router = APIRouter(prefix="/dashboard", tags=["admin", "dashboard"])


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

    Audit row is best-effort — a flaky audit table never 500s the
    operator's read view.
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
