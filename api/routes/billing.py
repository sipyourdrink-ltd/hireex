"""Authenticated billing routes — checkout + customer portal (MT-09).

Two thin handlers calling the Lemon Squeezy provider client:

* ``POST /billing/checkout`` — body ``{"plan_or_topup": "..."}`` →
  ``{"url": "..."}``. Auth required. Plus / Pro plan slugs and the
  three top-up tokens (``topup_5`` / ``topup_10`` / ``topup_25``) are
  the accepted values; the dispatcher inside
  ``core.billing.lemonsqueezy`` validates the token and looks up the
  LS variant id.
* ``POST /billing/portal`` — body ``{}`` → ``{"url": "..."}``.
  Auth required. 409s if the user has no ``billing_customer_id`` yet
  (the UI hides the button in that case but the server enforces).
* ``GET  /billing/referral`` — MT-927: this user's referral status —
  invite slug + qualified count + 3-of-N progress.
* ``POST /billing/referral/redeem`` — MT-927: invitee-side redemption
  for a ``/invite/<code>`` slug; idempotent.

Routes are deliberately thin — there is no SQL here beyond the
``current_user`` upsert ``get_current_user`` already does. All LS
glue lives in ``core/billing/lemonsqueezy.py``.
"""

from __future__ import annotations

import logging
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, status
import httpx
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from api.dependencies import get_db
from api.deps.auth import CurrentUser
from core.billing import lemonsqueezy as ls
from core.growth import referrals as growth_referrals
from core.growth.quarterly_pro_offer import (
    QuarterlyOffer,
    get_active_offer,
    is_user_eligible,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/billing", tags=["billing"])


# Closed enum on the Pydantic side: anything outside the accepted
# tokens 422s before the LS client is invoked.
PlanOrTopup = Literal[
    "plus",
    "pro",
    "nerd_pack",
    "topup_5",
    "topup_10",
    "topup_25",
    "topup_50",
]


class CheckoutIn(BaseModel):
    """Body shape for ``POST /billing/checkout``."""

    plan_or_topup: PlanOrTopup = Field(
        description="Plan slug ('plus' | 'pro') or a top-up token "
        "('topup_5' | 'topup_10' | 'topup_25').",
    )
    return_url: str | None = Field(
        default=None,
        description="Optional override for the post-checkout redirect.",
    )


class CheckoutOut(BaseModel):
    """Response shape for ``POST /billing/checkout``."""

    url: str


class PortalIn(BaseModel):
    """Body shape for ``POST /billing/portal`` — empty by design."""

    return_url: str | None = Field(default=None)


class PortalOut(BaseModel):
    """Response shape for ``POST /billing/portal``."""

    url: str


@router.post("/checkout")
async def checkout(
    payload: CheckoutIn,
    current_user: CurrentUser,
) -> CheckoutOut:
    """Create a Lemon Squeezy hosted-checkout session for ``current_user``.

    Returns:
        ``{url}`` — clients ``window.location.assign`` to it. The LS
        page handles tax, currency, card collection, and the
        post-payment redirect.

    Raises:
        HTTPException(409): User attempted to pay for the plan they
            already have (e.g. clicking "Upgrade to Plus" while
            ``users.plan == 'plus'``). Pure-money guard; LS would
            accept the duplicate sub but it's a UX surprise.
        HTTPException(503): LS API returned a non-2xx, or local config
            is missing the variant id (seed script not run).
    """
    same_plan = (
        payload.plan_or_topup in {"plus", "pro"}
        and current_user.plan == payload.plan_or_topup
    )
    if same_plan:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"Already on the {payload.plan_or_topup} plan.",
        )
    # MT-881: block cross-plan checkout while a paid subscription is active.
    # LS happily mints a second subscription and bills both — the guard is ours.
    cross_plan = (
        current_user.plan in {"plus", "pro"}
        and payload.plan_or_topup in {"plus", "pro"}
        and current_user.plan != payload.plan_or_topup
        and bool(getattr(current_user, "billing_subscription_id", None))
    )
    if cross_plan:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"You're already on the {current_user.plan} plan. "
            "Use the Manage Billing portal to switch plans — "
            "that cancels your current sub.",
        )
    # MT-51: addon already active — same UX guardrail as the plan check.
    if payload.plan_or_topup == "nerd_pack" and bool(
        getattr(current_user, "has_nerd_pack", False)
    ):
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "Nerd Pack is already active on your account.",
        )
    try:
        url = await ls.create_checkout_session(
            user=current_user,
            plan_or_topup=payload.plan_or_topup,
            return_url=payload.return_url,
        )
    except ValueError as exc:
        # Missing variant id, unknown plan, or LS returned no URL —
        # surface as 503 (server config), not 422 (caller error).
        logger.warning(
            "billing.checkout.config_error user=%s err=%s",
            current_user.id,
            exc,
        )
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "LS variant IDs missing in app_settings — run "
            "scripts/seed_lemonsqueezy.py with LS_VARIANT_PLUS, etc. env vars set.",
        ) from exc
    except httpx.HTTPError as exc:
        logger.exception(
            "billing.checkout.upstream_error user=%s",
            current_user.id,
        )
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY,
            "Lemon Squeezy unreachable — try again.",
        ) from exc
    return CheckoutOut(url=url)


@router.post("/portal")
async def portal(
    payload: PortalIn,
    current_user: CurrentUser,
) -> PortalOut:
    """Return the LS customer-portal URL for ``current_user``.

    The portal lets users manage card, cancel, or download invoices;
    the LS UI does the work. We just hand back the (one-time) URL.

    Raises:
        HTTPException(409): User has no LS customer yet — the upgrade
            click hasn't completed. UI hides the button in that state
            but we enforce on the server too.
    """
    if not current_user.billing_customer_id:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "No active subscription yet — upgrade first.",
        )
    try:
        url = await ls.create_portal_session(
            user=current_user,
            return_url=payload.return_url,
        )
    except ValueError as exc:
        # Defensive: ``billing_customer_id`` was set but LS no longer
        # has the customer — treat as 502 (upstream surprise).
        logger.warning(
            "billing.portal.bad_customer user=%s err=%s",
            current_user.id,
            exc,
        )
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY,
            "Customer record not found upstream.",
        ) from exc
    except httpx.HTTPError as exc:
        logger.exception(
            "billing.portal.upstream_error user=%s",
            current_user.id,
        )
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY,
            "Lemon Squeezy unreachable — try again.",
        ) from exc
    return PortalOut(url=url)


# ---------------------------------------------------------------------
# MT-927: referral program — issue + redeem invite codes.
# ---------------------------------------------------------------------
class ReferralStatusOut(BaseModel):
    """Response shape for ``GET /billing/referral``."""

    invite_code: str
    qualified_count: int
    threshold: int
    invitee_wallet_cents: int


@router.get("/referral", response_model=ReferralStatusOut)
async def referral_status(
    session: Annotated[AsyncSession, Depends(get_db)],
    current_user: CurrentUser,
) -> ReferralStatusOut:
    """Return the user's invite slug + 3-of-N progress."""
    code = await growth_referrals.get_or_issue_code(session, current_user.id)
    count = await growth_referrals.count_qualified(session, current_user.id)
    await session.commit()
    return ReferralStatusOut(
        invite_code=code,
        qualified_count=count,
        threshold=growth_referrals.QUALIFY_THRESHOLD,
        invitee_wallet_cents=growth_referrals.INVITEE_WALLET_CENTS,
    )


class ReferralRedeemIn(BaseModel):
    """Body shape for ``POST /billing/referral/redeem``."""

    invite_code: str = Field(min_length=4, max_length=32)


class ReferralRedeemOut(BaseModel):
    """Response shape for ``POST /billing/referral/redeem``."""

    recorded: bool


@router.post("/referral/redeem", response_model=ReferralRedeemOut)
async def referral_redeem(
    payload: ReferralRedeemIn,
    session: Annotated[AsyncSession, Depends(get_db)],
    current_user: CurrentUser,
) -> ReferralRedeemOut:
    """Record an invitee → inviter pairing (idempotent).

    Returns ``recorded=True`` when a fresh row landed; ``False`` when
    the slug is unknown, the code matches the caller's own slug
    (self-referral), or a row already exists for this invitee.
    """
    landed = await growth_referrals.record_referral(
        session,
        invite_code=payload.invite_code,
        invitee_id=current_user.id,
    )
    await session.commit()
    return ReferralRedeemOut(recorded=landed)


# ---------------------------------------------------------------------
# MT-929: quarterly Pro offer surface — eligibility + banner copy.
# ---------------------------------------------------------------------
class QuarterlyOfferOut(BaseModel):
    """Response shape for ``GET /billing/quarterly-offer``."""

    is_eligible: bool
    discount_pct: int
    banner_copy: str | None


@router.get("/quarterly-offer", response_model=QuarterlyOfferOut)
async def quarterly_offer(
    session: Annotated[AsyncSession, Depends(get_db)],
    current_user: CurrentUser,
) -> QuarterlyOfferOut:
    """Return whether ``current_user`` should see the quarterly Pro toggle.

    The /pricing page polls this endpoint to decide whether to render
    the "Pay quarterly, save 25%" banner. ``is_eligible=False`` ⇒ the
    monthly Pro card renders without the cycle toggle.
    """
    offer: QuarterlyOffer | None = await get_active_offer(session)
    eligible = await is_user_eligible(session, current_user.id)
    return QuarterlyOfferOut(
        is_eligible=eligible and offer is not None,
        discount_pct=offer.discount_pct if offer else 0,
        banner_copy=offer.banner_copy if offer else None,
    )
