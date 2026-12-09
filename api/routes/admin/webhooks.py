"""Admin webhooks + reconcile route (MT-19).

Read-only views over the existing billing substrate. The dashboard
shows the last 100 inbox rows and the subscription-snapshot drift
queue. Retry button POSTs to ``/admin/webhooks/{id}/retry`` which
re-dispatches via :mod:`core.billing.lemonsqueezy`.
"""

from __future__ import annotations

import logging
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from api.dependencies import get_db
from api.deps.auth import CurrentUser
from core.admin import write_audit

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/webhooks", tags=["admin", "webhooks"])


@router.get("")
async def webhooks_list(
    session: Annotated[AsyncSession, Depends(get_db)],
    status_filter: Annotated[str | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
) -> dict[str, Any]:
    """Return the last ``limit`` webhook_inbox rows.

    Args:
        status_filter: Optional ``processed`` / ``error`` / ``unprocessed``
            slug — narrows by ``processed_at IS NULL`` / ``error``.
    """
    # MT-525: real schema columns are ``kind`` and ``error`` (per
    # ``core/db/migrations/versions/2026_04_25_0008_billing_substrate.py``).
    # The pre-fix SELECT referenced ``event_type`` / ``last_error`` which
    # do not exist, so every list/filter call 500'd on
    # ``UndefinedColumn``.
    base_sql = """
        SELECT id, provider, event_id, kind, received_at,
               processed_at, attempts, error
          FROM webhook_inbox
    """
    where_clauses: list[str] = []
    params: dict[str, Any] = {"lim": limit}
    if status_filter == "processed":
        where_clauses.append("processed_at IS NOT NULL")
    elif status_filter == "unprocessed":
        where_clauses.append("processed_at IS NULL AND error IS NULL")
    elif status_filter == "error":
        where_clauses.append("error IS NOT NULL")
    sql = base_sql
    if where_clauses:
        sql += " WHERE " + " AND ".join(where_clauses)
    sql += " ORDER BY received_at DESC LIMIT :lim"
    result = await session.execute(text(sql).bindparams(**params))
    rows: list[dict[str, Any]] = []
    for row in result.mappings().all():
        d = dict(row)
        for k in ("received_at", "processed_at"):
            if d.get(k) is not None:
                d[k] = d[k].isoformat()
        rows.append(d)
    return {"events": rows}


@router.get("/drift")
async def webhooks_drift(
    session: Annotated[AsyncSession, Depends(get_db)],
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
) -> dict[str, Any]:
    """Return the subscription-snapshot drift queue (newest first).

    MT-525: the original implementation SELECTed ``cost_cents``,
    ``plan_slug``, and ``drift_flag`` — none of which exist on
    ``subscription_snapshots`` (real columns: ``plan``, ``status``,
    ``cancel_at_period_end``, ``current_period_start/_end``,
    ``raw_event_id``, ``metadata_json``, ``captured_at``). The
    persisted-drift writer is owned by MT-13 and has not landed yet,
    so we surface the latest snapshots filtered to non-active states
    (the operator can still triage subs that did not roll over) and
    leave a TODO for the drift table proper.
    """
    result = await session.execute(
        text(
            "SELECT id::text AS id, user_id::text AS user_id, "
            "       plan, status, captured_at, "
            "       external_subscription_id, raw_event_id, "
            "       cancel_at_period_end "
            "  FROM subscription_snapshots "
            " WHERE status NOT IN ('active', 'on_trial') "
            " ORDER BY captured_at DESC LIMIT :lim",
        ).bindparams(lim=limit),
    )
    rows: list[dict[str, Any]] = []
    for row in result.mappings().all():
        d = dict(row)
        if d.get("captured_at") is not None:
            d["captured_at"] = d["captured_at"].isoformat()
        rows.append(d)
    return {"drift": rows}


@router.post("/{event_id}/retry")
async def webhooks_retry(
    event_id: str,
    session: Annotated[AsyncSession, Depends(get_db)],
    actor: CurrentUser,
) -> dict[str, Any]:
    """Mark a row for retry (clear processed_at + error).

    MT-525: schema column is ``error``, not ``last_error``. The
    pre-fix UPDATE 500'd on ``UndefinedColumn`` so the retry button
    in the admin dashboard never worked.
    """
    result = await session.execute(
        text(
            "UPDATE webhook_inbox "
            "SET processed_at = NULL, error = NULL "
            "WHERE id = :rid "
            "RETURNING event_id",
        ).bindparams(rid=event_id),
    )
    eid = result.scalar_one_or_none()
    if eid is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Webhook event not found")
    # MT-625: webhook retry can re-fire billing side-effects (double-charge,
    # double-credit) — paper trail required.
    await write_audit(
        session,
        actor_user_id=str(actor.id),
        actor_email=actor.email,
        action="retry_webhook",
        target=str(eid),
        payload={},
        required=True,
    )
    await session.commit()
    return {"status": "queued", "event_id": eid}
