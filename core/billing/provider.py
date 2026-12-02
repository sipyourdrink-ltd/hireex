"""Billing-provider switch (``HIREEX_BILLING__PROVIDER``).

Billing is opt-in. The provider defaults to ``"none"``: no payment
processor is built, the checkout / portal / top-up routes answer
"billing disabled", and every webhook route rejects deliveries. An
operator enables billing by setting ``HIREEX_BILLING__PROVIDER`` to
``lemonsqueezy`` (with their own ``LEMONSQUEEZY_*`` credentials and store
id) or ``manual`` (the stub adapter, for tests and dry runs).

The value is read from the environment on every call so a test or an
operator change does not depend on a process-wide settings cache.
"""

from __future__ import annotations

from core.config import BillingSettings

BILLING_DISABLED_DETAIL = "Billing is disabled on this deployment."


class BillingDisabledError(RuntimeError):
    """Raised when a billing operation runs while the provider is ``none``."""


def billing_provider() -> str:
    """Return the configured provider slug (``none`` when billing is off)."""
    return BillingSettings().provider


def billing_enabled() -> bool:
    """Return ``True`` when any billing provider is configured."""
    return billing_provider() != "none"


def lemonsqueezy_enabled() -> bool:
    """Return ``True`` when the Lemon Squeezy provider is configured."""
    return billing_provider() == "lemonsqueezy"


def ensure_billing_enabled() -> None:
    """Raise :class:`BillingDisabledError` when billing is off."""
    if not billing_enabled():
        raise BillingDisabledError(BILLING_DISABLED_DETAIL)


__all__ = [
    "BILLING_DISABLED_DETAIL",
    "BillingDisabledError",
    "billing_enabled",
    "billing_provider",
    "ensure_billing_enabled",
    "lemonsqueezy_enabled",
]
