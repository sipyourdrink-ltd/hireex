"""Staleness factor regression tests for ``calculate_unified_score``.

The age-penalty fix (2026-04-30) folds a multiplicative staleness
factor into the persisted ``unified_score`` so the same input scored
at age 0 d, 7 d, 14 d, 30 d, 60 d produces a strictly monotonically
non-increasing sequence. The factor mirrors the qualitative shape of
``_FRESHNESS_BONUS_SQL`` in ``api/routes/jobs.py`` (1.0 below 7 d,
then linear decay to 0.5 by 37 d).
"""

from __future__ import annotations

import itertools

import pytest

from core.scoring.formulas import (
    _staleness_factor,
    apply_scoring_formula,
    calculate_unified_score,
)

# Canonical "S-tier FDE" input — keeps the test independent of any
# future re-tuning of the calibration constants. As long as the
# input is the same across age points, the factor must be the only
# thing moving the result.
_S_TIER_INPUT: dict[str, float] = {
    "match_score": 95,
    "penalty_score": 5,
    "risk_score": 12,
    "friction_score": 14,
    "role_fit": 10,
    "stack_match": 10,
    "ai_depth": 10,
    "salary_potential": 9,
    "growth": 9,
}


@pytest.mark.parametrize(
    ("age_days", "expected_factor"),
    [
        (0.0, 1.0),
        (3.0, 1.0),
        (7.0, 1.0),
        (14.0, pytest.approx(0.766666, abs=1e-4)),
        # ``(30 - 7) / 30 = 0.7666`` → 1 - 0.7666 = 0.2333, below the
        # 0.5 clamp floor. The intentional design: never haircut more
        # than 50 % so even a 60 d-old role with a perfect signal
        # stays in the C/D band rather than vanishing.
        (22.0, 0.5),  # first day at the floor
        (30.0, 0.5),
        (60.0, 0.5),
        (365.0, 0.5),
    ],
)
def test_staleness_factor_curve_matches_design(
    age_days: float,
    expected_factor: float,
) -> None:
    """Spot-check the factor curve at the inflection points."""
    assert _staleness_factor(age_days) == expected_factor


def test_unified_score_is_monotonically_non_increasing_in_age() -> None:
    """Same input scored at increasing ages must never go up."""
    ages = [0, 3, 7, 14, 21, 30, 45, 60, 120]
    scores = [calculate_unified_score(_S_TIER_INPUT, posting_age_days=a) for a in ages]
    # Strictly non-increasing — equality is allowed inside the
    # 0-7 d grace window and at the 30 d+ floor.
    for prev, curr in itertools.pairwise(scores):
        assert curr <= prev + 1e-9, (
            f"unified_score went UP across an age increase: {scores}"
        )


def test_unified_score_strictly_decreases_through_decay_window() -> None:
    """Inside the active decay window the score must strictly drop.

    The window ends at age 22 d (where the factor first hits the
    0.5 floor); past that the score plateaus by design — see the
    ``test_staleness_factor_curve_matches_design`` table for the
    inflection point. The expectation here is the *active* portion
    of the decay, where every extra day must move the number down.
    """
    ages_in_window = [8, 11, 14, 17, 20]
    scores = [
        calculate_unified_score(_S_TIER_INPUT, posting_age_days=a)
        for a in ages_in_window
    ]
    for prev, curr in itertools.pairwise(scores):
        # Strict <, not <=: every extra day of decay must move the
        # number down. A regression that snaps to floor too early
        # would be caught here.
        assert curr < prev


def test_zero_age_matches_legacy_no_kwarg_path() -> None:
    """``posting_age_days=0`` must equal the legacy ``None`` path.

    The kwarg-less call site (legacy callers / tests / eval runner)
    relies on the historical numeric output. Adding the kwarg with
    default ``None`` must not shift the canonical baseline.
    """
    legacy = calculate_unified_score(_S_TIER_INPUT)
    fresh_with_kwarg = calculate_unified_score(
        _S_TIER_INPUT,
        posting_age_days=0,
    )
    assert legacy == pytest.approx(fresh_with_kwarg, abs=1e-9)


def test_apply_scoring_formula_pins_age_snapshot() -> None:
    """``apply_scoring_formula`` exposes the snapshot for the persistence layer."""
    out = apply_scoring_formula(_S_TIER_INPUT, posting_age_days=14)
    assert "posting_age_days_at_score" in out
    assert out["posting_age_days_at_score"] == 14.0
    # Sanity — the unified score reflects the decay factor.
    assert out["unified_score"] < calculate_unified_score(_S_TIER_INPUT)


def test_apply_scoring_formula_omits_snapshot_when_age_unknown() -> None:
    """No age means no column write — nullable persistence."""
    out = apply_scoring_formula(_S_TIER_INPUT)
    assert "posting_age_days_at_score" not in out


def test_unified_score_clamped_to_zero_floor() -> None:
    """The 0.5 factor floor + clamp keeps the output non-negative."""
    junk_input = {
        "match_score": 0,
        "penalty_score": 100,
        "risk_score": 100,
        "friction_score": 100,
    }
    assert calculate_unified_score(junk_input, posting_age_days=999) >= 0.0
