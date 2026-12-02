"""Admin growth-campaign toggles (MT-927/928/929).

Single ``/admin/growth`` surface that lets the operator flip each
campaign on / off without a redeploy:

* ``GET  /admin/growth``                    — read all flags + active
                                               quarterly offer copy.
* ``POST /admin/growth/flag``               — set a single flag value.
* ``POST /admin/growth/quarterly-offer``    — toggle the active offer
                                               banner + discount.

All routes are gated by :func:`require_ultra_admin` — flipping a
campaign on can land emails or change the price-rendering pipeline,
so the gate matches the rest of the destructive admin surface.
"""

from __future__ import annotations

import logging
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from api.dependencies import get_db
from api.deps.admin import require_ultra_admin
from core.admin import write_audit
from core.db.models import User
from core.growth._flags import (
    GROWTH_FLAG_KEYS,
    is_feature_enabled,
    set_feature_enabled,
)
from core.growth.quarterly_pro_offer import get_active_offer, set_offer_active

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/growth", tags=["admin", "growth"])


@router.get("")
async def growth_status(
    session: Annotated[AsyncSession, Depends(get_db)],
    actor: Annotated[User, Depends(require_ultra_admin)],
) -> dict[str, Any]:
    """Return the current flag state + active quarterly offer.

    Used by the admin UI to render the three on/off pills + the
    quarterly banner editor.
    """
    del actor  # gate-only; not used in body.
    flags = {key: await is_feature_enabled(session, key) for key in GROWTH_FLAG_KEYS}
    offer = await get_active_offer(session)
    return {
        "flags": flags,
        "quarterly_offer": (
            None
            if offer is None
            else {
                "slug": offer.slug,
                "is_active": offer.is_active,
                "discount_pct": offer.discount_pct,
                "banner_copy": offer.banner_copy,
                "updated_at": offer.updated_at.isoformat(),
            }
        ),
    }


class _FlagIn(BaseModel):
    """Body of ``POST /admin/growth/flag``."""

    key: str = Field(description="Feature flag key (whitelisted).")
    enabled: bool = Field(description="New flag value.")


@router.post("/flag")
async def growth_set_flag(
    payload: _FlagIn,
    session: Annotated[AsyncSession, Depends(get_db)],
    actor: Annotated[User, Depends(require_ultra_admin)],
) -> dict[str, Any]:
    """Flip a single growth feature flag.

    Raises:
        HTTPException(400): unknown flag key.
    """
    if payload.key not in GROWTH_FLAG_KEYS:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            f"Unknown growth flag {payload.key!r}.",
        )
    await set_feature_enabled(
        session,
        payload.key,
        payload.enabled,
        actor_user_id=actor.id,
    )
    await write_audit(
        session,
        actor_user_id=str(actor.id),
        actor_email=actor.email,
        action="admin.growth.flag",
        target=payload.key,
        payload={"enabled": payload.enabled},
    )
    await session.commit()
    return {"ok": True, "key": payload.key, "enabled": payload.enabled}


class _QuarterlyOfferIn(BaseModel):
    """Body of ``POST /admin/growth/quarterly-offer``."""

    is_active: bool = Field(description="Toggle the active state.")
    slug: str = Field(
        default="pro_quarterly_25",
        description="Offer slug — defaults to the seeded row.",
    )


@router.post("/quarterly-offer")
async def growth_quarterly_offer(
    payload: _QuarterlyOfferIn,
    session: Annotated[AsyncSession, Depends(get_db)],
    actor: Annotated[User, Depends(require_ultra_admin)],
) -> dict[str, Any]:
    """Flip the quarterly Pro offer's ``is_active`` flag.

    Raises:
        HTTPException(404): unknown offer slug.
    """
    try:
        await set_offer_active(
            session,
            is_active=payload.is_active,
            actor_user_id=actor.id,
            slug=payload.slug,
        )
    except ValueError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    await write_audit(
        session,
        actor_user_id=str(actor.id),
        actor_email=actor.email,
        action="admin.growth.quarterly_offer",
        target=payload.slug,
        payload={"is_active": payload.is_active},
    )
    await session.commit()
    return {"ok": True, "slug": payload.slug, "is_active": payload.is_active}


__all__ = ["router"]
