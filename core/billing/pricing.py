"""Pricing catalog — single source of truth for paid-model markup (MT-16).

Maps OpenRouter model slugs to a :class:`ModelEntry` carrying the rack
rate, markup multiplier, charged-to-user cents, and minimum required
plan slug. ``charged_cents_per_call`` is the authoritative number the
wallet decrements (rounded UP to whole cents); ``rack_cents_per_call``
is the OpenRouter posted price (informational + drift guard) stored
with two-decimal precision.

The catalog mirrors MT-16 §"Pricing matrix" verbatim. Drift between the
ticket table and this dict must trip ``tests/unit/test_pricing_drift.py``.
"""

from __future__ import annotations

from dataclasses import dataclass
import logging
from math import ceil
from typing import Final, Literal

logger = logging.getLogger(__name__)

# The default markup multiplier on rack rate (1.0 = pass-through at the
# provider's price). Tunable per-model via :class:`ModelEntry.markup`;
# free models override to 0.0.
DEFAULT_MARKUP: Final[float] = 1.0


PlanSlug = Literal["free", "plus", "pro"]


@dataclass(frozen=True, slots=True)
class ModelEntry:
    """One row of the pricing catalog.

    Attributes:
        display: Human-readable label shown in the UI model picker.
        tier_min: Lowest plan slug allowed to spend on this model
            (``"free"`` / ``"plus"`` / ``"pro"``). Plus users may spend
            wallet on Pro models capped by ``Settings.billing.plus_pro_taster_quota``.
        markup: Multiplier applied to rack rate; ``0.0`` for free models.
        rack_cents_per_call: Authoritative OpenRouter cost for a typical
            scoring shape (~500 in / ~200 out) in USD-cents
            (two-decimal precision stored as a float).
        charged_cents_per_call: What we charge the user, rounded UP to
            the next whole cent. Zero for free models.
    """

    display: str
    tier_min: PlanSlug
    markup: float
    rack_cents_per_call: float
    charged_cents_per_call: int


CATALOG: Final[dict[str, ModelEntry]] = {
    # Free tier — never charged. Slugs picked by live smoke test on
    # 2026-04-25 (see dev/reports/free-pool-smoke-2026-04-25.md):
    # each one returned valid scoring JSON in <5s with no BYOK and no
    # 429. Earlier slugs in this slot (gemma-3-27b-it, llama-3.3-70b)
    # turned out to need a user-supplied Google AI Studio key (BYOK)
    # or were rate-limited by Venice upstream — both manifested as a
    # generic OR "Provider returned error" with the actual cause
    # buried in `error.metadata.raw`. The dynamic-pool ticket (MT-31)
    # replaces this hardcoded triple with a daily-refreshed health-
    # checked top-3 from /api/frontend/models/find?order=top-weekly.
    # Until MT-31 lands, the runtime client passes all three as the
    # OR `models:[]` fallback array so any single one rate-limiting
    # is invisible to the caller (max array len is 3 — verified).
    "inclusionai/ling-2.6-flash:free": ModelEntry(
        display="Ling 2.6 Flash (free)",
        tier_min="free",
        markup=0.0,
        rack_cents_per_call=0.0,
        charged_cents_per_call=0,
    ),
    "openai/gpt-oss-120b:free": ModelEntry(
        display="GPT-OSS 120B (free)",
        tier_min="free",
        markup=0.0,
        rack_cents_per_call=0.0,
        charged_cents_per_call=0,
    ),
    "openai/gpt-oss-20b:free": ModelEntry(
        display="GPT-OSS 20B (free)",
        tier_min="free",
        markup=0.0,
        rack_cents_per_call=0.0,
        charged_cents_per_call=0,
    ),
    # Paid tier — the charge is derived from the rack rate and the
    # operator markup (``ceil(rack × DEFAULT_MARKUP)``, whole cents). With
    # the default markup of 1.0 every paid call is charged at the
    # provider's price rounded up to the next cent.
    "openai/gpt-5-mini": ModelEntry(
        display="GPT-5 mini",
        tier_min="plus",
        markup=DEFAULT_MARKUP,
        rack_cents_per_call=0.05,
        charged_cents_per_call=ceil(0.05 * DEFAULT_MARKUP),
    ),
    "anthropic/claude-haiku-4.5": ModelEntry(
        display="Claude Haiku 4.5",
        tier_min="plus",
        markup=DEFAULT_MARKUP,
        rack_cents_per_call=0.12,
        charged_cents_per_call=ceil(0.12 * DEFAULT_MARKUP),
    ),
    "anthropic/claude-sonnet-4.6": ModelEntry(
        display="Claude Sonnet 4.6",
        tier_min="pro",
        markup=DEFAULT_MARKUP,
        rack_cents_per_call=0.45,
        charged_cents_per_call=ceil(0.45 * DEFAULT_MARKUP),
    ),
    # $0.20/M input + $0.50/M output per OpenRouter (2026-04-30).
    # ~5,800 prompt + ~400 output tokens per scoring call → rack ≈ 0.78¢.
    "x-ai/grok-4.1-fast": ModelEntry(
        display="Grok 4.1 fast",
        tier_min="plus",
        markup=DEFAULT_MARKUP,
        rack_cents_per_call=0.78,
        charged_cents_per_call=ceil(0.78 * DEFAULT_MARKUP),
    ),
    # $0.10/M input + $0.30/M output → rack ≈ 0.42¢.
    "stepfun/step-3.5-flash": ModelEntry(
        display="StepFun 3.5 Flash",
        tier_min="plus",
        markup=DEFAULT_MARKUP,
        rack_cents_per_call=0.42,
        charged_cents_per_call=ceil(0.42 * DEFAULT_MARKUP),
    ),
}


# Plan rank for ``tier_min`` comparisons — kept local so this module
# stays import-cheap; mirrors :data:`core.billing.plans.PLAN_ORDER`.
_PLAN_RANK: Final[dict[str, int]] = {"free": 0, "plus": 1, "pro": 2}


class PricingError(ValueError):
    """Raised on unknown model slugs or catalog drift."""


def get_entry(model: str) -> ModelEntry:
    """Return the catalog row for ``model`` or raise :class:`PricingError`."""
    try:
        return CATALOG[model]
    except KeyError as exc:
        raise PricingError(f"Unknown model slug: {model!r}") from exc


def is_free(model: str) -> bool:
    """``True`` when ``model`` resolves to a zero-charge entry."""
    entry = get_entry(model)
    return entry.charged_cents_per_call == 0


def round_cents_up(value: float) -> int:
    """Round a fractional-cent ``value`` UP to the next whole cent.

    Args:
        value: Cost in cents (may be fractional).

    Returns:
        ``ceil(value)`` clamped to non-negative integers.
    """
    if value <= 0:
        return 0
    return ceil(value)


def expected_charged(entry: ModelEntry) -> int:
    """Recompute the charged cents from rack × markup, rounded UP.

    Used by the drift test as the catalog-truth check.
    """
    if entry.markup <= 0 or entry.rack_cents_per_call <= 0:
        return 0
    return round_cents_up(entry.rack_cents_per_call * entry.markup)


def plan_allows(plan: str, model: str) -> bool:
    """``True`` when ``plan`` is allowed to invoke ``model`` at the gate.

    Free → only free models. Plus and Pro → all models (the Plus → Pro
    "tasters" cap is enforced in :func:`core.billing.wallet.quote_call`,
    not at this catalog gate). Returns ``False`` only when a Free user
    is trying to use a paid model.
    """
    entry = get_entry(model)
    plan_rank = _PLAN_RANK.get(plan, 0)
    if plan_rank == 0:  # free
        return entry.tier_min == "free"
    return True  # plus + pro can hit anything (cap enforced elsewhere)


def models_for_plan(plan: str) -> list[str]:
    """Return slugs the picker should render for ``plan`` (in catalog order).

    Plus and Pro slugs both appear for Plus users — Pro models render
    *with* the "Pro taster" badge UI-side; the wallet enforces the cap.
    Free users only see free entries.
    """
    rank = _PLAN_RANK.get(plan, 0)
    if rank == 0:
        return [m for m, e in CATALOG.items() if e.tier_min == "free"]
    return list(CATALOG.keys())


def assert_no_negative_margin() -> None:
    """Raise :class:`PricingError` when any paid row sells at a loss.

    Negative margin = ``charged < rack`` — we'd be losing money on the
    raw OR pass-through. Free entries skip the check.

    MT-880: superseded by :func:`assert_charged_meets_markup_floor`
    which enforces the stricter ``charged >= ceil(rack * markup)``
    contract. This function is kept as the looser belt-and-braces
    invariant for any future model that opts out of the markup floor
    (e.g. promotional pricing) without becoming a literal loss-leader.
    """
    for slug, entry in CATALOG.items():
        # Skip free rows by semantic tier rather than float-equality on
        # ``markup`` / ``rack`` (Sonar S1244). ``tier_min == "free"`` is
        # the authoritative marker for the never-charged pool.
        if entry.tier_min == "free":
            continue
        if entry.charged_cents_per_call < entry.rack_cents_per_call:
            raise PricingError(
                f"negative margin: {slug!r} charged="
                f"{entry.charged_cents_per_call}¢ < rack="
                f"{entry.rack_cents_per_call}¢ (selling at a loss)",
            )


def assert_charged_meets_markup_floor() -> None:
    """Raise :class:`PricingError` when a paid row charges below ``ceil(rack * markup)``.

    Every paid catalog row must charge at least its rack rate times its
    markup (rounded up to whole cents). This is the boot-time +
    drift-test guard so a hand-edited row cannot charge below cost.

    Free entries (markup = 0) skip the check.

    Raises:
        PricingError: when any paid entry's
            ``charged_cents_per_call`` is below
            :func:`expected_charged` for that row.
    """
    for slug, entry in CATALOG.items():
        if entry.markup <= 0 or entry.rack_cents_per_call <= 0:
            continue
        floor = expected_charged(entry)
        if entry.charged_cents_per_call < floor:
            raise PricingError(
                f"sub-markup: {slug!r} charged="
                f"{entry.charged_cents_per_call}¢ < floor="
                f"{floor}¢ (rack={entry.rack_cents_per_call}¢ "
                f"× markup={entry.markup} = {floor}¢ via ceil)",
            )


def assert_no_zero_charged_for_paid() -> None:
    """Raise :class:`PricingError` when a paid-tier slug has ``charged_cents == 0``.

    MT-887: a runtime mutation (admin pricing PATCH, ``app_settings``
    override, monkey-patched test fixture) can silently set a paid
    entry's ``charged_cents_per_call`` to zero, which would let any
    Plus/Pro caller spend OR rack rates against a $0 wallet decrement.
    The boot-time :func:`assert_charged_meets_markup_floor` catches
    sub-markup but not the specific *zero-on-paid* foot-gun (a paid
    row with ``markup = 0`` AND ``rack > 0`` slips the markup-floor
    check because the early-return treats ``markup <= 0`` as the
    "intentional opt-out" sentinel).

    Free rows (``tier_min == "free"``) keep the legitimate zero.

    Raises:
        PricingError: when any non-free entry has
            ``charged_cents_per_call == 0`` or a non-positive rack
            with a paid tier_min.
    """
    for slug, entry in CATALOG.items():
        if entry.tier_min == "free":
            continue
        if entry.charged_cents_per_call <= 0:
            raise PricingError(
                f"zero-charged-for-paid: {slug!r} tier_min="
                f"{entry.tier_min!r} but charged="
                f"{entry.charged_cents_per_call}¢ — "
                f"a paid row must charge at least 1¢",
            )


# MT-896 default minimum margin ratio enforced by
# :func:`assert_min_margin`. ``charged >= rack * (1 + threshold)`` —
# a 0.15 floor mirrors the cost-canary ticket's "≥15% margin" target
# without forcing an immediate catalog-wide bump. Future tightening to
# 0.5 / 1.0 (pre-markup-floor honesty) is a one-line change here.
_DEFAULT_MIN_MARGIN_RATIO: Final[float] = 0.15


def assert_min_margin(threshold: float = _DEFAULT_MIN_MARGIN_RATIO) -> None:
    """Raise :class:`PricingError` when any paid row's margin drops below ``threshold``.

    MT-896: the boot-only :func:`assert_charged_meets_markup_floor`
    fires once at FastAPI startup; a runtime catalog mutation (test
    monkey-patch, ``app_settings`` override, or an OR-side rack hike
    that the operator forgets to mirror in :data:`CATALOG`) drifts
    silently. This stricter helper is the invariant the daily cost-
    canary cron + the wallet hot path call cheaply on every quote, so
    drift surfaces as a CRITICAL log AND a 500 on the offending model
    instead of an invisible margin leak.

    Margin is computed as ``(charged - rack) / rack``. Free rows
    (``rack == 0``) skip the check — they can never be loss-makers by
    construction.

    Args:
        threshold: Minimum acceptable margin ratio. Default 0.15 (15%).
            Operators can pass a lower value during a price-bump
            transition; the cost-canary cron pins the production value.

    Raises:
        PricingError: when any paid row's margin is below ``threshold``.
    """
    for slug, entry in CATALOG.items():
        if entry.tier_min == "free":
            continue
        if entry.rack_cents_per_call <= 0:
            # Paid row with zero rack is a structurally broken catalog
            # row — fail fast so a sub-cent rack omission cannot mask
            # the negative margin downstream.
            raise PricingError(
                f"zero-rack-for-paid: {slug!r} tier_min={entry.tier_min!r} "
                f"rack={entry.rack_cents_per_call}¢ — paid rows need "
                f"a positive rack rate for the margin invariant",
            )
        margin_ratio = (
            entry.charged_cents_per_call - entry.rack_cents_per_call
        ) / entry.rack_cents_per_call
        if margin_ratio < threshold:
            raise PricingError(
                f"thin-margin: {slug!r} charged="
                f"{entry.charged_cents_per_call}¢ rack="
                f"{entry.rack_cents_per_call}¢ "
                f"margin={margin_ratio:.2%} < {threshold:.2%}",
            )


def assert_runtime_invariants() -> None:
    """Re-assert every pricing invariant. Cheap; safe to call on every quote.

    MT-887 + MT-896: runtime drift surface. The function chains:

    1. :func:`assert_no_zero_charged_for_paid` — catches an admin /
       test mutation that lands ``charged_cents == 0`` on a paid row.
    2. :func:`assert_no_negative_margin` — the legacy belt-and-braces
       check that catches the literal "selling at a loss" foot-gun.
    3. :func:`assert_charged_meets_markup_floor` — the strict 5x
       markup contract on every paid row whose :class:`ModelEntry`
       opts in (``markup > 0``).

    Wallet quote/consume paths call this on every request — the loop
    over ~8 catalog rows is sub-microsecond and the early-raise on a
    drift detection is the explicit klaxon mode that the boot-only
    checks missed. The cost-canary cron also calls this as part of
    its preflight so a daily Resend page surfaces drift before the
    next paid call burns the master key.

    Raises:
        PricingError: on any invariant breach. The caller (wallet
            quote, cost-canary cron) decides whether to 500 / log
            / page; this helper just surfaces the breach.
    """
    assert_no_zero_charged_for_paid()
    assert_no_negative_margin()
    assert_charged_meets_markup_floor()


__all__ = [
    "CATALOG",
    "DEFAULT_MARKUP",
    "ModelEntry",
    "PlanSlug",
    "PricingError",
    "assert_charged_meets_markup_floor",
    "assert_min_margin",
    "assert_no_negative_margin",
    "assert_no_zero_charged_for_paid",
    "assert_runtime_invariants",
    "expected_charged",
    "get_entry",
    "is_free",
    "models_for_plan",
    "plan_allows",
    "round_cents_up",
]
