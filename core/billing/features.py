"""``feature_key`` → gating row — the switch every layer reads (MT-08).

Each row carries:

* ``min_plan``   — the lowest tier authorised to call the feature
  (otherwise the route returns ``402 Payment Required``).
* ``daily_cap``  — per-user-day INCR cap (``None`` = no cap). Counter
  is in :mod:`core.billing.caps`. ``429`` on overflow.
* ``monthly_cap`` — reserved for MT-16's wallet quotas; not consumed
  by this ticket.

For caps that *widen* with tier, encode tier-specific rows by
appending ``.<plan_slug>`` (e.g. ``score.rescore.plus``):
:func:`resolve_cap_metric` picks the tier-specific row when one
exists and falls back to the base otherwise. Numbers come straight
from amendment 2026-04-25-b's tier table.
"""

from __future__ import annotations

from typing import Final, TypedDict

from core.billing.plans import DEFAULT_PLANS, Plan


class FeatureRow(TypedDict, total=False):
    """One row of the ``FEATURES`` map — the gating contract per feature."""

    min_plan: Plan
    daily_cap: int | None  # ``None`` = no daily cap
    monthly_cap: int | None  # reserved for MT-16 wallet metering


# Per amendment 2026-04-25-b:
#
#   Free  → 20 ranked jobs/day, 1 run/day, 1 query, view-only advanced
#   Plus  → 30 ranked jobs/day, 2 runs/day, 3 queries, partial advanced
#   Pro   → unlimited ranked jobs/day, 4 runs/day, ∞ queries, full advanced + agents
#
# ``score.rescore`` is the *ranked-jobs/day* meter (each rescore yields
# one ranked-jobs slot). ``ingest.run`` is the *runs/day* meter. The
# lowercased plan slug suffix on a metric (``score.rescore.plus``) is
# the per-tier specialisation read by ``resolve_cap_metric``.
FEATURES: Final[dict[str, FeatureRow]] = {
    # ---- Per-day caps (the default rows are the FREE limits) -----------
    # MT-520: ``score.rescore.daily_cap`` is sourced from
    # ``DEFAULT_PLANS["free"].ranked_jobs_per_day`` (currently 3) to keep
    # this gating row aligned with the canonical revenue knob. The earlier
    # hard-coded "20" silently overshot the published Free allowance ~6.6×,
    # because ``consume_cap`` reads ONLY this map.
    "ingest.run": {
        "min_plan": Plan.FREE,
        "daily_cap": DEFAULT_PLANS["free"].runs_per_day,
    },
    "score.rescore": {
        "min_plan": Plan.FREE,
        "daily_cap": DEFAULT_PLANS["free"].ranked_jobs_per_day,
    },
    "query.create": {
        "min_plan": Plan.FREE,
        "daily_cap": DEFAULT_PLANS["free"].queries_max,
    },
    # ---- Plus widens caps (no plan-gate change — Plus already passes Free) ----
    "ingest.run.plus": {
        "min_plan": Plan.PLUS,
        "daily_cap": DEFAULT_PLANS["plus"].runs_per_day,
    },
    "score.rescore.plus": {
        "min_plan": Plan.PLUS,
        "daily_cap": DEFAULT_PLANS["plus"].ranked_jobs_per_day,
    },
    "query.create.plus": {
        "min_plan": Plan.PLUS,
        "daily_cap": DEFAULT_PLANS["plus"].queries_max,
    },
    # ---- Pro lifts caps (None = unlimited where the table specifies "∞") ----
    "agent.start": {
        "min_plan": Plan.PRO,
        "daily_cap": DEFAULT_PLANS["pro"].runs_per_day,
    },
    "ingest.run.pro": {
        "min_plan": Plan.PRO,
        "daily_cap": DEFAULT_PLANS["pro"].runs_per_day,
    },
    "score.rescore.pro": {
        "min_plan": Plan.PRO,
        "daily_cap": DEFAULT_PLANS["pro"].ranked_jobs_per_day,
    },
    "query.create.pro": {
        "min_plan": Plan.PRO,
        "daily_cap": DEFAULT_PLANS["pro"].queries_max,
    },
    # ---- Advanced-edit gates (no caps — pure plan check) ----
    "advanced.queries.edit": {"min_plan": Plan.PLUS, "daily_cap": None},
    "advanced.sources.edit": {"min_plan": Plan.PLUS, "daily_cap": None},
    "advanced.scoring_weights.edit": {"min_plan": Plan.PRO, "daily_cap": None},
    "advanced.tone_of_voice.edit": {"min_plan": Plan.PRO, "daily_cap": None},
    "advanced.blacklist.edit": {"min_plan": Plan.PRO, "daily_cap": None},
    "advanced.target_stack.edit": {"min_plan": Plan.PRO, "daily_cap": None},
    # ---- Profile-field edit gates ----
    "profile.field.target_role.edit": {"min_plan": Plan.FREE, "daily_cap": None},
    "profile.field.location.edit": {"min_plan": Plan.FREE, "daily_cap": None},
    "profile.field.core_stack.edit": {"min_plan": Plan.PLUS, "daily_cap": None},
    "profile.field.salary_floor.edit": {"min_plan": Plan.PLUS, "daily_cap": None},
    # ---- OpenRouter wallet (MT-16 amendment) — paid-model permission per tier ----
    # Free: top-up wallet allowed but *only* for Plus-tier models.
    # Plus: unlimited Plus models, capped 10 Pro "tasters" per cycle (see
    #       ``users.pro_taster_quota_used_in_cycle`` and amendment 2026-04-25-b).
    # Pro:  unlimited everywhere.
    "openrouter.allow_paid_models.plus": {"min_plan": Plan.FREE, "daily_cap": None},
    "openrouter.allow_paid_models.pro": {"min_plan": Plan.PLUS, "daily_cap": None},
}


def resolve_cap_metric(base: str, plan: Plan | str) -> str:
    """Pick the tier-specific cap row for a ``base`` metric.

    Falls back to ``base`` when no tier-specific row exists.

    Args:
        base: The base metric key (e.g. ``"score.rescore"``).
        plan: The user's current plan (``Plan`` or raw slug string).

    Returns:
        Either ``"<base>.<plan>"`` (when that key is in ``FEATURES``)
        or ``base`` unchanged.

    Examples:
        >>> resolve_cap_metric("score.rescore", Plan.PLUS)
        'score.rescore.plus'
        >>> resolve_cap_metric("agent.start", Plan.PRO)
        'agent.start'
    """
    plan_slug = plan.value if isinstance(plan, Plan) else str(plan)
    candidate = f"{base}.{plan_slug}"
    return candidate if candidate in FEATURES else base


__all__ = ["FEATURES", "FeatureRow", "resolve_cap_metric"]
