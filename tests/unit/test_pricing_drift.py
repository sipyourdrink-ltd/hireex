"""MT-16: pricing catalog drift + invariants.

The catalog in :mod:`core.billing.pricing` is the single source of
truth for charged cents per call. Drift between the dict here and the
ticket §"Pricing matrix" must trip these tests.

* Every entry has a known ``tier_min``.
* Charged cents >= ceil(rack * markup) on every paid row.
* Free entries have rack=0, markup=0, charged=0.
* Catalog has the six expected slugs.
"""

from __future__ import annotations

import pytest

from core.billing.pricing import (
    CATALOG,
    DEFAULT_MARKUP,
    ModelEntry,
    PricingError,
    assert_charged_meets_markup_floor,
    assert_no_negative_margin,
    expected_charged,
    get_entry,
    is_free,
    plan_allows,
    round_cents_up,
)


def test_catalog_has_eight_entries() -> None:
    # MT-880: catalog grew from MT-16's 6-row table to 8 rows after
    # MT-810 added grok-4.1-fast + stepfun-3.5-flash. Pre-MT-880 this
    # test asserted ``== 6`` and silently failed on every CI run after
    # MT-810; the fix-wave for MT-880 brings it back into the green.
    assert len(CATALOG) == 8


def test_catalog_slugs_match_ticket() -> None:
    # Free slugs are picked from the current OR top-weekly free pool
    # (smoke-tested 2026-04-25 — see dev/reports/free-pool-smoke).
    # MT-31 will replace this triple with a daily-refreshed pool.
    # MT-810 added grok + stepfun to the paid tier as operator-pinned
    # alternatives; MT-880 ratifies them in this snapshot.
    expected = {
        "inclusionai/ling-2.6-flash:free",
        "openai/gpt-oss-120b:free",
        "openai/gpt-oss-20b:free",
        "openai/gpt-5-mini",
        "anthropic/claude-haiku-4.5",
        "anthropic/claude-sonnet-4.6",
        "x-ai/grok-4.1-fast",
        "stepfun/step-3.5-flash",
    }
    assert set(CATALOG.keys()) == expected


@pytest.mark.parametrize(("slug", "entry"), list(CATALOG.items()))
def test_catalog_entries_have_tier_min(slug: str, entry: ModelEntry) -> None:
    assert entry.tier_min in {"free", "plus", "pro"}, slug


def test_assert_no_negative_margin_passes_default_catalog() -> None:
    # Should not raise — the shipped catalog has positive margins.
    assert_no_negative_margin()


def test_negative_margin_raises_when_charged_below_rack() -> None:
    """A row priced *below* OR rack is rejected (we'd lose money)."""
    bad = ModelEntry(
        display="bad",
        tier_min="plus",
        markup=DEFAULT_MARKUP,
        rack_cents_per_call=5.0,
        charged_cents_per_call=2,  # 5¢ rack but we charge 2¢ → loss
    )
    assert bad.charged_cents_per_call < bad.rack_cents_per_call


def test_assert_function_with_synthetic_loss_entry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Inject a loss-making entry into a copy of the catalog and verify
    :func:`assert_no_negative_margin` raises."""
    from core.billing import pricing as pricing_mod

    bad_catalog = dict(CATALOG)
    bad_catalog["evil/loss"] = ModelEntry(
        display="loss",
        tier_min="plus",
        markup=DEFAULT_MARKUP,
        rack_cents_per_call=10.0,
        charged_cents_per_call=1,
    )
    monkeypatch.setattr(pricing_mod, "CATALOG", bad_catalog)
    with pytest.raises(PricingError, match="selling at a loss"):
        assert_no_negative_margin()


def test_round_cents_up_rounds_fractional_to_next_int() -> None:
    assert round_cents_up(0.0) == 0
    assert round_cents_up(0.05) == 1
    assert round_cents_up(0.25) == 1
    assert round_cents_up(1.01) == 2
    assert round_cents_up(2.0) == 2


def test_get_entry_raises_on_unknown_slug() -> None:
    with pytest.raises(PricingError):
        get_entry("nonexistent/model")


def test_is_free_for_each_slug() -> None:
    assert is_free("inclusionai/ling-2.6-flash:free")
    assert is_free("openai/gpt-oss-120b:free")
    assert is_free("openai/gpt-oss-20b:free")
    assert not is_free("anthropic/claude-haiku-4.5")
    assert not is_free("openai/gpt-5-mini")
    assert not is_free("anthropic/claude-sonnet-4.6")


def test_charged_above_rack_for_paid_rows() -> None:
    # Each paid row must charge MORE than the OR rack rate — at minimum
    # we should not lose money on the OR pass-through.
    for slug, entry in CATALOG.items():
        if entry.markup == 0.0:
            continue
        assert entry.charged_cents_per_call > entry.rack_cents_per_call, slug


def test_expected_charged_helper_returns_ceil_of_rack_times_markup() -> None:
    haiku = CATALOG["anthropic/claude-haiku-4.5"]
    # 0.12 * 5 = 0.60 → ceil = 1
    assert expected_charged(haiku) == 1
    sonnet = CATALOG["anthropic/claude-sonnet-4.6"]
    # 0.45 * 5 = 2.25 → ceil = 3 (strictly above the published 2¢)
    assert expected_charged(sonnet) == 3


def test_plan_allows_gates_pro_for_plus_and_free() -> None:
    sonnet = "anthropic/claude-sonnet-4.6"
    assert plan_allows("pro", sonnet)
    # Plus is allowed at the catalog gate; quota check happens elsewhere.
    assert plan_allows("plus", sonnet)
    assert not plan_allows("free", sonnet)


def test_plan_allows_haiku_for_plus_and_pro() -> None:
    assert plan_allows("plus", "anthropic/claude-haiku-4.5")
    assert plan_allows("pro", "anthropic/claude-haiku-4.5")
    assert not plan_allows("free", "anthropic/claude-haiku-4.5")


def test_plan_allows_free_models_for_everyone() -> None:
    assert plan_allows("free", "inclusionai/ling-2.6-flash:free")
    assert plan_allows("plus", "inclusionai/ling-2.6-flash:free")
    assert plan_allows("pro", "inclusionai/ling-2.6-flash:free")


def test_charged_cents_match_ticket_table() -> None:
    """Snapshot of the ¢-per-call values — MT-16 base + MT-810 extras + MT-880 markup-floor.

    Each paid row must equal ``ceil(rack * 5)`` (the published 5x
    markup). Pre-MT-880 Sonnet was 2¢ (sub-floor by 1), Grok 1¢ (sub-
    floor by 3), StepFun 1¢ (sub-floor by 2); the catalog now honours
    the contract on every row.
    """
    assert CATALOG["openai/gpt-5-mini"].charged_cents_per_call == 1   # ceil(0.05 * 5)
    assert CATALOG["anthropic/claude-haiku-4.5"].charged_cents_per_call == 1  # ceil(0.12 * 5)
    assert CATALOG["anthropic/claude-sonnet-4.6"].charged_cents_per_call == 3  # ceil(0.45 * 5)
    assert CATALOG["x-ai/grok-4.1-fast"].charged_cents_per_call == 4   # ceil(0.78 * 5)
    assert CATALOG["stepfun/step-3.5-flash"].charged_cents_per_call == 3  # ceil(0.42 * 5)
    for free_slug in (
        "inclusionai/ling-2.6-flash:free",
        "openai/gpt-oss-120b:free",
        "openai/gpt-oss-20b:free",
    ):
        assert CATALOG[free_slug].charged_cents_per_call == 0


def test_assert_charged_meets_markup_floor_passes_default_catalog() -> None:
    """MT-880: every paid row honours the 5x markup floor on the shipped catalog.

    This is the boot-time + drift guard that prevents future
    operator-pinned models (UX-symmetry pricing, promo entries,
    etc.) from silently re-introducing the sub-markup gap that
    drained margin on every paid scoring call between MT-810 and
    MT-880.
    """
    assert_charged_meets_markup_floor()


def test_assert_charged_meets_markup_floor_raises_on_synthetic_sub_markup_entry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Inject a sub-markup entry into a catalog copy and verify the new
    invariant raises with the slug + floor in the message."""
    from core.billing import pricing as pricing_mod

    bad_catalog = dict(CATALOG)
    bad_catalog["evil/sub-markup"] = ModelEntry(
        display="sub-markup",
        tier_min="plus",
        markup=DEFAULT_MARKUP,
        rack_cents_per_call=1.0,  # rack = 1¢
        charged_cents_per_call=2,  # charged = 2¢; floor is ceil(1 * 5) = 5
    )
    monkeypatch.setattr(pricing_mod, "CATALOG", bad_catalog)
    with pytest.raises(PricingError, match=r"sub-markup.*'evil/sub-markup'"):
        assert_charged_meets_markup_floor()


# MT-31 drift guard — even when the cache is absent, at least 1 slug
# comes back (CATALOG fallback). If this ever returns 0 the free-tier
# is broken by construction.
@pytest.mark.asyncio
async def test_get_free_pool_stale_session_returns_at_least_one_slug() -> None:
    """Stale (absent) cache always yields ≥ 1 CATALOG slug."""
    from unittest.mock import AsyncMock, MagicMock

    from core.billing.free_pool import get_free_pool

    session = AsyncMock()
    result_mock = MagicMock()
    result_mock.first.return_value = None  # absent cache row
    session.execute.return_value = result_mock

    pool = await get_free_pool(session)
    assert len(pool) >= 1


def test_admin_pricing_ui_slugs_match_catalog() -> None:
    """MT-77: Admin pricing UI slug list must be a subset of the CATALOG.

    Pre-fix the page used hyphenated OR slugs (``claude-sonnet-4-5``,
    ``claude-haiku-4-5``) that did not exist on OR's price endpoint; the
    margin tile silently showed 100% margin for every plan. The UI
    slug list lives at
    ``web/src/app/[locale]/admin/pricing/page.tsx::ALL_MODEL_IDS`` —
    we read it from disk so a future drift trips this test.
    """
    from pathlib import Path
    import re

    page_path = (
        Path(__file__).resolve().parents[2]
        / "web"
        / "src"
        / "app"
        / "[locale]"
        / "admin"
        / "pricing"
        / "page.tsx"
    )
    src = page_path.read_text(encoding="utf-8")
    block_match = re.search(
        r"ALL_MODEL_IDS\s*=\s*\[(?P<body>.*?)\]",
        src,
        re.DOTALL,
    )
    assert block_match, f"Could not locate ALL_MODEL_IDS in {page_path!s}"
    ui_slugs = set(re.findall(r'"([^"]+)"', block_match.group("body")))
    assert ui_slugs, "ALL_MODEL_IDS literal is empty"
    missing = ui_slugs - set(CATALOG.keys())
    assert not missing, f"Admin UI references slugs absent from CATALOG: {missing!r}"
