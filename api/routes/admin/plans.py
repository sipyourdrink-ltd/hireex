"""Admin plans route — DB-backed read + write surface (MT-40).

Endpoints:

* ``GET /admin/plans``           — effective plan values (DB overrides applied).
* ``PUT /admin/plans/{slug}``    — upsert one plan row; ultra-admin only.
  Validates numeric constraints, writes audit row, invalidates the
  in-process cache so the change is reflected on the next request.
"""

from __future__ import annotations

import logging
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from api.dependencies import get_db
from api.deps.admin import require_ultra_admin
from core.admin import write_audit
from core.billing.plans import (
    DEFAULT_PLANS,
    get_all_plans,
    invalidate_plan_cache,
)
from core.db.models import User

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/plans", tags=["admin", "plans"])

_VALID_SLUGS = frozenset(DEFAULT_PLANS.keys())


@router.get("")
async def plans_get(
    session: Annotated[AsyncSession, Depends(get_db)],
) -> dict[str, Any]:
    """Return the effective plan values (DB overrides merged over defaults)."""
    effective = await get_all_plans(session)
    return {
        "plans": {
            slug: {
                "price_cents": entry.price_cents,
                "queries_max": entry.queries_max,
                "runs_per_day": entry.runs_per_day,
                "ranked_jobs_per_day": entry.ranked_jobs_per_day,
                "agents": entry.agents,
                "advanced_edit": entry.advanced_edit,
                "retention_days": entry.retention_days,
                "monthly_credit_cents": entry.monthly_credit_cents,
            }
            for slug, entry in effective.items()
        },
    }


class _PlanUpdateIn(BaseModel):
    """Body of ``PUT /admin/plans/{slug}``."""

    price_cents: int = Field(..., ge=0)
    queries_max: int | None = Field(default=None, ge=1)
    runs_per_day: int = Field(..., ge=1)
    ranked_jobs_per_day: int | None = Field(default=None, ge=1)
    agents: bool
    advanced_edit: str = Field(..., pattern=r"^(true|false|partial)$")
    retention_days: int = Field(..., ge=1)
    monthly_credit_cents: int = Field(..., ge=0)

    @field_validator("advanced_edit")
    @classmethod
    def _valid_advanced_edit(cls, v: str) -> str:
        if v not in {"true", "false", "partial"}:
            raise ValueError("must be 'true', 'false', or 'partial'")
        return v


@router.put("/{slug}")
async def plans_update(
    slug: str,
    payload: _PlanUpdateIn,
    session: Annotated[AsyncSession, Depends(get_db)],
    actor: Annotated[User, Depends(require_ultra_admin)],
) -> dict[str, Any]:
    """Upsert one plan row in ``pricing_config`` (ultra-admin only).

    Validates all numeric constraints server-side (the Pydantic model
    already enforces them at parse time). Invalidates the in-process
    plan cache so the change takes effect on the next request.
    """
    if slug not in _VALID_SLUGS:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            f"Unknown plan slug '{slug}'; valid slugs: {sorted(_VALID_SLUGS)}",
        )
    await session.execute(
        text(
            "INSERT INTO pricing_config "
            "(slug, price_cents, queries_max, runs_per_day, "
            "ranked_jobs_per_day, agents, advanced_edit, "
            "retention_days, monthly_credit_cents, "
            "updated_at, updated_by) "
            "VALUES (:slug, :price_cents, :queries_max, :runs_per_day, "
            ":ranked_jobs_per_day, :agents, :advanced_edit, "
            ":retention_days, :monthly_credit_cents, "
            "now(), :actor) "
            "ON CONFLICT (slug) DO UPDATE SET "
            "    price_cents          = EXCLUDED.price_cents, "
            "    queries_max          = EXCLUDED.queries_max, "
            "    runs_per_day         = EXCLUDED.runs_per_day, "
            "    ranked_jobs_per_day  = EXCLUDED.ranked_jobs_per_day, "
            "    agents               = EXCLUDED.agents, "
            "    advanced_edit        = EXCLUDED.advanced_edit, "
            "    retention_days       = EXCLUDED.retention_days, "
            "    monthly_credit_cents = EXCLUDED.monthly_credit_cents, "
            "    updated_at           = now(), "
            "    updated_by           = EXCLUDED.updated_by",
        ).bindparams(
            slug=slug,
            price_cents=payload.price_cents,
            queries_max=payload.queries_max,
            runs_per_day=payload.runs_per_day,
            ranked_jobs_per_day=payload.ranked_jobs_per_day,
            agents=payload.agents,
            advanced_edit=payload.advanced_edit,
            retention_days=payload.retention_days,
            monthly_credit_cents=payload.monthly_credit_cents,
            actor=str(actor.id),
        ),
    )
    # MT-625: pricing config writes drive billable state; paper trail required.
    await write_audit(
        session,
        actor_user_id=str(actor.id),
        actor_email=actor.email,
        action="update_plan",
        target=slug,
        payload={
            "price_cents": payload.price_cents,
            "runs_per_day": payload.runs_per_day,
            "monthly_credit_cents": payload.monthly_credit_cents,
        },
        required=True,
    )
    await session.commit()
    invalidate_plan_cache()
    return {"status": "ok", "slug": slug}
