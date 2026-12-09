"""Provider-agnostic payment processor abstraction (MT-947 Phase 1).

A single ABC + registry / catalog pair lets HireEx swap payment
providers (Lemon Squeezy → Stripe → Paddle → ...) by writing one
adapter file and seeding two table rows. No call-site changes outside
the adapter package, no env-var rotation per processor.

The adapter package never reads ``os.environ`` at runtime — every
adapter pulls its credentials from
``payment_processors.config_jsonb`` at construction. The migration that
ships this package backfills the LS row from existing env values once
so the cut-over is zero-downtime; rotation thereafter is a single SQL
UPDATE (or admin-UI edit in Phase 3).

Public surface — kept intentionally tiny so the rest of the codebase
can import what it needs without learning the internals:

* :class:`PaymentProcessor` — the ABC every adapter implements.
* :class:`NormalisedEvent` / :class:`CheckoutSession` /
  :class:`RefundReceipt` / :class:`ProcessorHealth` — wire-format
  dataclasses passed across the seam.
* :class:`ProductNotMapped` — raised by the catalog helper when a
  hireex slug has no row for the active processor.
* :func:`get_active` / :func:`get` — registry entry points.
* :func:`resolve_external_id` — catalog lookup helper.
"""

from __future__ import annotations

from core.billing.processors.base import (
    CheckoutSession,
    NormalisedEvent,
    PaymentProcessor,
    ProcessorHealth,
    ProductNotMapped,
    RefundReceipt,
)
from core.billing.processors.catalog import resolve_external_id
from core.billing.processors.registry import (
    BillingDisabled,
    PaymentProcessorNotFound,
    get,
    get_active,
)

__all__ = [
    "BillingDisabled",
    "CheckoutSession",
    "NormalisedEvent",
    "PaymentProcessor",
    "PaymentProcessorNotFound",
    "ProcessorHealth",
    "ProductNotMapped",
    "RefundReceipt",
    "get",
    "get_active",
    "resolve_external_id",
]
