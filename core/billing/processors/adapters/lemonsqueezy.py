"""Lemon Squeezy adapter — wraps the legacy ``core.billing.lemonsqueezy``.

The legacy module is the source of truth for LS-specific HMAC math,
event-shape parsing, and HTTP plumbing. This adapter is a *shim* on
top of those functions: it satisfies the
:class:`PaymentProcessor` ABC by translating between the legacy
``settings`` / ``env``-driven world and the new ``config_jsonb`` /
:class:`NormalisedEvent` world.

Behavioural drift between the legacy module and this adapter is the
single most-likely failure mode of the migration — every public
behaviour change to the LS code must keep the adapter green via
``test_lemonsqueezy_adapter_parity.py``.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import hashlib
import hmac
import json
import logging
import time
from typing import TYPE_CHECKING, Any, ClassVar

import httpx

from core.billing import lemonsqueezy as _legacy
from core.billing.processors.base import (
    CheckoutSession,
    EventKind,
    NormalisedEvent,
    PaymentProcessor,
    ProcessorHealth,
    RefundReceipt,
)

if TYPE_CHECKING:  # pragma: no cover - typing-only
    from core.db.models import User

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# LS event-name → NormalisedEvent.kind translation
# ---------------------------------------------------------------------------


_EVENT_KIND_MAP: dict[str, EventKind] = {
    "order_created": "checkout_completed",
    "subscription_created": "subscription_started",
    "subscription_updated": "subscription_updated",
    "subscription_paused": "subscription_paused",
    "subscription_resumed": "subscription_resumed",
    "subscription_cancelled": "subscription_cancelled",
    "subscription_expired": "subscription_cancelled",
    "subscription_payment_success": "payment_succeeded",
    "subscription_payment_failed": "payment_failed",
    "order_refunded": "refund_issued",
    "subscription_payment_refunded": "refund_issued",
}


# Reverse-lookup of LS variant id → hireex slug. Built per-instance
# from the ``catalog_overrides`` block in ``config_jsonb`` (admin UI
# edits) with env-derived defaults (migration seed).
def _build_variant_to_slug(catalog: dict[str, str]) -> dict[str, str]:
    """Invert a ``hireex_slug → external_id`` map for parse_event lookups."""
    inverted: dict[str, str] = {}
    for hireex_slug, external_id in catalog.items():
        if external_id:
            inverted[str(external_id)] = hireex_slug
    return inverted


# ---------------------------------------------------------------------------
# Adapter
# ---------------------------------------------------------------------------


class LemonSqueezyAdapter(PaymentProcessor):
    """LS adapter — credentials come from ``payment_processors.config_jsonb``.

    Expected ``config`` keys (every one optional — empty string is the
    "not yet configured" state and any operation that needs a missing
    key raises a clear error):

    * ``api_key`` (str): LS API token.
    * ``store_id`` (str): LS store id used in checkout payloads.
    * ``webhook_secret`` (str): HMAC key for ``X-Signature`` header.
    * ``api_base`` (str): override for ``https://api.lemonsqueezy.com/v1``.
    * ``checkout_success_url`` / ``checkout_cancel_url`` (str):
      defaults when the call site does not pass them.
    * ``portal_return_url`` (str): default return URL on the customer
      portal close.
    * ``catalog`` (dict[str, str]): hireex_slug → variant_id map. The
      migration seed mirrors :func:`payment_processor_products` rows
      for fast in-process parsing of webhook variant ids without a DB
      hop. Authoritative source remains the catalog table.
    """

    slug: ClassVar[str] = "lemonsqueezy"
    display_name: ClassVar[str] = "Lemon Squeezy"
    redirect_only: ClassVar[bool] = True

    def __init__(self, config: dict[str, Any]) -> None:
        super().__init__(config)
        catalog_raw = self._config.get("catalog") or {}
        self._catalog: dict[str, str] = {
            str(k): str(v) for k, v in catalog_raw.items() if v
        }
        self._variant_to_slug: dict[str, str] = _build_variant_to_slug(
            self._catalog,
        )
        self._health_cache: tuple[ProcessorHealth, float] | None = None
        self._health_ttl_seconds: float = 60.0

    # ----------------------------------------------------------- helpers
    @property
    def api_base(self) -> str:
        """Effective LS REST base URL — config override wins over default."""
        return str(
            self._config.get("api_base")
            or "https://api.lemonsqueezy.com/v1",
        )

    @property
    def webhook_secret(self) -> str:
        """HMAC key for inbound webhook verification."""
        return str(self._config.get("webhook_secret") or "")

    @property
    def api_key(self) -> str:
        """LS API token — empty when the operator has not seeded it."""
        return str(self._config.get("api_key") or "")

    @property
    def store_id(self) -> str:
        """LS store id — checkout payload requires it."""
        return str(self._config.get("store_id") or "")

    def _ls_headers(self) -> dict[str, str]:
        """Standard JSON:API headers + bearer auth."""
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Accept": "application/vnd.api+json",
            "Content-Type": "application/vnd.api+json",
        }

    # -------------------------------------------------------- start_checkout
    async def start_checkout(
        self,
        *,
        user: User,
        hireex_slug: str,
        success_url: str,
        cancel_url: str,
    ) -> CheckoutSession:
        """Open a hosted-checkout session for ``hireex_slug``.

        Translates the new ``hireex_slug`` vocabulary back into the
        legacy ``plan_or_topup`` strings the existing
        :func:`core.billing.lemonsqueezy.create_checkout_session`
        accepts (``plus`` / ``pro`` / ``nerd_pack`` / ``topup_5`` ...).
        That keeps the LS payload-shape logic in one place during the
        Phase 1 migration; Phase 4 may invert this once every call
        site speaks ``hireex_slug``.

        Args:
            user: Authenticated user — passed through verbatim so the
                legacy function can prefill email and stuff
                ``custom_data.user_id``.
            hireex_slug: Internal slug. Recognised values mirror the
                migration seed: ``plan_plus``, ``plan_pro``,
                ``plan_pro_29``, ``topup_5usd``, ``topup_10usd``,
                ``topup_25usd``, ``topup_50usd``, ``nerd_pack``.
            success_url: Post-checkout success redirect.
            cancel_url: Post-checkout cancel redirect (LS does not
                expose a separate cancel hook; kept on the API for
                provider-agnostic call sites).

        Returns:
            :class:`CheckoutSession` with the LS-hosted URL.
        """
        legacy_token = _hireex_to_legacy_token(hireex_slug)
        # ``cancel_url`` is unused by LS today (its hosted checkout
        # bounces back to ``redirect_url`` regardless of click). It is
        # accepted on the contract so other adapters that DO honour it
        # do not need a parallel signature.
        del cancel_url
        url = await _legacy.create_checkout_session(
            user,
            legacy_token,
            return_url=success_url,
        )
        return CheckoutSession(url=url)

    # -------------------------------------------------------- verify_webhook
    async def verify_webhook(
        self,
        *,
        headers: dict[str, str],
        raw_body: bytes,
    ) -> bool:
        """Verify LS ``X-Signature`` HMAC + freshness window.

        Mirrors :func:`core.billing.lemonsqueezy.verify_webhook` but
        sources the secret from ``config_jsonb`` instead of env, so
        rotation does not require a redeploy.
        """
        secret = self.webhook_secret
        if not secret:
            # Legacy raises BillingSignatureError on empty secret; we
            # mirror that contract verbatim so the route maps it to a
            # 500 ("server misconfiguration") rather than 401 (which
            # implies a hostile sender).
            raise _legacy.BillingSignatureError(
                "lemonsqueezy.webhook_secret is empty in config_jsonb",
            )
        sig_header = (
            headers.get("x-signature")
            or headers.get("X-Signature")
            or headers.get("X-SIGNATURE")
        )
        if not sig_header:
            return False
        digest = hmac.new(
            secret.encode("utf-8"),
            raw_body,
            hashlib.sha256,
        ).hexdigest()
        if not hmac.compare_digest(digest, sig_header.strip()):
            return False
        # Freshness gate — re-use the legacy helper for the timestamp
        # extraction so any future tightening (additional event-name
        # checks) flows through one code path.
        stamp, event_name = _legacy._extract_event_metadata(raw_body)
        now = datetime.now(UTC)
        if stamp is None:
            return event_name not in _legacy._KNOWN_LS_EVENT_NAMES
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=UTC)
        max_age = timedelta(seconds=_legacy._MAX_WEBHOOK_AGE_SECONDS)
        max_skew = timedelta(seconds=_legacy._MAX_WEBHOOK_FUTURE_SKEW_SECONDS)
        delta = now - stamp
        if delta > max_age:
            return False
        return delta >= -max_skew

    # ------------------------------------------------------------ parse_event
    def parse_event(self, raw_body: bytes) -> NormalisedEvent | None:
        """Translate an LS webhook payload into a :class:`NormalisedEvent`.

        Returns ``None`` for events the dispatcher does not act on —
        the route surfaces this as a 204 acknowledgement.
        """
        try:
            payload = json.loads(raw_body)
        except (TypeError, ValueError):
            return None
        if not isinstance(payload, dict):
            return None

        meta = payload.get("meta") or {}
        event_name = meta.get("event_name") if isinstance(meta, dict) else None
        if not isinstance(event_name, str):
            return None
        kind = _EVENT_KIND_MAP.get(event_name)
        if kind is None:
            return None

        data = payload.get("data") or {}
        attrs = data.get("attributes") or {}
        custom = meta.get("custom_data") or {} if isinstance(meta, dict) else {}

        sub_id, order_id = _extract_resource_ids(event_name, data, attrs)
        amount_cents = _extract_amount_cents(kind, attrs)
        return NormalisedEvent(
            kind=kind,
            user_email=_extract_email(attrs),
            external_customer_id=str(attrs.get("customer_id") or ""),
            external_order_id=order_id,
            external_subscription_id=sub_id,
            hireex_slug=self._resolve_hireex_slug(attrs, custom),
            amount_cents=amount_cents,
            currency=str(attrs.get("currency") or "USD"),
            raw_event_id=_extract_raw_event_id(meta, data),
            occurred_at=(
                _legacy._parse_ts(attrs.get("created_at"))
                or _legacy._parse_ts(attrs.get("updated_at"))
                or datetime.now(UTC)
            ),
            metadata={
                "ls_event_name": event_name,
                "ls_custom_data": custom if isinstance(custom, dict) else {},
            },
        )

    def _resolve_hireex_slug(
        self,
        attrs: dict[str, Any],
        custom: dict[str, Any],
    ) -> str:
        """Map LS variant id (or legacy ``plan_or_topup``) to a hireex slug.

        Variant id is the authoritative source — present on every LS
        subscription event. ``custom_data.plan_or_topup`` is set by
        :func:`core.billing.lemonsqueezy.create_checkout_session` and
        used as a fallback for events that arrive before the catalog is
        fully seeded (rare; only during initial deploy).
        """
        variant_id = str(attrs.get("variant_id") or "") or None
        if variant_id and variant_id in self._variant_to_slug:
            return self._variant_to_slug[variant_id]
        if isinstance(custom, dict):
            legacy_token = custom.get("plan_or_topup")
            if isinstance(legacy_token, str):
                return _legacy_token_to_hireex(legacy_token)
        return ""

    # ------------------------------------------------------------------ refund
    async def refund(
        self,
        *,
        external_order_id: str,
        amount_cents: int | None = None,
    ) -> RefundReceipt:
        """Issue a full or partial refund via the LS REST API.

        LS exposes refunds via ``POST /v1/orders/{id}/refunds`` with an
        optional ``amount`` (cents). The response carries the refund
        id under ``data.id`` and the actual refunded total under
        ``data.attributes.total_refunded``.

        Args:
            external_order_id: LS order id (``data.id`` from the
                originating ``order_created`` event).
            amount_cents: ``None`` for full refund, otherwise positive
                cents.

        Returns:
            A :class:`RefundReceipt` with the LS refund id.
        """
        if not self.api_key:
            raise ValueError(
                "lemonsqueezy.api_key missing in config_jsonb; cannot refund.",
            )
        payload: dict[str, Any] = {
            "data": {
                "type": "refunds",
                "attributes": {},
            },
        }
        if amount_cents is not None:
            payload["data"]["attributes"]["amount"] = int(amount_cents)
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.post(
                f"{self.api_base}/orders/{external_order_id}/refunds",
                headers=self._ls_headers(),
                json=payload,
            )
            resp.raise_for_status()
            body = resp.json()
        data = body.get("data") or {}
        attrs = data.get("attributes") or {}
        refund_id = str(data.get("id") or "")
        refunded = int(attrs.get("total_refunded") or amount_cents or 0)
        currency = str(attrs.get("currency") or "USD")
        return RefundReceipt(
            external_refund_id=refund_id,
            amount_cents=refunded,
            currency=currency,
            succeeded=True,
        )

    # --------------------------------------------------------- get_portal_url
    async def get_portal_url(self, *, user: User) -> str:
        """Return a one-time customer-portal URL for ``user``.

        Pure pass-through to the legacy helper — keeping this seam
        stable means the existing portal route works against either
        the legacy module or the adapter via a single import flip in
        Phase 4.
        """
        return_url = str(self._config.get("portal_return_url") or "") or None
        return await _legacy.create_portal_session(user, return_url=return_url)

    # ----------------------------------------------------------- health_check
    async def health_check(self) -> ProcessorHealth:
        """Probe LS with a cheap ``GET /stores/{id}`` and tally products.

        The probe is cached for 60 s so the admin dashboard polling
        cycle does not rate-limit LS. A missing API key short-circuits
        with ``ok=False`` — operator action is to seed the row.
        """
        now = time.monotonic()
        cached = self._health_cache
        if cached is not None:
            health, inserted_at = cached
            if now - inserted_at < self._health_ttl_seconds:
                return health
        if not self.api_key:
            health = ProcessorHealth(
                ok=False,
                slug=self.slug,
                message="api_key missing in config_jsonb",
                product_count=len(self._catalog) or None,
            )
            self._health_cache = (health, now)
            return health
        start = time.perf_counter()
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.get(
                    f"{self.api_base}/stores/{self.store_id}",
                    headers=self._ls_headers(),
                )
                resp.raise_for_status()
        except httpx.HTTPError as exc:
            latency_ms = (time.perf_counter() - start) * 1000.0
            health = ProcessorHealth(
                ok=False,
                slug=self.slug,
                message=f"LS API error: {exc!r}",
                product_count=len(self._catalog) or None,
                latency_ms=latency_ms,
            )
            self._health_cache = (health, now)
            return health
        latency_ms = (time.perf_counter() - start) * 1000.0
        health = ProcessorHealth(
            ok=True,
            slug=self.slug,
            message="ok",
            product_count=len(self._catalog) or None,
            latency_ms=latency_ms,
        )
        self._health_cache = (health, now)
        return health


# ---------------------------------------------------------------------------
# Slug ↔ legacy-token translation
# ---------------------------------------------------------------------------


_HIREEX_TO_LEGACY: dict[str, str] = {
    "plan_plus": "plus",
    "plan_pro": "pro",
    "plan_pro_29": "pro",
    "nerd_pack": "nerd_pack",
    "topup_5usd": "topup_5",
    "topup_10usd": "topup_10",
    "topup_25usd": "topup_25",
    "topup_50usd": "topup_50",
}

_LEGACY_TO_HIREEX: dict[str, str] = {v: k for k, v in _HIREEX_TO_LEGACY.items()}


def _hireex_to_legacy_token(hireex_slug: str) -> str:
    """Translate ``plan_plus`` → ``plus`` for the legacy checkout helper."""
    legacy = _HIREEX_TO_LEGACY.get(hireex_slug)
    if legacy is None:
        raise ValueError(f"Unsupported hireex_slug for LS: {hireex_slug!r}")
    return legacy


def _legacy_token_to_hireex(legacy_token: str) -> str:
    """Best-effort reverse translation; falls back to the input on miss."""
    return _LEGACY_TO_HIREEX.get(legacy_token, legacy_token)


# ---------------------------------------------------------------------------
# Internal extractors — keep ``parse_event`` under the PLR0912 branch limit
# without sacrificing the auditability of each LS-payload-shape decision.
# ---------------------------------------------------------------------------


def _extract_email(attrs: dict[str, Any]) -> str | None:
    """Pull ``user_email`` / ``customer_email`` from the LS attrs block."""
    raw = attrs.get("user_email") or attrs.get("customer_email")
    return raw if isinstance(raw, str) else None


def _extract_resource_ids(
    event_name: str,
    data: dict[str, Any],
    attrs: dict[str, Any],
) -> tuple[str | None, str]:
    """Disambiguate ``data.id`` between subscription and order events.

    Returns ``(external_subscription_id, external_order_id)``. LS uses
    ``data.id`` to mean different things by event family — this helper
    centralises the routing so :meth:`parse_event` stays linear.
    """
    if event_name.startswith("subscription_"):
        sub_id = str(data.get("id") or "") or None
        order_id = str(
            attrs.get("order_id")
            or attrs.get("first_subscription_invoice_id")
            or "",
        )
        return sub_id, order_id
    return None, str(data.get("id") or "")


def _extract_amount_cents(kind: str, attrs: dict[str, Any]) -> int:
    """Sign-correct LS ``total`` per the dispatcher's negative-refund convention."""
    amount = int(attrs.get("total") or 0)
    if kind == "refund_issued" and amount > 0:
        return -amount
    return amount


def _extract_raw_event_id(meta: dict[str, Any], data: dict[str, Any]) -> str:
    """Webhook delivery id: ``meta.webhook_id`` → ``meta.event_id`` → ``data.id``.

    LS surfaces ``webhook_id`` on newer payloads and ``event_id`` on
    older ones; the route only sees the parsed body. Falling through to
    ``data.id`` keeps the dedup key non-empty even on ad-hoc fixtures.
    """
    if isinstance(meta, dict):
        candidate = str(meta.get("webhook_id") or meta.get("event_id") or "")
        if candidate:
            return candidate
    return str(data.get("id") or "")


__all__ = ["LemonSqueezyAdapter"]
