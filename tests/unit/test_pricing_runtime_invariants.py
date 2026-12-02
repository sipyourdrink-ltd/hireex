"""MT-887 + MT-896: runtime catalog invariants for pricing.py.

Pre-fix the catalog invariants ran ONCE at FastAPI boot. A runtime
mutation (admin pricing PATCH, ``app_settings`` override, monkey-
patched test fixture, hot-reloaded module) drifted silently and the
wallet kept charging the user 0¢ on a paid call OR letting a sub-
markup row land in CATALOG.

The fix in :mod:`core.billing.pricing` wires three new invariants:
  * :func:`assert_no_zero_charged_for_paid`  — MT-887
  * :func:`assert_min_margin`                — MT-896
  * :func:`assert_runtime_invariants`        — orchestrator called
    on every wallet quote hot path.

These tests prove each invariant raises on the targeted drift and
that the shipped catalog still passes every gate.
"""

from __future__ import annotations

import pytest

from core.billing.pricing import (
    CATALOG,
    DEFAULT_MARKUP,
    ModelEntry,
    PricingError,
    assert_min_margin,
    assert_no_zero_charged_for_paid,
    assert_runtime_invariants,
)


def test_no_zero_charged_for_paid_passes_default_catalog() -> None:
    """The shipped catalog has charged > 0 on every paid row."""
    assert_no_zero_charged_for_paid()


def test_no_zero_charged_for_paid_raises_when_paid_row_has_zero(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """MT-887: a runtime patch that zeroes a paid row's charged_cents
    must trip the new invariant with the offending slug in the
    message.
    """
    from core.billing import pricing as pricing_mod

    bad_catalog = dict(CATALOG)
    bad_catalog["evil/free-paid"] = ModelEntry(
        display="Zero Paid",
        tier_min="plus",
        markup=DEFAULT_MARKUP,
        rack_cents_per_call=0.10,
        charged_cents_per_call=0,  # MT-887 admin PATCH foot-gun
    )
    monkeypatch.setattr(pricing_mod, "CATALOG", bad_catalog)
    with pytest.raises(PricingError, match=r"zero-charged-for-paid.*'evil/free-paid'"):
        assert_no_zero_charged_for_paid()


def test_no_zero_charged_for_paid_skips_free_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Free rows legitimately charge zero; the invariant must not
    false-positive on them."""
    from core.billing import pricing as pricing_mod

    catalog = dict(CATALOG)
    catalog["fixture/free"] = ModelEntry(
        display="Free",
        tier_min="free",
        markup=0.0,
        rack_cents_per_call=0.0,
        charged_cents_per_call=0,
    )
    monkeypatch.setattr(pricing_mod, "CATALOG", catalog)
    assert_no_zero_charged_for_paid()  # would raise if buggy


def test_assert_min_margin_default_threshold_passes_default_catalog() -> None:
    """MT-896: every paid row in the shipped catalog clears the 15%
    margin floor. Pre-MT-880 Grok at 1¢ rack=0.78¢ was at +28%; today
    the row charges 4¢ → margin >400% so the floor passes by miles.
    """
    assert_min_margin()


def test_assert_min_margin_raises_when_rack_hike_thins_margin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """MT-896 repro shape: an OR-side rack bump on Grok 4.1 fast that
    HireEx hasn't mirrored in CATALOG drops margin below the 15%
    threshold; the daily cron / hot path must alarm.
    """
    from core.billing import pricing as pricing_mod

    drift_catalog = dict(CATALOG)
    drift_catalog["x-ai/grok-4.1-fast"] = ModelEntry(
        display="Grok 4.1 fast",
        tier_min="plus",
        markup=DEFAULT_MARKUP,
        # Simulate OR raising input price: rack jumps from 0.78 to 3.7,
        # charged stays pinned at 4¢ (operator forgot to bump catalog).
        # Margin = (4 - 3.7) / 3.7 ≈ 8.1% < 15% threshold.
        rack_cents_per_call=3.7,
        charged_cents_per_call=4,
    )
    monkeypatch.setattr(pricing_mod, "CATALOG", drift_catalog)
    with pytest.raises(PricingError, match=r"thin-margin.*grok-4\.1-fast"):
        assert_min_margin()


def test_assert_min_margin_zero_rack_paid_row_is_structurally_broken(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """MT-896: a paid row with rack_cents_per_call == 0 cannot honour
    the margin invariant by construction; surface as PricingError so
    the operator notices the catalog drift instead of silently
    dividing by zero or passing.
    """
    from core.billing import pricing as pricing_mod

    catalog = dict(CATALOG)
    catalog["evil/zero-rack-paid"] = ModelEntry(
        display="Zero rack paid",
        tier_min="plus",
        markup=DEFAULT_MARKUP,
        rack_cents_per_call=0.0,
        charged_cents_per_call=5,
    )
    monkeypatch.setattr(pricing_mod, "CATALOG", catalog)
    with pytest.raises(PricingError, match=r"zero-rack-for-paid"):
        assert_min_margin()


def test_assert_min_margin_accepts_lower_threshold_during_promo(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """MT-896: operators can tighten or relax the threshold; a 5%
    floor passes the same drift that a 15% floor would reject.
    """
    from core.billing import pricing as pricing_mod

    drift_catalog = dict(CATALOG)
    drift_catalog["x-ai/grok-4.1-fast"] = ModelEntry(
        display="Grok 4.1 fast",
        tier_min="plus",
        markup=DEFAULT_MARKUP,
        rack_cents_per_call=3.7,
        charged_cents_per_call=4,  # ~8% margin
    )
    monkeypatch.setattr(pricing_mod, "CATALOG", drift_catalog)
    # Default 15% raises.
    with pytest.raises(PricingError):
        assert_min_margin()
    # A 5% promo threshold accepts the same drift.
    assert_min_margin(threshold=0.05)


def test_assert_runtime_invariants_passes_default_catalog() -> None:
    """The orchestrator call passes on the shipped catalog — guards
    every contract at once."""
    assert_runtime_invariants()


def test_assert_runtime_invariants_chains_zero_paid_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """MT-887: the orchestrator must surface a zero-charged paid row.
    """
    from core.billing import pricing as pricing_mod

    catalog = dict(CATALOG)
    catalog["evil/free-paid"] = ModelEntry(
        display="Zero Paid",
        tier_min="plus",
        markup=DEFAULT_MARKUP,
        rack_cents_per_call=0.10,
        charged_cents_per_call=0,
    )
    monkeypatch.setattr(pricing_mod, "CATALOG", catalog)
    with pytest.raises(PricingError, match=r"zero-charged-for-paid"):
        assert_runtime_invariants()


def test_assert_runtime_invariants_chains_markup_floor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The orchestrator surfaces the existing markup-floor breach
    (MT-880 contract) so the runtime hook closes the same drift the
    boot-only check used to catch."""
    from core.billing import pricing as pricing_mod

    catalog = dict(CATALOG)
    catalog["evil/sub-floor"] = ModelEntry(
        display="Sub floor",
        tier_min="plus",
        markup=5.0,  # explicit per-row markup
        rack_cents_per_call=1.0,
        charged_cents_per_call=2,  # floor = 5¢, sub-floor by 3
    )
    monkeypatch.setattr(pricing_mod, "CATALOG", catalog)
    with pytest.raises(PricingError, match=r"sub-markup"):
        assert_runtime_invariants()
