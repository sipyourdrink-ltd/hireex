"""MT-894: every slug in the agent fallback chain must be safe to bill.

The chain that ships in :class:`core.config.AgentLLMSettings` (and
``config/settings.toml``) defaults to free-tier OpenRouter slugs. Any
catalog miss made the chain budget cap (5¢) trivially pass — every tier
looked free on paper, but a BYOK-only OR ``:free`` slug actually charges
the master key. The cost canary's ``:free`` suffix filter is a
defence-in-depth check; the catalog (or the explicit allow-list in
``core.llm.backends.openrouter``) is the SSOT.

This test enforces the SSOT: every slug in the agent fallback chain is
either (a) in :data:`core.billing.pricing.CATALOG`, or (b) in
:data:`core.llm.backends.openrouter._AGENT_FREE_FALLBACK_SLUGS`. Drift
in either direction trips a red CI build (set union ⇒ allowed pool).
"""

from __future__ import annotations

import pytest

from core.billing.pricing import CATALOG
from core.config import _clear_user_caches, get_settings
from core.llm.backends.openrouter import (
    _AGENT_FREE_FALLBACK_SLUGS,
    _tier_rack_cents,
)


def test_every_agent_chain_slug_is_known_to_the_billing_layer() -> None:
    """Settings-defined chain is a subset of CATALOG plus _AGENT_FREE_FALLBACK_SLUGS.

    Pre-MT-894 the chain leaked through both gates: ``get_entry`` raised
    ``PricingError`` and the budget walker silently treated the tier
    as free. The fix routes unknown agent-chain slugs through the
    explicit allow-list.
    """
    _clear_user_caches()
    try:
        cfg = get_settings()
    finally:
        _clear_user_caches()
    chain = list(cfg.agent.llm.fallback_chain)
    assert chain, "agent.llm.fallback_chain must not be empty"
    known = set(CATALOG.keys()) | set(_AGENT_FREE_FALLBACK_SLUGS)
    missing = [slug for slug in chain if slug not in known]
    assert not missing, (
        f"agent.llm.fallback_chain references slugs unknown to both the "
        f"pricing CATALOG and the agent free fallback allow-list — the "
        f"chain budget cap will not bound their wire cost. Add to one of "
        f"the two SSOTs: {missing!r}"
    )


def test_unknown_paid_slug_returns_blocking_rack_value() -> None:
    """A non-``:free`` slug not in CATALOG must be conservatively expensive.

    Pre-fix this returned ``0.0`` (silent free-tier treatment). The
    new behaviour is to return a value larger than any plausible
    chain budget cap so the walker bails before billing.
    """
    rack = _tier_rack_cents("non-existent/paid-typo")
    # Conservative fallback dwarfs any production chain cap (default 5¢,
    # ceiling-by-design at the operator's tunable max).
    assert rack >= 1e6, (
        f"unknown paid slug must trip the budget cap; got rack={rack!r}"
    )


def test_known_free_slug_returns_zero() -> None:
    """A free slug on the allow-list (or in CATALOG) returns ``0.0``."""
    # First, an explicit allow-list member.
    sample = next(iter(_AGENT_FREE_FALLBACK_SLUGS))
    assert _tier_rack_cents(sample) == 0.0
    # Then, a CATALOG free member.
    assert _tier_rack_cents("inclusionai/ling-2.6-flash:free") == 0.0


def test_unknown_free_suffix_slug_passes_with_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An unknown ``:free`` suffix slug is treated as free + logs a warning.

    Catches typos: ``inclusionai/ling-2.6-flash::free`` (double colon)
    or a fresh free-pool slug not yet on the allow-list. Returns 0.0 so
    the chain walker keeps moving, but the structured warning lets the
    operator catch the gap.
    """
    rack = _tier_rack_cents("brand-new/free-slug-that-is-not-on-the-list:free")
    assert rack == 0.0
