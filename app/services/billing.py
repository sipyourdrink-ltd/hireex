"""Optional commercial layer: plans, entitlements, wallet, webhooks, referrals.

There is no built-in charge path. ``billing_plans`` starts empty and the provider
starts as ``none``; until an operator publishes plans and supplies provider
credentials every write surface answers "not configured" instead of inventing a
price, a margin or a successful checkout.

Money lives in ``billing_ledger`` as signed cent amounts in two buckets:

* ``credit`` – the monthly allowance included in a plan. A renewal grants one
  allowance and silently rolls unused credit forward, capped at three monthly
  allowances.
* ``wallet`` – fixed top-ups purchased through the provider.

A usage charge consumes plan credit first and the wallet second. Grants, orders,
refunds and usage charges carry a ``reference``; the partial unique index on
``(user_id, reference)`` makes each of them apply exactly once, so a replayed
webhook or a retried request cannot move the balance twice.

Webhooks are accepted only when the request body carries a valid HMAC-SHA256
signature for the configured shared secret. The signature is verified before the
transaction is opened, and the transaction then receives the narrow
``app.billing_worker='1'`` row-level-security stamp that lets it write the
affected user's rows without an end-user identity.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal, Protocol, cast
from uuid import UUID, uuid4

import httpx
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    func,
    select,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from app.auth import stamp_identity
from app.db import session_scope
from app.tables.base import Base
from app.tables.identity import AuditEvent, User

ProviderName = Literal["none", "fake", "lemonsqueezy"]
Bucket = Literal["credit", "wallet"]

DEFAULT_CURRENCY = "USD"
ROLLOVER_MULTIPLIER = 3
SIGNATURE_HEADER = "x-signature"
WORKER_SETTING = "app.billing_worker"
MAX_PLANS = 20
MAX_TOPUP_AMOUNTS = 10
PLAN_KEY = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
CURRENCY = re.compile(r"^[A-Z]{3}$")
REFERENCE = re.compile(r"^[A-Za-z0-9:._-]{1,200}$")


class BillingError(Exception):
    """A refused billing operation with an HTTP status and a safe message."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def _not_configured() -> BillingError:
    return BillingError(404, "billing is not configured")


# --------------------------------------------------------------- persistence


class BillingPlanRow(Base):
    __tablename__ = "billing_plans"

    key: Mapped[str] = mapped_column(Text, primary_key=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    price_cents: Mapped[int] = mapped_column(BigInteger, nullable=False)
    credit_cents: Mapped[int] = mapped_column(BigInteger, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default=DEFAULT_CURRENCY)
    interval: Mapped[str] = mapped_column(String(8), nullable=False)
    features: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    limits: Mapped[dict[str, int]] = mapped_column(JSONB, nullable=False, default=dict)
    provider_variant_id: Mapped[str | None] = mapped_column(Text)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


class BillingAccountRow(Base):
    __tablename__ = "billing_accounts"

    user_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    plan_key: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="none")
    provider_customer_id: Mapped[str | None] = mapped_column(Text)
    provider_subscription_id: Mapped[str | None] = mapped_column(Text, unique=True)
    period_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    period_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


class BillingLedgerRow(Base):
    __tablename__ = "billing_ledger"
    __table_args__ = (
        Index("billing_ledger_user_created_idx", "user_id", "created_at"),
        Index(
            "billing_ledger_user_reference_key",
            "user_id",
            "reference",
            unique=True,
            postgresql_where=text("reference IS NOT NULL"),
        ),
    )

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    user_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    bucket: Mapped[str] = mapped_column(String(8), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    amount_cents: Mapped[int] = mapped_column(BigInteger, nullable=False)
    reference: Mapped[str | None] = mapped_column(Text)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


class BillingWebhookEventRow(Base):
    __tablename__ = "billing_webhook_events"

    event_id: Mapped[str] = mapped_column(Text, primary_key=True)
    provider: Mapped[str] = mapped_column(Text, nullable=False)
    event_name: Mapped[str] = mapped_column(Text, nullable=False)
    user_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True))
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


class ReferralCodeRow(Base):
    __tablename__ = "referral_codes"

    user_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    code: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


class ReferralRedemptionRow(Base):
    __tablename__ = "referral_redemptions"

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    code: Mapped[str] = mapped_column(Text, nullable=False)
    referrer_user_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    referred_user_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    payout_cents: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


# ---------------------------------------------------------------- configuration


@dataclass(frozen=True)
class BillingConfig:
    """Provider credentials and operator switches.

    ``provider="none"`` is the default and disables every write surface. A
    LemonSqueezy provider is configured only when its API key, store id and
    webhook secret are all present; otherwise it is reported as not configured.
    """

    provider: ProviderName = "none"
    api_key: str | None = field(default=None, repr=False)
    store_id: str | None = None
    webhook_secret: str | None = field(default=None, repr=False)
    api_base: str = "https://api.lemonsqueezy.com/v1"
    topup_amounts_cents: tuple[int, ...] = ()
    referrals_enabled: bool = False
    referral_payout_cents: int = 0
    quarterly_enabled: bool = False
    currency: str = DEFAULT_CURRENCY

    def __post_init__(self) -> None:
        if self.provider not in ("none", "fake", "lemonsqueezy"):
            raise ValueError("unknown billing provider")
        if self.topup_amounts_cents and (
            len(self.topup_amounts_cents) > MAX_TOPUP_AMOUNTS
            or any(
                not isinstance(amount, int) or amount <= 0
                for amount in self.topup_amounts_cents
            )
        ):
            raise ValueError("top-up amounts must be positive integer cents")
        if self.referral_payout_cents < 0:
            raise ValueError("referral payout must not be negative")
        if not CURRENCY.fullmatch(self.currency):
            raise ValueError("currency must be a three-letter upper-case code")

    @property
    def configured(self) -> bool:
        if self.provider == "none":
            return False
        if not self.webhook_secret:
            return False
        if self.provider == "lemonsqueezy":
            return bool(self.api_key and self.store_id)
        return True

    @classmethod
    def from_mapping(cls, env: dict[str, str]) -> BillingConfig:
        """Parse explicit environment-style values; nothing is inferred."""

        provider = (env.get("HIREEX_BILLING_PROVIDER") or "none").strip().lower()
        raw_topups = env.get("HIREEX_BILLING_TOPUP_CENTS") or ""
        amounts: list[int] = []
        for part in raw_topups.split(","):
            part = part.strip()
            if not part:
                continue
            if not part.isdigit():
                raise ValueError("top-up amounts must be integer cents")
            amounts.append(int(part))
        raw_payout = (env.get("HIREEX_BILLING_REFERRAL_PAYOUT_CENTS") or "0").strip()
        if not raw_payout.isdigit():
            raise ValueError("referral payout must be integer cents")
        return cls(
            provider=provider,  # type: ignore[arg-type]
            api_key=env.get("HIREEX_BILLING_API_KEY") or None,
            store_id=env.get("HIREEX_BILLING_STORE_ID") or None,
            webhook_secret=env.get("HIREEX_BILLING_WEBHOOK_SECRET") or None,
            topup_amounts_cents=tuple(amounts),
            referrals_enabled=(env.get("HIREEX_BILLING_REFERRALS") or "").lower()
            in ("1", "true", "yes"),
            referral_payout_cents=int(raw_payout),
            quarterly_enabled=(env.get("HIREEX_BILLING_QUARTERLY") or "").lower()
            in ("1", "true", "yes"),
        )


# --------------------------------------------------------------------- provider


class ProviderUnavailable(Exception):
    """The provider could not be reached or rejected the request."""


class BillingProvider(Protocol):
    name: str

    async def create_checkout(
        self, *, user_id: UUID, plan: BillingPlanRow | None, amount_cents: int, reference: str
    ) -> str: ...

    async def customer_portal(self, *, user_id: UUID, subscription_id: str | None) -> str: ...


class FakeProvider:
    """Deterministic handoff used by tests; it never reaches the network."""

    name = "fake"

    async def create_checkout(
        self, *, user_id: UUID, plan: BillingPlanRow | None, amount_cents: int, reference: str
    ) -> str:
        target = plan.key if plan is not None else "topup"
        return (
            f"https://checkout.fake-billing.test/{target}"
            f"?user={user_id}&amount={amount_cents}&ref={reference}"
        )

    async def customer_portal(self, *, user_id: UUID, subscription_id: str | None) -> str:
        return f"https://portal.fake-billing.test/{user_id}"


class LemonSqueezyProvider:
    """LemonSqueezy HTTP boundary.

    Only constructed when credentials exist. A transport error or a non-2xx
    answer becomes :class:`ProviderUnavailable`; the caller reports the failure
    instead of pretending a checkout was created.
    """

    name = "lemonsqueezy"

    def __init__(self, config: BillingConfig, transport: httpx.AsyncBaseTransport | None = None):
        if not config.configured:
            raise ProviderUnavailable("provider is not configured")
        self._config = config
        self._transport = transport

    @property
    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._config.api_key}",
            "Accept": "application/vnd.api+json",
            "Content-Type": "application/vnd.api+json",
        }

    async def _post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            async with httpx.AsyncClient(
                base_url=self._config.api_base,
                headers=self._headers,
                timeout=httpx.Timeout(10.0),
                transport=self._transport,
            ) as client:
                response = await client.post(path, json=payload)
        except httpx.HTTPError:
            raise ProviderUnavailable("billing provider is unavailable") from None
        if response.status_code >= 400:
            raise ProviderUnavailable("billing provider rejected the request")
        try:
            return cast(dict[str, Any], response.json())
        except ValueError:
            raise ProviderUnavailable("billing provider returned an invalid answer") from None

    async def create_checkout(
        self, *, user_id: UUID, plan: BillingPlanRow | None, amount_cents: int, reference: str
    ) -> str:
        if plan is None or not plan.provider_variant_id:
            raise ProviderUnavailable("plan has no provider variant")
        payload = {
            "data": {
                "type": "checkouts",
                "attributes": {
                    "checkout_data": {
                        "custom": {
                            "user_id": str(user_id),
                            "plan_key": plan.key,
                            "reference": reference,
                        }
                    },
                },
                "relationships": {
                    "store": {"data": {"type": "stores", "id": self._config.store_id}},
                    "variant": {
                        "data": {"type": "variants", "id": plan.provider_variant_id}
                    },
                },
            }
        }
        body = await self._post("/checkouts", payload)
        url = (
            body.get("data", {}).get("attributes", {}).get("url")
            if isinstance(body, dict)
            else None
        )
        if not isinstance(url, str) or not url.startswith("https://"):
            raise ProviderUnavailable("billing provider returned no checkout url")
        return url

    async def customer_portal(self, *, user_id: UUID, subscription_id: str | None) -> str:
        if not subscription_id:
            raise ProviderUnavailable("account has no provider subscription")
        try:
            async with httpx.AsyncClient(
                base_url=self._config.api_base,
                headers=self._headers,
                timeout=httpx.Timeout(10.0),
                transport=self._transport,
            ) as client:
                response = await client.get(f"/subscriptions/{subscription_id}")
        except httpx.HTTPError:
            raise ProviderUnavailable("billing provider is unavailable") from None
        if response.status_code >= 400:
            raise ProviderUnavailable("billing provider rejected the request")
        body = response.json()
        url = body.get("data", {}).get("attributes", {}).get("urls", {}).get(
            "customer_portal"
        )
        if not isinstance(url, str) or not url.startswith("https://"):
            raise ProviderUnavailable("billing provider returned no portal url")
        return url


def provider_for(
    config: BillingConfig, *, transport: httpx.AsyncBaseTransport | None = None
) -> BillingProvider:
    if config.provider == "lemonsqueezy":
        if not config.configured:
            raise _not_configured()
        return LemonSqueezyProvider(config, transport)
    if config.provider == "fake" and config.configured:
        return FakeProvider()
    raise _not_configured()


# ------------------------------------------------------------------ view types


class PlanView(BaseModel):
    key: str
    name: str
    description: str
    price_cents: int
    credit_cents: int
    currency: str
    interval: str
    features: list[str]
    limits: dict[str, int]
    active: bool
    sort_order: int


class PricingView(BaseModel):
    enabled: bool
    provider: str
    reason: str | None
    currency: str
    plans: list[PlanView]
    quarterly_enabled: bool
    referrals_enabled: bool
    topup_amounts_cents: list[int]


class Entitlements(BaseModel):
    plan_key: str
    features: list[str]
    limits: dict[str, int]


class LedgerLine(BaseModel):
    id: UUID
    bucket: str
    kind: str
    amount_cents: int
    reference: str | None
    description: str
    created_at: datetime


class BillingStatus(BaseModel):
    enabled: bool
    provider: str
    reason: str | None
    account: str
    plan_key: str | None
    plan_status: str
    period_end: datetime | None
    credit_cents: int
    wallet_cents: int
    entitlements: Entitlements


class BillingAccountView(BaseModel):
    plan_key: str | None
    plan_status: str
    period_start: datetime | None
    period_end: datetime | None
    credit_cents: int
    wallet_cents: int
    entitlements: Entitlements
    receipts: list[LedgerLine]
    referrals_enabled: bool
    referral_payout_cents: int


class ReferralView(BaseModel):
    enabled: bool
    payout_cents: int
    code: str
    redemptions: int
    redeemed: bool


class PlanConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str = Field(min_length=1, max_length=32)
    name: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=500)
    price_cents: int = Field(ge=0)
    credit_cents: int = Field(ge=0)
    currency: str = DEFAULT_CURRENCY
    interval: Literal["month", "quarter"] = "month"
    features: list[str] = Field(default_factory=list, max_length=20)
    limits: dict[str, int] = Field(default_factory=dict)
    provider_variant_id: str | None = Field(default=None, max_length=100)
    active: bool = True
    sort_order: int = 0

    @field_validator("key")
    @classmethod
    def _key_shape(cls, value: str) -> str:
        if not PLAN_KEY.fullmatch(value):
            raise ValueError("plan key must be lower-case letters, digits, '_' or '-'")
        return value

    @field_validator("currency")
    @classmethod
    def _currency_shape(cls, value: str) -> str:
        if not CURRENCY.fullmatch(value):
            raise ValueError("currency must be a three-letter upper-case code")
        return value

    @field_validator("limits")
    @classmethod
    def _limits_shape(cls, value: dict[str, int]) -> dict[str, int]:
        if len(value) > 40 or any(
            not isinstance(amount, int) or amount < 0 for amount in value.values()
        ):
            raise ValueError("limits must be non-negative integer values")
        return value


class AdminBillingView(BaseModel):
    provider: str
    configured: bool
    webhook_secret_configured: bool
    webhook_header: str
    store_id: str | None
    quarterly_enabled: bool
    referrals_enabled: bool
    referral_payout_cents: int
    topup_amounts_cents: list[int]
    plans: list[PlanView]


class WebhookEventView(BaseModel):
    event_id: str
    provider: str
    event_name: str
    user_id: UUID | None
    received_at: datetime


# ------------------------------------------------------------------- helpers


def _plan_view(row: BillingPlanRow) -> PlanView:
    return PlanView(
        key=row.key,
        name=row.name,
        description=row.description,
        price_cents=row.price_cents,
        credit_cents=row.credit_cents,
        currency=row.currency,
        interval=row.interval,
        features=list(row.features or []),
        limits=dict(row.limits or {}),
        active=row.active,
        sort_order=row.sort_order,
    )


FREE_ENTITLEMENTS = Entitlements(plan_key="free", features=[], limits={})


async def active_plans(session: AsyncSession) -> list[BillingPlanRow]:
    statement = (
        select(BillingPlanRow)
        .where(BillingPlanRow.active.is_(True))
        .order_by(BillingPlanRow.sort_order, BillingPlanRow.key)
    )
    return list((await session.scalars(statement)).all())


async def _plan_by_key(session: AsyncSession, key: str) -> BillingPlanRow | None:
    return await session.get(BillingPlanRow, key)


async def _account(session: AsyncSession, user_id: UUID) -> BillingAccountRow | None:
    return await session.get(BillingAccountRow, user_id)


async def _lock_account(session: AsyncSession, user_id: UUID) -> BillingAccountRow:
    row = await _account(session, user_id)
    if row is None:
        await session.execute(
            pg_insert(BillingAccountRow)
            .values(user_id=user_id)
            .on_conflict_do_nothing(index_elements=["user_id"])
        )
    locked = (
        await session.execute(
            select(BillingAccountRow)
            .where(BillingAccountRow.user_id == user_id)
            .with_for_update()
        )
    ).scalar_one()
    return locked


async def _bucket_balance(session: AsyncSession, user_id: UUID, bucket: str) -> int:
    total = await session.scalar(
        select(func.coalesce(func.sum(BillingLedgerRow.amount_cents), 0)).where(
            BillingLedgerRow.user_id == user_id, BillingLedgerRow.bucket == bucket
        )
    )
    return int(total or 0)


async def _balances(session: AsyncSession, user_id: UUID) -> tuple[int, int]:
    return (
        await _bucket_balance(session, user_id, "credit"),
        await _bucket_balance(session, user_id, "wallet"),
    )


async def _entitlements(session: AsyncSession, plan_key: str | None) -> Entitlements:
    if plan_key:
        row = await _plan_by_key(session, plan_key)
        if row is not None:
            return Entitlements(
                plan_key=row.key,
                features=list(row.features or []),
                limits=dict(row.limits or {}),
            )
    return FREE_ENTITLEMENTS


async def _append_ledger(
    session: AsyncSession,
    *,
    user_id: UUID,
    bucket: str,
    kind: str,
    amount_cents: int,
    reference: str | None,
    description: str = "",
) -> bool:
    """Insert one ledger line unless its reference already exists.

    Returns ``False`` when the line was a duplicate and nothing was written.
    """

    statement = (
        pg_insert(BillingLedgerRow)
        .values(
            user_id=user_id,
            bucket=bucket,
            kind=kind,
            amount_cents=amount_cents,
            reference=reference,
            description=description,
        )
        .on_conflict_do_nothing(
            index_elements=["user_id", "reference"],
            index_where=text("reference IS NOT NULL"),
        )
        .returning(BillingLedgerRow.id)
    )
    inserted = (await session.execute(statement)).scalar_one_or_none()
    return inserted is not None


def _validate_reference(reference: str) -> str:
    if not REFERENCE.fullmatch(reference):
        raise BillingError(422, "reference must be 1-200 safe characters")
    return reference


# ------------------------------------------------------------ public surfaces


async def pricing(config: BillingConfig) -> PricingView:
    async with session_scope() as session:
        rows = await active_plans(session)
    enabled = config.configured and bool(rows)
    reason: str | None = None
    if not config.configured:
        reason = "provider_not_configured"
    elif not rows:
        reason = "no_plans_configured"
    return PricingView(
        enabled=enabled,
        provider=config.provider,
        reason=reason,
        currency=config.currency,
        plans=[_plan_view(row) for row in rows],
        quarterly_enabled=config.quarterly_enabled and enabled,
        referrals_enabled=config.referrals_enabled and enabled,
        topup_amounts_cents=list(config.topup_amounts_cents) if enabled else [],
    )


async def status(user: User, config: BillingConfig) -> BillingStatus:
    async with session_scope() as session:
        await stamp_identity(session, user)
        account = await _account(session, user.id)
        entitlements = await _entitlements(session, account.plan_key if account else None)
        credit, wallet = await _balances(session, user.id)
    return BillingStatus(
        enabled=config.configured,
        provider=config.provider,
        reason=None if config.configured else "provider_not_configured",
        account="none" if account is None else account.status,
        plan_key=None if account is None else account.plan_key,
        plan_status="none" if account is None else account.status,
        period_end=None if account is None else account.period_end,
        credit_cents=credit,
        wallet_cents=wallet,
        entitlements=entitlements,
    )


async def account_view(user: User, config: BillingConfig) -> BillingAccountView:
    async with session_scope() as session:
        await stamp_identity(session, user)
        account = await _account(session, user.id)
        entitlements = await _entitlements(session, account.plan_key if account else None)
        credit, wallet = await _balances(session, user.id)
        lines = (
            await session.scalars(
                select(BillingLedgerRow)
                .where(BillingLedgerRow.user_id == user.id)
                .order_by(BillingLedgerRow.created_at.desc())
                .limit(50)
            )
        ).all()
    return BillingAccountView(
        plan_key=None if account is None else account.plan_key,
        plan_status="none" if account is None else account.status,
        period_start=None if account is None else account.period_start,
        period_end=None if account is None else account.period_end,
        credit_cents=credit,
        wallet_cents=wallet,
        entitlements=entitlements,
        receipts=[
            LedgerLine(
                id=line.id,
                bucket=line.bucket,
                kind=line.kind,
                amount_cents=line.amount_cents,
                reference=line.reference,
                description=line.description,
                created_at=line.created_at,
            )
            for line in lines
        ],
        referrals_enabled=config.referrals_enabled,
        referral_payout_cents=config.referral_payout_cents,
    )


# --------------------------------------------------------------- provider calls


async def create_checkout(
    user: User,
    config: BillingConfig,
    plan_key: str,
    provider: BillingProvider,
) -> str:
    async with session_scope() as session:
        await stamp_identity(session, user)
        plan = await _plan_by_key(session, plan_key)
        if plan is None or not plan.active:
            raise BillingError(404, "unknown plan")
        if plan.interval == "quarter" and not config.quarterly_enabled:
            raise BillingError(409, "quarterly billing is not enabled")
        if config.provider == "lemonsqueezy" and not plan.provider_variant_id:
            raise BillingError(409, "plan has no provider variant configured")
        reference = f"checkout:{plan.key}:{uuid4().hex[:12]}"
    try:
        return await provider.create_checkout(
            user_id=user.id, plan=plan, amount_cents=plan.price_cents, reference=reference
        )
    except ProviderUnavailable as error:
        raise BillingError(502, str(error)) from None


async def portal(user: User, provider: BillingProvider) -> str:
    async with session_scope() as session:
        await stamp_identity(session, user)
        account = await _account(session, user.id)
        subscription_id = None if account is None else account.provider_subscription_id
    try:
        return await provider.customer_portal(
            user_id=user.id, subscription_id=subscription_id
        )
    except ProviderUnavailable as error:
        raise BillingError(502, str(error)) from None


async def create_topup(
    user: User,
    config: BillingConfig,
    amount_cents: int,
    provider: BillingProvider,
) -> str:
    if amount_cents not in config.topup_amounts_cents:
        raise BillingError(422, "top-up amount is not one of the configured amounts")
    reference = f"topup:{user.id}:{uuid4().hex[:12]}"
    try:
        return await provider.create_checkout(
            user_id=user.id, plan=None, amount_cents=amount_cents, reference=reference
        )
    except ProviderUnavailable as error:
        raise BillingError(502, str(error)) from None


# ---------------------------------------------------------------- ledger moves


async def charge_usage(user: User, amount_cents: int, reference: str) -> int:
    """Spend plan credit first, then wallet. Returns the wallet remainder cost."""

    if amount_cents <= 0:
        raise BillingError(422, "usage amount must be positive")
    reference = _validate_reference(reference)
    async with session_scope() as session:
        await stamp_identity(session, user)
        existing = await session.scalar(
            select(BillingLedgerRow.id).where(
                BillingLedgerRow.user_id == user.id,
                BillingLedgerRow.reference == reference,
            )
        )
        if existing is not None:
            return 0
        await _lock_account(session, user.id)
        credit, wallet = await _balances(session, user.id)
        if credit + wallet < amount_cents:
            raise BillingError(402, "insufficient credit")
        from_credit = min(credit, amount_cents)
        from_wallet = amount_cents - from_credit
        if from_credit:
            await _append_ledger(
                session,
                user_id=user.id,
                bucket="credit",
                kind="usage",
                amount_cents=-from_credit,
                reference=reference,
                description="model usage",
            )
        if from_wallet:
            await _append_ledger(
                session,
                user_id=user.id,
                bucket="wallet",
                kind="usage",
                amount_cents=-from_wallet,
                reference=f"{reference}:wallet",
                description="model usage",
            )
    return from_wallet


async def refund_usage(
    user: User, reference: str, *, description: str = "failed model refund"
) -> int:
    """Reverse a usage charge exactly once and return the refunded amount."""

    reference = _validate_reference(reference)
    async with session_scope() as session:
        await stamp_identity(session, user)
        rows = (
            await session.scalars(
                select(BillingLedgerRow).where(
                    BillingLedgerRow.user_id == user.id,
                    BillingLedgerRow.kind == "usage",
                    BillingLedgerRow.reference.in_([reference, f"{reference}:wallet"]),
                )
            )
        ).all()
        refunded = 0
        for row in rows:
            suffix = ":wallet" if row.reference == f"{reference}:wallet" else ""
            inserted = await _append_ledger(
                session,
                user_id=user.id,
                bucket=row.bucket,
                kind="refund",
                amount_cents=-row.amount_cents,
                reference=f"refund:{reference}{suffix}",
                description=description,
            )
            if inserted:
                refunded += -row.amount_cents
    return refunded


def _grant_reference(subscription_id: str, period: datetime | None) -> str:
    anchor = period.isoformat() if period is not None else "initial"
    return f"grant:{subscription_id}:{anchor}"


async def _grant_plan_credit(
    session: AsyncSession, user_id: UUID, plan: BillingPlanRow, reference: str
) -> int:
    """Add one monthly allowance, rolling unused credit up to 3x the allowance."""

    if plan.credit_cents <= 0:
        return 0
    balance = await _bucket_balance(session, user_id, "credit")
    cap = plan.credit_cents * ROLLOVER_MULTIPLIER
    grant = max(0, min(plan.credit_cents, cap - balance))
    if grant <= 0:
        return 0
    await _append_ledger(
        session,
        user_id=user_id,
        bucket="credit",
        kind="grant",
        amount_cents=grant,
        reference=reference,
        description=f"{plan.name} monthly credit",
    )
    return grant


# ------------------------------------------------------------------- webhooks


def verify_signature(secret: str, body: bytes, signature: str | None) -> bool:
    if not secret or not signature:
        return False
    digest = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(digest, signature.strip().lower())


class WebhookResult(BaseModel):
    status: Literal["processed", "duplicate", "ignored"]
    event_name: str


def _custom(payload: dict[str, Any]) -> dict[str, Any]:
    meta = payload.get("meta")
    custom = meta.get("custom_data") if isinstance(meta, dict) else None
    return custom if isinstance(custom, dict) else {}


def _event_name(payload: dict[str, Any]) -> str:
    meta = payload.get("meta")
    name = meta.get("event_name") if isinstance(meta, dict) else None
    return name if isinstance(name, str) and name else "unknown"


def _attributes(payload: dict[str, Any]) -> dict[str, Any]:
    data = payload.get("data")
    attributes = data.get("attributes") if isinstance(data, dict) else None
    return attributes if isinstance(attributes, dict) else {}


def _uuid_or_none(value: Any) -> UUID | None:
    if not isinstance(value, str):
        return None
    try:
        return UUID(value)
    except ValueError:
        return None


def _iso_or_none(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


async def apply_webhook(
    config: BillingConfig, body: bytes, signature: str | None
) -> WebhookResult:
    if not config.configured:
        raise _not_configured()
    if not verify_signature(config.webhook_secret or "", body, signature):
        raise BillingError(401, "invalid webhook signature")
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise BillingError(400, "webhook body is not valid JSON") from None
    if not isinstance(payload, dict):
        raise BillingError(400, "webhook body is not valid JSON")
    data = payload.get("data")
    if not isinstance(data, dict):
        raise BillingError(400, "webhook body is not valid JSON")
    # ``data.id`` names the provider resource (subscription, order); a
    # re-delivery repeats ``meta.webhook_id`` while a later event for the same
    # resource has a new one. Both identities are needed.
    resource_id = data.get("id")
    meta = payload.get("meta")
    webhook_id = meta.get("webhook_id") if isinstance(meta, dict) else None
    event_id = webhook_id if isinstance(webhook_id, str) and webhook_id else resource_id
    if not isinstance(event_id, str) or not event_id:
        raise BillingError(400, "webhook event has no id")
    if not isinstance(resource_id, str) or not resource_id:
        raise BillingError(400, "webhook resource has no id")
    user_id = _uuid_or_none(_custom(payload).get("user_id"))
    name = _event_name(payload)

    async with session_scope() as session:
        await session.execute(
            text("SELECT set_config(:setting, '1', true)"), {"setting": WORKER_SETTING}
        )
        claimed = await session.execute(
            pg_insert(BillingWebhookEventRow)
            .values(
                event_id=f"{config.provider}:{event_id}",
                provider=config.provider,
                event_name=name,
                user_id=user_id,
            )
            .on_conflict_do_nothing(index_elements=["event_id"])
            .returning(BillingWebhookEventRow.event_id)
        )
        if claimed.scalar_one_or_none() is None:
            return WebhookResult(status="duplicate", event_name=name)

        if user_id is None:
            return WebhookResult(status="ignored", event_name=name)
        if await session.get(User, user_id) is None:
            return WebhookResult(status="ignored", event_name=name)

        attributes = _attributes(payload)
        plan_key = _custom(payload).get("plan_key")
        account = await _lock_account(session, user_id)

        if name in ("subscription_created", "subscription_updated", "subscription_resumed"):
            if not isinstance(plan_key, str) or (await _plan_by_key(session, plan_key)) is None:
                return WebhookResult(status="ignored", event_name=name)
            plan = await _plan_by_key(session, plan_key)
            assert plan is not None
            account.plan_key = plan.key
            account.status = "active"
            account.provider_subscription_id = resource_id
            customer = attributes.get("customer_id")
            if customer is not None:
                account.provider_customer_id = str(customer)
            starts = _iso_or_none(attributes.get("created_at"))
            renews = _iso_or_none(attributes.get("renews_at"))
            account.period_start = starts or datetime.now(UTC)
            account.period_end = renews
            account.updated_at = datetime.now(UTC)
            await _grant_plan_credit(
                session,
                user_id,
                plan,
                _grant_reference(resource_id, starts),
            )
        elif name in ("subscription_cancelled", "subscription_expired"):
            account.status = "canceled"
            account.updated_at = datetime.now(UTC)
        elif name == "subscription_payment_failed":
            account.status = "past_due"
            account.updated_at = datetime.now(UTC)
        elif name == "order_created":
            total = attributes.get("total")
            if not isinstance(total, int) or total <= 0:
                return WebhookResult(status="ignored", event_name=name)
            await _append_ledger(
                session,
                user_id=user_id,
                bucket="wallet",
                kind="topup",
                amount_cents=total,
                reference=f"order:{resource_id}",
                description="wallet top-up",
            )
        elif name == "order_refunded":
            total = attributes.get("total")
            if not isinstance(total, int) or total <= 0:
                return WebhookResult(status="ignored", event_name=name)
            await _append_ledger(
                session,
                user_id=user_id,
                bucket="wallet",
                kind="refund",
                amount_cents=-total,
                reference=f"refund:{resource_id}",
                description="order refund",
            )
        else:
            return WebhookResult(status="ignored", event_name=name)
    return WebhookResult(status="processed", event_name=name)


# ------------------------------------------------------------------ referrals


def _referral_code(user_id: UUID) -> str:
    digest = hashlib.sha256(str(user_id).encode("utf-8")).hexdigest()
    return f"HX{digest[:8].upper()}"


async def _ensure_referral_code(session: AsyncSession, user_id: UUID) -> str:
    code = _referral_code(user_id)
    await session.execute(
        pg_insert(ReferralCodeRow)
        .values(user_id=user_id, code=code)
        .on_conflict_do_nothing()
    )
    stored = await session.scalar(
        select(ReferralCodeRow.code).where(ReferralCodeRow.user_id == user_id)
    )
    return stored or code


async def referral_view(user: User, config: BillingConfig) -> ReferralView:
    async with session_scope() as session:
        await stamp_identity(session, user)
        code = await _ensure_referral_code(session, user.id)
        redemptions = await session.scalar(
            select(func.count())
            .select_from(ReferralRedemptionRow)
            .where(ReferralRedemptionRow.referrer_user_id == user.id)
        )
        redeemed = await session.scalar(
            select(ReferralRedemptionRow.id).where(
                ReferralRedemptionRow.referred_user_id == user.id
            )
        )
    return ReferralView(
        enabled=config.referrals_enabled,
        payout_cents=config.referral_payout_cents,
        code=code,
        redemptions=int(redemptions or 0),
        redeemed=redeemed is not None,
    )


async def redeem_referral(user: User, config: BillingConfig, code: str) -> ReferralView:
    if not config.referrals_enabled:
        raise BillingError(409, "the referral programme is not enabled")
    async with session_scope() as session:
        await stamp_identity(session, user)
        owner = await session.scalar(
            select(ReferralCodeRow).where(ReferralCodeRow.code == code.strip().upper())
        )
        if owner is None:
            raise BillingError(404, "unknown referral code")
        if owner.user_id == user.id:
            raise BillingError(409, "your own referral code cannot be redeemed")
        existing = await session.scalar(
            select(ReferralRedemptionRow.id).where(
                ReferralRedemptionRow.referred_user_id == user.id
            )
        )
        if existing is not None:
            raise BillingError(409, "a referral has already been redeemed")
        payout = config.referral_payout_cents
        session.add(
            ReferralRedemptionRow(
                code=owner.code,
                referrer_user_id=owner.user_id,
                referred_user_id=user.id,
                payout_cents=payout,
            )
        )
        await session.flush()
        if payout > 0:
            # The payout is computed by the server, not the caller; the ledger
            # row belongs to the referrer and therefore needs the worker stamp.
            await session.execute(
                text("SELECT set_config(:setting, '1', true)"),
                {"setting": WORKER_SETTING},
            )
            await _append_ledger(
                session,
                user_id=owner.user_id,
                bucket="credit",
                kind="referral",
                amount_cents=payout,
                reference=f"referral:{user.id}",
                description="referral credit",
            )
    return await referral_view(user, config)


# ---------------------------------------------------------------------- admin


def _admin_view(config: BillingConfig, plans: list[BillingPlanRow]) -> AdminBillingView:
    return AdminBillingView(
        provider=config.provider,
        configured=config.configured,
        webhook_secret_configured=bool(config.webhook_secret),
        webhook_header=SIGNATURE_HEADER,
        store_id=config.store_id,
        quarterly_enabled=config.quarterly_enabled,
        referrals_enabled=config.referrals_enabled,
        referral_payout_cents=config.referral_payout_cents,
        topup_amounts_cents=list(config.topup_amounts_cents),
        plans=[_plan_view(plan) for plan in plans],
    )


async def admin_view(actor: User, config: BillingConfig) -> AdminBillingView:
    async with session_scope() as session:
        await stamp_identity(session, actor)
        plans = list(
            (
                await session.scalars(
                    select(BillingPlanRow).order_by(
                        BillingPlanRow.sort_order, BillingPlanRow.key
                    )
                )
            ).all()
        )
    return _admin_view(config, plans)


async def configure_plans(
    actor: User, config: BillingConfig, plans: list[PlanConfig]
) -> AdminBillingView:
    if not actor.is_admin:
        raise BillingError(403, "admin access required")
    if len(plans) > MAX_PLANS:
        raise BillingError(422, f"at most {MAX_PLANS} plans may be configured")
    keys = [plan.key for plan in plans]
    if len(set(keys)) != len(keys):
        raise BillingError(422, "plan keys must be unique")
    async with session_scope() as session:
        await stamp_identity(session, actor)
        for plan in plans:
            await session.execute(
                pg_insert(BillingPlanRow)
                .values(
                    key=plan.key,
                    name=plan.name,
                    description=plan.description,
                    price_cents=plan.price_cents,
                    credit_cents=plan.credit_cents,
                    currency=plan.currency,
                    interval=plan.interval,
                    features=plan.features,
                    limits=plan.limits,
                    provider_variant_id=plan.provider_variant_id,
                    active=plan.active,
                    sort_order=plan.sort_order,
                )
                .on_conflict_do_update(
                    index_elements=["key"],
                    set_={
                        "name": plan.name,
                        "description": plan.description,
                        "price_cents": plan.price_cents,
                        "credit_cents": plan.credit_cents,
                        "currency": plan.currency,
                        "interval": plan.interval,
                        "features": plan.features,
                        "limits": plan.limits,
                        "provider_variant_id": plan.provider_variant_id,
                        "active": plan.active,
                        "sort_order": plan.sort_order,
                        "updated_at": func.now(),
                    },
                )
            )
        session.add(
            AuditEvent(
                actor_user_id=actor.id,
                action="billing.plans_configured",
                detail={"plans": keys},
            )
        )
        stored = list(
            (
                await session.scalars(
                    select(BillingPlanRow).order_by(
                        BillingPlanRow.sort_order, BillingPlanRow.key
                    )
                )
            ).all()
        )
    return _admin_view(config, stored)


async def webhook_events(actor: User, *, limit: int = 50) -> list[WebhookEventView]:
    if not actor.is_admin:
        raise BillingError(403, "admin access required")
    async with session_scope() as session:
        await stamp_identity(session, actor)
        rows = (
            await session.scalars(
                select(BillingWebhookEventRow)
                .order_by(BillingWebhookEventRow.received_at.desc())
                .limit(max(1, min(limit, 200)))
            )
        ).all()
    return [
        WebhookEventView(
            event_id=row.event_id,
            provider=row.provider,
            event_name=row.event_name,
            user_id=row.user_id,
            received_at=row.received_at,
        )
        for row in rows
    ]
