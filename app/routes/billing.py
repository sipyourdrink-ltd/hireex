"""Billing API: pricing, plans, wallet, signed webhooks, and referrals.

Every route re-reads the provider configuration from ``app.state.billing``; an
absent object means ``provider="none"``, so checkout, portal, top-up, referral
redemption and webhook delivery answer ``404 billing is not configured`` and the
pricing document says why instead of showing an invented price. The webhook
route is the only unauthenticated write: it is accepted solely when the raw body
carries a valid HMAC-SHA256 signature for the configured shared secret.

The admin routes configure the plan matrix and inspect processed webhook events;
credentials themselves stay in deployment configuration and are never returned
(only whether they are present).
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from app.auth import identity, require_admin
from app.demo import require_not_demo
from app.services import billing as service
from app.services.billing import (
    SIGNATURE_HEADER,
    AdminBillingView,
    BillingAccountView,
    BillingConfig,
    BillingError,
    BillingStatus,
    PlanConfig,
    PricingView,
    ReferralView,
    WebhookEventView,
    WebhookResult,
)
from app.tables.identity import User

router = APIRouter()


class CheckoutRequest(BaseModel):
    plan_key: str = Field(min_length=1, max_length=32)


class TopupRequest(BaseModel):
    amount_cents: int = Field(gt=0, le=1_000_000)


class RedeemRequest(BaseModel):
    code: str = Field(min_length=3, max_length=64)


class PlanListRequest(BaseModel):
    plans: list[PlanConfig]


class RedirectResponse(BaseModel):
    url: str


def _config(request: Request) -> BillingConfig:
    config = getattr(request.app.state, "billing", None)
    if isinstance(config, BillingConfig):
        return config
    return BillingConfig()


def _failure(error: BillingError) -> HTTPException:
    return HTTPException(status_code=error.status_code, detail=error.detail)


def _provider(request: Request, config: BillingConfig) -> service.BillingProvider:
    transport = getattr(request.app.state, "billing_transport", None)
    try:
        return service.provider_for(config, transport=transport)
    except BillingError as error:
        raise _failure(error) from None


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


@router.get("/api/pricing", response_model=PricingView)
async def pricing(request: Request, response: Response) -> PricingView:
    response.headers["Cache-Control"] = "public, max-age=60"
    return await service.pricing(_config(request))


@router.get("/api/billing/status", response_model=BillingStatus)
async def status_view(
    request: Request, response: Response, user: User = Depends(identity)
) -> BillingStatus:
    _no_store(response)
    return await service.status(user, _config(request))


@router.get("/api/billing/account", response_model=BillingAccountView)
async def account_view(
    request: Request, response: Response, user: User = Depends(identity)
) -> BillingAccountView:
    _no_store(response)
    return await service.account_view(user, _config(request))


@router.post("/api/billing/checkout", response_model=RedirectResponse)
async def checkout(
    payload: CheckoutRequest,
    request: Request,
    response: Response,
    user: User = Depends(identity),
) -> RedirectResponse:
    require_not_demo(request)
    _no_store(response)
    config = _config(request)
    provider = _provider(request, config)
    try:
        url = await service.create_checkout(user, config, payload.plan_key, provider)
    except BillingError as error:
        raise _failure(error) from None
    return RedirectResponse(url=url)


@router.post("/api/billing/portal", response_model=RedirectResponse)
async def portal(
    request: Request,
    response: Response,
    user: User = Depends(identity),
) -> RedirectResponse:
    require_not_demo(request)
    _no_store(response)
    config = _config(request)
    provider = _provider(request, config)
    try:
        url = await service.portal(user, provider)
    except BillingError as error:
        raise _failure(error) from None
    return RedirectResponse(url=url)


@router.post("/api/billing/topup", response_model=RedirectResponse)
async def topup(
    payload: TopupRequest,
    request: Request,
    response: Response,
    user: User = Depends(identity),
) -> RedirectResponse:
    require_not_demo(request)
    _no_store(response)
    config = _config(request)
    provider = _provider(request, config)
    try:
        url = await service.create_topup(user, config, payload.amount_cents, provider)
    except BillingError as error:
        raise _failure(error) from None
    return RedirectResponse(url=url)


@router.get("/api/billing/referrals", response_model=ReferralView)
async def referrals(
    request: Request, response: Response, user: User = Depends(identity)
) -> ReferralView:
    _no_store(response)
    return await service.referral_view(user, _config(request))


@router.post("/api/billing/referrals/redeem", response_model=ReferralView)
async def redeem_referral(
    payload: RedeemRequest,
    request: Request,
    response: Response,
    user: User = Depends(identity),
) -> ReferralView:
    require_not_demo(request)
    _no_store(response)
    try:
        return await service.redeem_referral(user, _config(request), payload.code)
    except BillingError as error:
        raise _failure(error) from None


@router.post("/api/billing/webhook", response_model=WebhookResult)
async def webhook(request: Request) -> WebhookResult:
    require_not_demo(request)
    config = _config(request)
    body = await request.body()
    signature = request.headers.get(SIGNATURE_HEADER)
    try:
        return await service.apply_webhook(config, body, signature)
    except BillingError as error:
        raise _failure(error) from None


@router.get("/api/admin/billing", response_model=AdminBillingView)
async def admin_billing(
    request: Request, response: Response, actor: User = Depends(require_admin)
) -> AdminBillingView:
    _no_store(response)
    return await service.admin_view(actor, _config(request))


@router.put("/api/admin/billing/plans", response_model=AdminBillingView)
async def admin_plans(
    payload: PlanListRequest,
    request: Request,
    response: Response,
    actor: User = Depends(require_admin),
) -> AdminBillingView:
    require_not_demo(request)
    _no_store(response)
    try:
        return await service.configure_plans(actor, _config(request), payload.plans)
    except BillingError as error:
        raise _failure(error) from None


@router.get("/api/admin/billing/webhooks", response_model=list[WebhookEventView])
async def admin_webhooks(
    request: Request,
    response: Response,
    limit: int = 50,
    actor: User = Depends(require_admin),
) -> list[WebhookEventView]:
    _no_store(response)
    try:
        return await service.webhook_events(actor, limit=limit)
    except BillingError as error:
        raise _failure(error) from None
