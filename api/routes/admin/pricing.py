"""Admin pricing config route — DB-backed read + partial update (MT-44).

Endpoints
---------
* ``GET /admin/pricing``             — full pricing_config table keyed by plan slug.
* ``PATCH /admin/pricing/{plan_name}`` — partial update; validates, persists, writes
  audit row to pricing_config_audit, invalidates plan cache.

Both routes sit under the ``Depends(require_admin)`` mount applied in
:mod:`api.main`; writes additionally gate on :func:`require_ultra_admin`.
"""

from __future__ import annotations

import json
import logging
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from api.dependencies import get_db
from api.deps.admin import require_ultra_admin
from core.billing.plans import DEFAULT_PLANS, invalidate_plan_cache
from core.db.models import User

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/pricing", tags=["admin", "pricing"])

_VALID_SLUGS: frozenset[str] = frozenset(DEFAULT_PLANS.keys())

# Columns returned on GET — mirrors pricing_config table exactly.
_SELECT_COLS = (
    "slug, price_cents, queries_max, runs_per_day, ranked_jobs_per_day, "
    "agents, advanced_edit, retention_days, monthly_credit_cents, "
    "updated_at, updated_by"
)


@router.get("")
async def pricing_get(
    session: Annotated[AsyncSession, Depends(get_db)],
) -> dict[str, Any]:
    """Return the full pricing_config table keyed by plan slug.

    Merges DB rows over DEFAULT_PLANS so a missing row still returns the
    constant default (boot-safety: table might be empty on a fresh DB).

    Args:
        session: Per-request async DB session.

    Returns:
        ``{"plans": {slug: {...columns...}}}`` with all known plan slugs.
    """
    result = await session.execute(
        text(f"SELECT {_SELECT_COLS} FROM pricing_config ORDER BY slug"),
    )
    rows: dict[str, dict[str, Any]] = {
        r["slug"]: dict(r) for r in result.mappings().all()
    }

    plans: dict[str, dict[str, Any]] = {}
    for slug, plan in DEFAULT_PLANS.items():
        db_row = rows.get(slug)
        if db_row:
            row = {k: v for k, v in db_row.items() if k != "slug"}
            if row.get("updated_at"):
                row["updated_at"] = row["updated_at"].isoformat()
        else:
            row = {
                "price_cents": plan.price_cents,
                "queries_max": plan.queries_max,
                "runs_per_day": plan.runs_per_day,
                "ranked_jobs_per_day": plan.ranked_jobs_per_day,
                "agents": plan.agents,
                "advanced_edit": plan.advanced_edit,
                "retention_days": plan.retention_days,
                "monthly_credit_cents": plan.monthly_credit_cents,
                "updated_at": None,
                "updated_by": None,
            }
        plans[slug] = row

    return {"plans": plans}


class _PlanPatch(BaseModel):
    """Partial-update body for ``PATCH /admin/pricing/{plan_name}``.

    All fields are optional — omitted fields keep their current DB value.
    Present fields must still satisfy the same constraints as the table CHECK.
    """

    price_cents: int | None = Field(default=None, ge=0)
    queries_max: int | None = Field(default=None, ge=1)
    runs_per_day: int | None = Field(default=None, ge=1)
    ranked_jobs_per_day: int | None = Field(default=None, ge=1)
    agents: bool | None = None
    advanced_edit: str | None = Field(
        default=None,
        pattern=r"^(true|false|partial)$",
    )
    retention_days: int | None = Field(default=None, ge=1)
    monthly_credit_cents: int | None = Field(default=None, ge=0)

    @field_validator("advanced_edit")
    @classmethod
    def _valid_advanced_edit(cls, v: str | None) -> str | None:
        if v is not None and v not in {"true", "false", "partial"}:
            raise ValueError("must be 'true', 'false', or 'partial'")
        return v


@router.patch("/{plan_name}")
async def pricing_patch(
    plan_name: str,
    payload: _PlanPatch,
    session: Annotated[AsyncSession, Depends(get_db)],
    actor: Annotated[User, Depends(require_ultra_admin)],
) -> dict[str, Any]:
    """Partially update one plan row and write an audit entry.

    Uses UPSERT semantics — if the plan row doesn't exist yet it will be
    inserted from DEFAULT_PLANS defaults first, then the supplied fields
    are applied. This keeps the audit trail meaningful (before_json always
    reflects the state the operator saw).

    Args:
        plan_name: Plan slug (free / plus / pro).
        payload: Partial update; only non-None fields are applied.
        session: Per-request async DB session.
        actor: Resolved ultra-admin user (from dep).

    Returns:
        ``{"status": "ok", "slug": plan_name}`` on success.

    Raises:
        HTTPException: 404 for unknown slug, 400 for constraint violations.
    """
    if plan_name not in _VALID_SLUGS:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            f"Unknown plan slug '{plan_name}'; valid: {sorted(_VALID_SLUGS)}",
        )

    # Fetch current row (may not exist yet — fall back to DEFAULT_PLANS).
    cur = await session.execute(
        text(
            f"SELECT {_SELECT_COLS} FROM pricing_config WHERE slug = :slug"
        ).bindparams(slug=plan_name),
    )
    existing = cur.mappings().one_or_none()

    if existing:
        before: dict[str, Any] = {
            k: v
            for k, v in existing.items()
            if k not in ("slug", "updated_at", "updated_by")
        }
    else:
        default = DEFAULT_PLANS[plan_name]
        before = {
            "price_cents": default.price_cents,
            "queries_max": default.queries_max,
            "runs_per_day": default.runs_per_day,
            "ranked_jobs_per_day": default.ranked_jobs_per_day,
            "agents": default.agents,
            "advanced_edit": default.advanced_edit,
            "retention_days": default.retention_days,
            "monthly_credit_cents": default.monthly_credit_cents,
        }

    # Merge supplied fields on top of before.
    after = dict(before)
    patch_data = payload.model_dump(exclude_none=True)
    after.update(patch_data)

    # Persist via UPSERT.
    await session.execute(
        text(
            "INSERT INTO pricing_config "
            "  (slug, price_cents, queries_max, runs_per_day, "
            "   ranked_jobs_per_day, agents, advanced_edit, "
            "   retention_days, monthly_credit_cents, updated_at, updated_by) "
            "VALUES "
            "  (:slug, :price_cents, :queries_max, :runs_per_day, "
            "   :ranked_jobs_per_day, :agents, :advanced_edit, "
            "   :retention_days, :monthly_credit_cents, now(), :actor) "
            "ON CONFLICT (slug) DO UPDATE SET "
            "  price_cents          = EXCLUDED.price_cents, "
            "  queries_max          = EXCLUDED.queries_max, "
            "  runs_per_day         = EXCLUDED.runs_per_day, "
            "  ranked_jobs_per_day  = EXCLUDED.ranked_jobs_per_day, "
            "  agents               = EXCLUDED.agents, "
            "  advanced_edit        = EXCLUDED.advanced_edit, "
            "  retention_days       = EXCLUDED.retention_days, "
            "  monthly_credit_cents = EXCLUDED.monthly_credit_cents, "
            "  updated_at           = now(), "
            "  updated_by           = EXCLUDED.updated_by",
        ).bindparams(
            slug=plan_name,
            price_cents=after["price_cents"],
            queries_max=after.get("queries_max"),
            runs_per_day=after["runs_per_day"],
            ranked_jobs_per_day=after.get("ranked_jobs_per_day"),
            agents=after["agents"],
            advanced_edit=after["advanced_edit"],
            retention_days=after["retention_days"],
            monthly_credit_cents=after["monthly_credit_cents"],
            actor=str(actor.id),
        ),
    )

    # Write regulatory audit trail.
    await session.execute(
        text(
            "INSERT INTO pricing_config_audit "
            "  (changed_by, plan_name, before_json, after_json) "
            "VALUES "
            "  (:changed_by, :plan_name, "
            "   CAST(:before_json AS JSONB), CAST(:after_json AS JSONB))",
        ).bindparams(
            changed_by=str(actor.id),
            plan_name=plan_name,
            before_json=json.dumps(before),
            after_json=json.dumps(after),
        ),
    )

    await session.commit()
    invalidate_plan_cache()

    return {"status": "ok", "slug": plan_name}
