"""Manual stub adapter — used by integration tests + as a safe placeholder.

Behaviour is intentionally minimal:

* :meth:`start_checkout` returns a deterministic fake URL.
* :meth:`verify_webhook` always passes (no signature math).
* :meth:`parse_event` returns ``None`` for empty bodies; otherwise a
  bare-bones :class:`NormalisedEvent` constructed from the payload's
  top-level keys (best-effort, never raises).
* :meth:`refund` is a no-op that returns a synthetic receipt.
* :meth:`get_portal_url` raises :class:`NotImplementedError` — there
  is no portal for a stub provider; callers should branch.
* :meth:`health_check` always reports ``ok=True``.

Used in two ways:

1. Integration tests posting to ``/billing/webhook/manual`` to exercise
   the dispatch path without provider-specific signature mocking.
2. The "no real processor configured" placeholder so the operator can
   ship a deploy with the abstraction in place even before LS / Stripe
   credentials land in ``config_jsonb``.
"""

from __future__ import annotations

from datetime import UTC, datetime
import json
from typing import TYPE_CHECKING, ClassVar

from core.billing.processors.base import (
    CheckoutSession,
    NormalisedEvent,
    PaymentProcessor,
    ProcessorHealth,
    RefundReceipt,
)

if TYPE_CHECKING:  # pragma: no cover - typing-only
    from core.db.models import User


class ManualAdapter(PaymentProcessor):
    """Stub adapter — no provider, deterministic outputs."""

    slug: ClassVar[str] = "manual"
    display_name: ClassVar[str] = "Manual / Operator-issued"
    redirect_only: ClassVar[bool] = False

    async def start_checkout(
        self,
        *,
        user: User,
        hireex_slug: str,
        success_url: str,
        cancel_url: str,
    ) -> CheckoutSession:
        """Return a deterministic fake checkout URL.

        The URL embeds ``hireex_slug`` and ``user.id`` so a test or
        admin can grep for the right click in logs, but it is never
        actually fetched.
        """
        del cancel_url  # not part of the stub URL
        url = (
            f"https://manual.local/checkout"
            f"?slug={hireex_slug}&user={user.id!s}&next={success_url}"
        )
        return CheckoutSession(url=url)

    async def verify_webhook(
        self,
        *,
        headers: dict[str, str],
        raw_body: bytes,
    ) -> bool:
        """Always accept — the stub has no signature to check."""
        del headers, raw_body
        return True

    def parse_event(self, raw_body: bytes) -> NormalisedEvent | None:
        """Decode a JSON body into a best-effort :class:`NormalisedEvent`.

        Empty bodies return ``None`` so the dispatch path treats them
        as "no-op event". Any structural decoding error returns
        ``None`` likewise — the stub is never a guard against malformed
        payloads.
        """
        if not raw_body:
            return None
        try:
            payload = json.loads(raw_body)
        except (TypeError, ValueError):
            return None
        if not isinstance(payload, dict):
            return None
        kind = payload.get("kind") or "checkout_completed"
        if kind not in {
            "checkout_completed",
            "subscription_started",
            "subscription_updated",
            "subscription_paused",
            "subscription_resumed",
            "subscription_cancelled",
            "payment_succeeded",
            "payment_failed",
            "refund_issued",
        }:
            return None
        return NormalisedEvent(
            kind=kind,  # type: ignore[arg-type]
            user_email=payload.get("user_email"),
            external_customer_id=str(payload.get("external_customer_id", "")),
            external_order_id=str(payload.get("external_order_id", "")),
            external_subscription_id=payload.get("external_subscription_id"),
            hireex_slug=str(payload.get("hireex_slug", "")),
            amount_cents=int(payload.get("amount_cents", 0)),
            currency=str(payload.get("currency", "USD")),
            raw_event_id=str(payload.get("raw_event_id", "manual-stub")),
            occurred_at=datetime.now(UTC),
            metadata=dict(payload.get("metadata") or {}),
        )

    async def refund(
        self,
        *,
        external_order_id: str,
        amount_cents: int | None = None,
    ) -> RefundReceipt:
        """No-op refund — returns a synthetic receipt."""
        return RefundReceipt(
            external_refund_id=f"manual-refund-{external_order_id}",
            amount_cents=int(amount_cents or 0),
            currency=str(self._config.get("currency") or "USD"),
            succeeded=True,
        )

    async def get_portal_url(self, *, user: User) -> str:
        """Stub has no portal — caller must handle the branch."""
        del user
        raise NotImplementedError(
            "ManualAdapter has no customer portal — operator-issued "
            "subscriptions are managed via /admin only.",
        )

    async def health_check(self) -> ProcessorHealth:
        """Always healthy — no upstream to probe."""
        return ProcessorHealth(
            ok=True,
            slug=self.slug,
            message="manual stub — no upstream",
            product_count=None,
            latency_ms=0.0,
        )


__all__ = ["ManualAdapter"]
