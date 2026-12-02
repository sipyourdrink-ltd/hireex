"""Wallet routes (MT-16).

Four endpoints, all behind ``Depends(get_current_user)``:

* ``GET  /wallet``           — balance + monthly credit + recent calls.
* ``POST /wallet/topup``     — create a Lemon Squeezy checkout session
  for the requested top-up amount; returns the LS hosted URL.
* ``POST /wallet/quote``     — price one call (used by the model
  picker UI to render the per-option cents label).
* ``GET  /wallet/ledger``    — paginated ledger view (cursor + limit).

The Stripe top-up path lives upstream in :mod:`core.billing.lemonsqueezy`
(``order_created`` → :func:`core.billing.wallet.topup`); this route
*creates* the checkout session, the webhook *credits* the wallet.
"""

from __future__ import annotations

import logging
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from api.dependencies import get_db
from api.deps.auth import CurrentUser, get_current_user
from core.billing import lemonsqueezy as ls, wallet as wallet_ops
from core.billing.pricing import (
    CATALOG,
    PricingError,
    get_entry,
    models_for_plan,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/wallet", tags=["wallet"])


# ---------------------------------------------------------------------------
# Response models
# ---------------------------------------------------------------------------


class RecentCall(BaseModel):
    """One row from the recent ``model_calls`` view rendered on /wallet."""

    id: int
    model: str
    cost_cents_charged: int
    created_at: str


class WalletGetResponse(BaseModel):
    """Body of ``GET /wallet``."""

    balance_cents: int = 0
    monthly_credit_cents: int = 0
    # MT-567: rolling 30-day "model spend HireEx funded for you" delta.
    # Sum of (cost_cents_actual - cost_cents_charged) over the user's
    # ``model_calls`` rows in the trailing 30 days. Positive ⇒ HireEx
    # absorbed the OR rack-rate spike (the "free pass" perk); zero or
    # negative ⇒ user paid above OR cost (still fine, just not framed
    # as a savings story by the toast). The frontend throttles surface
    # to once/day per user via localStorage.
    model_spend_subsidised_cents: int = 0
    monthly_credit_resets_at: str | None = None
    pro_taster_remaining: int | None = None
    recent_calls: list[RecentCall] = Field(default_factory=list)


class TopupRequest(BaseModel):
    """Body of ``POST /wallet/topup``.

    MT-25 Lever 3: preset tiers are $5 / $10 / $25 / $50. MT-526 pinned
    the body to ``Literal[5, 10, 25, 50]`` because the LS variant fan-out
    in :func:`core.billing.lemonsqueezy._variant_for_topup` only maps
    those four amounts — every other dollar value used to 422-validate
    upstream and 400 here with an operator-only "run
    scripts/seed_lemonsqueezy.py" hint surfacing to the customer toast.

    If we ever go to true pay-what-you-want, switch this back to an
    ``int`` and add the open-priced LS variant per the ticket Option B.
    """

    amount_usd: Literal[5, 10, 25, 50]


class TopupResponse(BaseModel):
    """Body of the top-up response — hosted LS checkout URL."""

    checkout_url: str


class QuoteRequest(BaseModel):
    """Body of ``POST /wallet/quote``."""

    model: str


class QuoteResponse(BaseModel):
    """Body of the quote response."""

    model: str
    display: str
    charged_cents: int
    rack_cents: float
    markup: float
    affordable: bool
    tier_min: str
    pro_taster_remaining: int | None = None


class LedgerRow(BaseModel):
    """One ``wallet_ledger`` row rendered for the drawer."""

    id: int
    kind: str
    amount_cents: int
    balance_after_cents: int
    note: str | None
    created_at: str


class LedgerResponse(BaseModel):
    """Body of ``GET /wallet/ledger``."""

    rows: list[LedgerRow]
    next_cursor: int | None = None


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


@router.get("")
async def get_wallet(
    current_user: Annotated[CurrentUser, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_db)],
) -> WalletGetResponse:
    """Return the caller's balance + last 10 charges."""
    user = current_user
    rows = (
        (
            await session.execute(
                text(
                    """
                SELECT id, model, cost_cents_charged, created_at
                  FROM model_calls
                 WHERE user_id = :uid
                 ORDER BY created_at DESC
                 LIMIT 10
                """,
                ),
                {"uid": str(user.id)},
            )
        )
        .mappings()
        .all()
    )
    recent = [
        RecentCall(
            id=int(r["id"]),
            model=str(r["model"]),
            cost_cents_charged=int(r["cost_cents_charged"] or 0),
            created_at=str(r["created_at"]),
        )
        for r in rows
    ]
    # MT-567: 30-day cost-subsidy delta (HireEx-funded model spend).
    # Sums the per-call delta (actual - charged) across the trailing
    # 30 days of model_calls rows. Positive ⇒ HireEx absorbed the OR
    # rack-rate spike. We tolerate a missing column / table on a stale
    # DB by short-circuiting to 0 — the toast just won't fire.
    subsidy_cents = 0
    try:
        row = (
            await session.execute(
                text(
                    """
                    SELECT COALESCE(SUM(
                        COALESCE(cost_cents_actual, 0)
                        - COALESCE(cost_cents_charged, 0)
                    ), 0) AS subsidy
                      FROM model_calls
                     WHERE user_id = :uid
                       AND created_at >= NOW() - INTERVAL '30 days'
                       AND status IS NULL
                    """,
                ),
                {"uid": str(user.id)},
            )
        ).first()
        subsidy_cents = int(row[0] or 0) if row is not None else 0
    except Exception:
        logger.info("wallet.subsidy_query_failed user_id=%s", user.id)

    pro_remaining: int | None = None
    if user.plan == "plus":
        # MT-74: surface the cycle-decayed quota (matches the enforcement
        # in ``quote_call``). Reading the static ``plus_pro_taster_quota``
        # ignored MT-25's decay schedule; the UI showed "30 remaining"
        # while the wallet enforced 10 on a cycle-3 user → instant churn.
        from core.billing.wallet import _resolve_taster_quota
        from core.config import get_settings

        cfg = get_settings().billing
        used = int(getattr(user, "pro_taster_quota_used_in_cycle", 0) or 0)
        quota = _resolve_taster_quota(
            cfg,
            getattr(user, "plan_started_at", None),
        )
        pro_remaining = max(0, quota - used)

    return WalletGetResponse(
        balance_cents=int(getattr(user, "wallet_balance_cents", 0) or 0),
        monthly_credit_cents=int(
            getattr(user, "monthly_credit_cents", 0) or 0,
        ),
        monthly_credit_resets_at=(
            user.monthly_credit_resets_at.isoformat()
            if getattr(user, "monthly_credit_resets_at", None)
            else None
        ),
        pro_taster_remaining=pro_remaining,
        recent_calls=recent,
        model_spend_subsidised_cents=subsidy_cents,
    )


@router.post(
    "/topup",
    responses={
        400: {"description": "Selected top-up amount unavailable upstream."},
        404: {"description": "Billing is disabled on this deployment."},
    },
)
async def post_topup(
    payload: TopupRequest,
    current_user: Annotated[CurrentUser, Depends(get_current_user)],
) -> TopupResponse:
    """Create a Lemon Squeezy checkout session for the requested amount.

    The LS webhook ``order_created`` handler credits the wallet via
    :func:`core.billing.wallet.topup` once the customer pays. Answers
    404 "billing disabled" unless ``HIREEX_BILLING__PROVIDER=lemonsqueezy``.
    """
    from core.billing.provider import BILLING_DISABLED_DETAIL, lemonsqueezy_enabled

    if not lemonsqueezy_enabled():
        raise HTTPException(status.HTTP_404_NOT_FOUND, BILLING_DISABLED_DETAIL)
    token = f"topup_{payload.amount_usd}"
    try:
        url = await ls.create_checkout_session(current_user, token)
    except ValueError as exc:
        # MT-526: don't leak operator-facing seed hints to the customer
        # toast. The Pydantic ``Literal`` already keeps invalid amounts
        # at 422; reaching this branch means LS is mid-deploy or the
        # variant id env var is unset for the operator's store.
        logger.warning(
            "billing.topup.variant_unavailable amount=%s err=%s",
            payload.amount_usd,
            exc,
        )
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "Selected amount unavailable. Please contact support.",
        ) from exc
    return TopupResponse(checkout_url=url)


@router.post(
    "/quote",
    responses={
        400: {"description": "Unknown model slug."},
        402: {"description": "Plan-gated or Pro-taster quota exhausted."},
    },
)
async def post_quote(
    payload: QuoteRequest,
    current_user: Annotated[CurrentUser, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_db)],
) -> QuoteResponse:
    """Quote one call without consuming the wallet.

    Returns 402 if the caller's plan is below ``tier_min`` for the
    model, or if Plus user exhausted their Pro tasters allowance.
    """
    try:
        entry = get_entry(payload.model)
    except PricingError as exc:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            str(exc),
        ) from exc
    try:
        quote = await wallet_ops.quote_call(
            session=session,
            user_id=current_user.id,
            model=payload.model,
        )
    except wallet_ops.PlanGated as exc:
        raise HTTPException(
            status.HTTP_402_PAYMENT_REQUIRED,
            {"error": "plan_gated", "tier_min": entry.tier_min},
        ) from exc
    except wallet_ops.PlanCapExceeded as exc:
        raise HTTPException(
            status.HTTP_402_PAYMENT_REQUIRED,
            {"error": "plus_pro_taster_quota"},
        ) from exc
    return QuoteResponse(
        model=payload.model,
        display=entry.display,
        charged_cents=quote.charged_cents,
        rack_cents=quote.rack_cents,
        markup=quote.markup,
        affordable=quote.affordable,
        tier_min=quote.tier_min,
        pro_taster_remaining=quote.pro_taster_remaining,
    )


@router.get("/ledger")
async def get_ledger(
    current_user: Annotated[CurrentUser, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_db)],
    cursor: Annotated[int | None, Query(ge=0)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> LedgerResponse:
    """Paginated ``wallet_ledger`` view, newest first."""
    if cursor is None:
        sql = text(
            """
            SELECT id, kind, amount_cents, balance_after_cents,
                   note, created_at
              FROM wallet_ledger
             WHERE user_id = :uid
             ORDER BY id DESC
             LIMIT :lim
            """,
        )
        params: dict[str, Any] = {"uid": str(current_user.id), "lim": limit + 1}
    else:
        sql = text(
            """
            SELECT id, kind, amount_cents, balance_after_cents,
                   note, created_at
              FROM wallet_ledger
             WHERE user_id = :uid
               AND id < :cursor
             ORDER BY id DESC
             LIMIT :lim
            """,
        )
        params = {
            "uid": str(current_user.id),
            "cursor": cursor,
            "lim": limit + 1,
        }
    rows = (await session.execute(sql, params)).mappings().all()
    overflow = len(rows) > limit
    sliced = rows[:limit]
    parsed = [
        LedgerRow(
            id=int(r["id"]),
            kind=str(r["kind"]),
            amount_cents=int(r["amount_cents"]),
            balance_after_cents=int(r["balance_after_cents"]),
            note=r["note"],
            created_at=str(r["created_at"]),
        )
        for r in sliced
    ]
    next_cursor = parsed[-1].id if overflow and parsed else None
    return LedgerResponse(rows=parsed, next_cursor=next_cursor)


# Side-channel: the model picker reads this to render the option list
# with prices baked in. Same shape as ``/wallet/quote`` but rendered
# server-side so the client has no chance of disagreeing with the
# catalog.
class CatalogEntry(BaseModel):
    """One catalog option exposed to the picker."""

    model: str
    display: str
    tier_min: str
    charged_cents: int


class CatalogResponse(BaseModel):
    """Body of ``GET /wallet/models`` — catalog filtered by plan."""

    options: list[CatalogEntry]


@router.get("/models")
async def list_models_for_plan(
    current_user: Annotated[CurrentUser, Depends(get_current_user)],
) -> CatalogResponse:
    """Return the catalog rows the caller's plan is allowed to invoke."""
    plan = current_user.plan or "free"
    options = [
        CatalogEntry(
            model=slug,
            display=CATALOG[slug].display,
            tier_min=CATALOG[slug].tier_min,
            charged_cents=CATALOG[slug].charged_cents_per_call,
        )
        for slug in models_for_plan(plan)
    ]
    return CatalogResponse(options=options)


__all__ = ["router"]
