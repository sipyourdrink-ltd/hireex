"""MT-520 regression — guard the FEATURES <-> DEFAULT_PLANS alignment.

Historically ``score.rescore.daily_cap`` drifted from
``DEFAULT_PLANS["free"].ranked_jobs_per_day`` (3) up to 20 — a ~6.6×
overshoot of the published Free allowance. ``consume_cap`` reads ONLY
``FEATURES``, so the drift was the canon-vs-runtime split. These tests
keep the two source-of-truth maps locked together.
"""

from __future__ import annotations

import pytest

from core.billing.features import FEATURES, resolve_cap_metric
from core.billing.plans import DEFAULT_PLANS, Plan


@pytest.mark.parametrize(
    ("metric", "plan_slug", "field"),
    [
        ("score.rescore", "free", "ranked_jobs_per_day"),
        ("score.rescore.plus", "plus", "ranked_jobs_per_day"),
        ("score.rescore.pro", "pro", "ranked_jobs_per_day"),
        ("ingest.run", "free", "runs_per_day"),
        ("ingest.run.plus", "plus", "runs_per_day"),
        ("ingest.run.pro", "pro", "runs_per_day"),
        ("query.create", "free", "queries_max"),
        ("query.create.plus", "plus", "queries_max"),
        ("query.create.pro", "pro", "queries_max"),
    ],
)
def test_features_daily_cap_matches_plan_table(
    metric: str,
    plan_slug: str,
    field: str,
) -> None:
    """``FEATURES[metric].daily_cap`` must equal ``DEFAULT_PLANS[plan].<field>``.

    This is the drift guard MT-520 introduced — without it, a hard-coded
    cap can silently overshoot the published plan allowance.
    """
    expected = getattr(DEFAULT_PLANS[plan_slug], field)
    actual = FEATURES[metric]["daily_cap"]
    assert actual == expected, (
        f"{metric}.daily_cap={actual} but DEFAULT_PLANS[{plan_slug}]."
        f"{field}={expected} (drift would silently break tier caps)"
    )


def test_free_rescore_cap_equals_three() -> None:
    """Free tier rescore cap is exactly 3/day per amendment 2026-04-25-b."""
    assert FEATURES["score.rescore"]["daily_cap"] == 3
    assert DEFAULT_PLANS["free"].ranked_jobs_per_day == 3


def test_resolve_cap_metric_picks_per_tier_row() -> None:
    """``resolve_cap_metric`` falls back to base only when no tier row exists."""
    assert resolve_cap_metric("score.rescore", Plan.FREE) == "score.rescore"
    assert resolve_cap_metric("score.rescore", Plan.PLUS) == "score.rescore.plus"
    assert resolve_cap_metric("score.rescore", Plan.PRO) == "score.rescore.pro"
    # No ``agent.start.<plan>`` rows exist → always falls back to the base.
    assert resolve_cap_metric("agent.start", Plan.PRO) == "agent.start"
