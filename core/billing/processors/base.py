"""Payment-processor abstract base class + normalised wire types.

The contract is the only thing call-sites should depend on. Every
adapter (LS today, Stripe/Paddle/FastSpring tomorrow) implements the
same six abstract methods so :func:`registry.get_active` returns an
interchangeable object.

Why a frozen / slots dataclass for the events: the dispatcher receives
adapter output across a trust boundary (webhook side) and we want
exactly one source of truth for the keys downstream wallet / plan
mutations consult. ``frozen=True`` rules out drive-by mutation;
``slots=True`` makes a typo on a key name fail loudly at construction.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any, ClassVar, Literal

if TYPE_CHECKING:  # pragma: no cover - import-only typing seam
    from core.db.models import User


class ProductNotMapped(Exception):  # noqa: N818 — name pinned by MT-947 spec
    """Raised when a ``hireex_slug`` has no row for the active processor.

    The webhook / checkout caller should surface this as a 503 plus an
    operator-visible Sentry alert (``operator action: map this product
    in /admin/billing/products``). Mapping the row is a one-line SQL
    update or an admin-UI edit; no deploy required.
    """


# ---------------------------------------------------------------------------
# Normalised wire types crossing the adapter ↔ dispatcher seam
# ---------------------------------------------------------------------------


# Closed set of event ``kind`` values the dispatcher knows how to act
# on. Adapters MUST translate provider-specific event names into this
# vocabulary; an unknown event is reported as ``parse_event() is None``
# rather than a string the dispatcher would silently no-op on.
EventKind = Literal[
    "checkout_completed",
    "subscription_started",
    "subscription_updated",
    "subscription_paused",
    "subscription_resumed",
    "subscription_cancelled",
    "payment_succeeded",
    "payment_failed",
    "refund_issued",
]


@dataclass(frozen=True, slots=True)
class NormalisedEvent:
    """Provider-agnostic webhook event shape.

    Adapters parse provider payloads into one of these. The dispatcher
    (Phase 2) reads only this object — it never sees raw provider JSON.

    Attributes:
        kind: The dispatcher branch this event takes. Closed vocabulary;
            unknown provider events return ``None`` from ``parse_event``.
        user_email: Customer email when present on the payload. Some
            event types (subscription updates) may omit it.
        external_customer_id: Provider's customer id — persisted to
            ``users.billing_customer_id`` so the portal route works.
        external_order_id: Provider's order / invoice / charge id.
            Acts as the audit anchor on ``invoice_snapshots``.
        external_subscription_id: Subscription id, ``None`` for one-shot
            charges (top-ups, refunds without a sub).
        hireex_slug: Internal product slug — the catalog (see
            :func:`core.billing.processors.catalog.resolve_external_id`)
            maps these onto provider variant ids in the OTHER direction.
        amount_cents: Positive for charges, NEGATIVE for refunds.
        currency: ISO-4217. USD on day-1; the abstraction does not gate
            other currencies but the dispatcher does.
        raw_event_id: Provider's event id. Forms the
            ``(processor_slug, raw_event_id)`` dedup key on
            ``webhook_inbox``.
        occurred_at: Provider-supplied timestamp (UTC).
        metadata: Provider-specific extra forwarded verbatim into the
            ledger / snapshot rows for after-the-fact debugging.
    """

    kind: EventKind
    user_email: str | None
    external_customer_id: str
    external_order_id: str
    external_subscription_id: str | None
    hireex_slug: str
    amount_cents: int
    currency: str
    raw_event_id: str
    occurred_at: datetime
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class CheckoutSession:
    """Result of :meth:`PaymentProcessor.start_checkout`.

    Attributes:
        url: Hosted-checkout URL the client should redirect to. Always
            absolute (``https://``).
        external_session_id: Provider's id for this checkout (LS
            checkout id, Stripe ``cs_…``, Paddle txn id). Optional when
            the provider does not surface one pre-conversion.
        expires_at: Optional UTC expiry of the URL — providers vary.
    """

    url: str
    external_session_id: str | None = None
    expires_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class RefundReceipt:
    """Result of :meth:`PaymentProcessor.refund`.

    Attributes:
        external_refund_id: Provider's refund id. Persisted on the
            negative ``invoice_snapshots`` row.
        amount_cents: How much was refunded (positive cents). When
            ``None`` was passed to :meth:`refund` this is the original
            order's net total.
        currency: Same currency the original charge ran in.
        succeeded: ``True`` when the provider acknowledged the refund.
            Adapters that perform the API call inline always return
            ``True`` (failures raise instead).
    """

    external_refund_id: str
    amount_cents: int
    currency: str
    succeeded: bool = True


@dataclass(frozen=True, slots=True)
class ProcessorHealth:
    """Result of :meth:`PaymentProcessor.health_check`.

    Lightweight enough to call from the admin dashboard every minute
    without rate-limiting the provider. Adapters cache the upstream
    probe for ~60 s themselves.

    Attributes:
        ok: True iff credentials are valid and required products
            resolve on the provider's side.
        slug: Mirror of the adapter's slug — handy when caller fans out
            health probes in parallel.
        message: Human-readable diagnostic ("api key invalid", "missing
            variant id for plan_plus", etc.).
        product_count: How many configured products the adapter found
            on the provider. ``None`` when the probe could not run.
        latency_ms: Round-trip latency of the upstream probe; ``None``
            on offline / cached short-circuits.
    """

    ok: bool
    slug: str
    message: str = ""
    product_count: int | None = None
    latency_ms: float | None = None


# ---------------------------------------------------------------------------
# Abstract base class
# ---------------------------------------------------------------------------


class PaymentProcessor(ABC):
    """Abstract base for every payment-processor adapter.

    Adapters live under :mod:`core.billing.processors.adapters` and are
    auto-imported by the package ``__init__`` so the
    :func:`registry.get` lookup is module-name-agnostic.

    Class attributes (each adapter overrides):
        slug: Stable identifier matching ``payment_processors.slug``.
        display_name: Human-readable name shown in the admin UI.
        redirect_only: ``True`` for hosted-checkout providers (LS,
            FastSpring); ``False`` for ones we drive via inline /
            embedded forms (none planned today).

    Concrete adapters NEVER read ``os.environ``. Credentials always
    arrive in the ``config`` dict at construction so secret rotation
    is a SQL update plus a registry-cache bust, not a redeploy.
    """

    slug: ClassVar[str]
    display_name: ClassVar[str]
    redirect_only: ClassVar[bool] = True

    def __init__(self, config: dict[str, Any]) -> None:
        """Persist the adapter-specific credential / endpoint config.

        Args:
            config: ``payment_processors.config_jsonb`` snapshot at
                construction time. Adapters validate the shape eagerly
                and raise on missing keys so an empty / malformed row
                fails noisily instead of at first webhook delivery.
        """
        self._config: dict[str, Any] = dict(config)

    # -------------------------------------------------------------- public
    @abstractmethod
    async def start_checkout(
        self,
        *,
        user: User,
        hireex_slug: str,
        success_url: str,
        cancel_url: str,
    ) -> CheckoutSession:
        """Open a hosted-checkout session for ``hireex_slug``.

        Args:
            user: Authenticated user — adapters typically prefill
                ``email`` and stuff ``user.id`` into ``custom_data``.
            hireex_slug: Internal product slug; the adapter resolves to
                the provider's ``external_id`` via
                :func:`core.billing.processors.catalog.resolve_external_id`.
            success_url: Post-checkout redirect on success.
            cancel_url: Post-checkout redirect on cancel.

        Returns:
            A :class:`CheckoutSession` with a ``url`` the caller
            redirects to.

        Raises:
            ProductNotMapped: ``hireex_slug`` has no catalog row.
            ValueError: Any other adapter-side validation failure.
        """

    @abstractmethod
    async def verify_webhook(
        self,
        *,
        headers: dict[str, str],
        raw_body: bytes,
    ) -> bool:
        """Verify HMAC / signature on an incoming webhook delivery.

        Args:
            headers: Lower-cased header dict from the FastAPI request.
            raw_body: Exact bytes of the request body — whitespace
                drift invalidates HMAC, so callers must pass the raw
                ``await request.body()`` output.

        Returns:
            ``True`` on a valid, in-window signature; ``False`` on
            tamper, age out of bounds, or any non-fatal mismatch.

        Raises:
            Exception: Adapters raise on misconfiguration (missing
                webhook secret) — the route maps that to HTTP 500.
        """

    @abstractmethod
    def parse_event(self, raw_body: bytes) -> NormalisedEvent | None:
        """Translate the provider event into a :class:`NormalisedEvent`.

        Args:
            raw_body: The same bytes verified by
                :meth:`verify_webhook`.

        Returns:
            A :class:`NormalisedEvent` for events the dispatcher knows
            how to act on. ``None`` for events we accept but do not
            mutate state for (the route returns 204 in that case).
        """

    @abstractmethod
    async def refund(
        self,
        *,
        external_order_id: str,
        amount_cents: int | None = None,
    ) -> RefundReceipt:
        """Issue a refund on a previous charge.

        Args:
            external_order_id: The provider's order / invoice id from
                a prior :class:`NormalisedEvent`.
            amount_cents: ``None`` for full refund, otherwise positive
                cents to refund (partial refund).

        Returns:
            A :class:`RefundReceipt` with the provider's refund id.
        """

    @abstractmethod
    async def get_portal_url(self, *, user: User) -> str:
        """Return a customer self-service portal URL for ``user``.

        Args:
            user: Authenticated user with an ``billing_customer_id``
                already on file.

        Returns:
            One-time-use portal URL — clients must not cache.
        """

    @abstractmethod
    async def health_check(self) -> ProcessorHealth:
        """Lightweight probe of credentials + configured products.

        Returns:
            A :class:`ProcessorHealth` snapshot the admin dashboard
            renders. Implementations cache the upstream call for ~60 s
            so a hot-reload of the dashboard does not rate-limit the
            provider's API.
        """
