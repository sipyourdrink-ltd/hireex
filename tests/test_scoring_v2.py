"""Deterministic v2 scoring: positive base, negative haircut, age decay.

Pure-computation tests only (no database, no provider): every expectation is
hand-derived from the documented formula. ``raw_score``/``model_fit`` must stay
the positive base (not the final score); the final score applies the v2 haircut
and age multiplier. Old payloads without an assessment remain formula version 1.
"""

from __future__ import annotations

import json
import math
from typing import Any

import pytest

from domain.scoring import (
    MalformedScoreOutput,
    ModelScorePayload,
    V2Assessment,  # re-exported for payload consumers
    parse_model_output,
)
from domain.scoring_v2 import (
    ASSESSMENT_NEGATIVE_FIELDS,
    FORMULA_VERSION_V2,
    V2Computation,
    compute_age_multiplier,
    compute_v2_score,
    recommendation_for_score,
    tier_for_score,
)


def _assessment(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "match_score": 80.0,
        "penalty": 0.0,
        "risk": 0.0,
        "friction": 0.0,
        "role_fit": 8.0,
        "stack_match": 8.0,
        "ai_depth": 8.0,
        "salary_potential": 8.0,
        "growth": 8.0,
    }
    data.update(overrides)
    return data


def _valid_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "dimensions": {"skills": 9, "seniority": 8, "location": 10, "compensation": 7},
        "reasoning": "The posting matches the profile skills closely.",
        "tailoring": "Lead with Python service ownership and backend reliability.",
    }
    payload.update(overrides)
    return payload


def _parse(payload: dict[str, Any]) -> Any:
    return parse_model_output(
        json.dumps(payload),
        posting_text="Senior Backend Engineer posting text.",
        profile_text="Backend engineer focused on Python services.",
    )


# ---------------------------------------------------------------------------
# Positive base
# ---------------------------------------------------------------------------


def test_positive_base_boundaries() -> None:
    top = compute_v2_score(
        _assessment(
            match_score=100,
            role_fit=10,
            stack_match=10,
            ai_depth=10,
            salary_potential=10,
            growth=10,
        ),
        age_days=0,
    )
    assert top.positive_base == pytest.approx(100.0)
    assert top.model_fit == pytest.approx(100.0)

    zero = compute_v2_score(
        _assessment(
            match_score=0,
            role_fit=0,
            stack_match=0,
            ai_depth=0,
            salary_potential=0,
            growth=0,
        ),
        age_days=0,
    )
    assert zero.positive_base == pytest.approx(0.0)
    assert zero.final_score == pytest.approx(0.0)


def test_positive_base_weights_match_and_axes() -> None:
    # match contributes 0.55, the five axes 0.45 (each axis max 10, sum max 50).
    match_only = compute_v2_score(
        _assessment(
            match_score=100,
            role_fit=0,
            stack_match=0,
            ai_depth=0,
            salary_potential=0,
            growth=0,
        ),
        age_days=0,
    )
    assert match_only.positive_base == pytest.approx(55.0)

    axes_only = compute_v2_score(
        _assessment(
            match_score=0,
            role_fit=10,
            stack_match=10,
            ai_depth=10,
            salary_potential=10,
            growth=10,
        ),
        age_days=0,
    )
    assert axes_only.positive_base == pytest.approx(45.0)

    one_axis = compute_v2_score(
        _assessment(
            match_score=100,
            role_fit=10,
            stack_match=0,
            ai_depth=0,
            salary_potential=0,
            growth=0,
        ),
        age_days=0,
    )
    assert one_axis.positive_base == pytest.approx(55.0 + 9.0)


def test_raw_score_stays_positive_base_not_final() -> None:
    result = compute_v2_score(
        _assessment(penalty=100, risk=100, friction=100),
        age_days=60,
    )
    # Positive base is untouched by the haircut/age; both audits expose it.
    assert result.positive_base == pytest.approx(80.0)
    assert result.model_fit == pytest.approx(80.0)
    assert result.final_score == pytest.approx(80.0 * 0.5 * 0.5)
    assert result.final_score < result.positive_base


# ---------------------------------------------------------------------------
# Negative haircut
# ---------------------------------------------------------------------------


def test_negative_haircut_components_and_floor() -> None:
    none = compute_v2_score(_assessment(), age_days=0)
    assert none.haircut_multiplier == pytest.approx(1.0)
    assert none.final_score == pytest.approx(80.0)

    maxed = compute_v2_score(_assessment(penalty=100, risk=100, friction=100), age_days=0)
    assert maxed.haircut_multiplier == pytest.approx(1 - 0.25 - 0.15 - 0.10)
    assert maxed.final_score == pytest.approx(80.0 * 0.5)

    # penalty share dominates the haircut: 0.25 per 100 points.
    half_penalty = compute_v2_score(_assessment(penalty=50), age_days=0)
    assert half_penalty.haircut_multiplier == pytest.approx(1 - 0.125)


def test_haircut_ordering_penalty_risk_friction_lower_final() -> None:
    baseline = compute_v2_score(_assessment(), age_days=0).final_score
    for field in ASSESSMENT_NEGATIVE_FIELDS:
        lowered = compute_v2_score(_assessment(**{field: 50}), age_days=0)
        assert lowered.haircut_multiplier < 1.0
        assert lowered.final_score < baseline
        more = compute_v2_score(_assessment(**{field: 100}), age_days=0)
        assert more.final_score < lowered.final_score


# ---------------------------------------------------------------------------
# Age factor
# ---------------------------------------------------------------------------


def test_age_multiplier_plateau_decay_and_floor() -> None:
    assert compute_age_multiplier(0) == pytest.approx(1.0)
    assert compute_age_multiplier(7) == pytest.approx(1.0)
    assert compute_age_multiplier(22) == pytest.approx(0.5)
    assert compute_age_multiplier(37) == pytest.approx(0.5)
    assert compute_age_multiplier(97) == pytest.approx(0.5)
    assert compute_age_multiplier(-3) == pytest.approx(1.0)
    for day in (0, 7, 22, 37, 97, 500):
        assert 0.5 <= compute_age_multiplier(day) <= 1.0


def test_age_ordering_older_never_wins_before_floor() -> None:
    fresh = compute_v2_score(_assessment(), age_days=0)
    week = compute_v2_score(_assessment(), age_days=7)
    month = compute_v2_score(_assessment(), age_days=22)
    floor_late = compute_v2_score(_assessment(), age_days=200)
    assert week.age_multiplier == pytest.approx(1.0)
    assert fresh.final_score == pytest.approx(week.final_score)
    assert month.age_multiplier == pytest.approx(0.5)
    assert month.final_score < fresh.final_score
    assert floor_late.age_multiplier == pytest.approx(0.5)
    assert floor_late.final_score == pytest.approx(month.final_score)


# ---------------------------------------------------------------------------
# Tiers and recommendations
# ---------------------------------------------------------------------------


def test_tier_boundaries() -> None:
    cases = {
        100.0: "S",
        90.0: "S",
        89.999: "A",
        80.0: "A",
        79.999: "B",
        70.0: "B",
        69.999: "C",
        60.0: "C",
        59.999: "D",
        50.0: "D",
        49.999: "F",
        0.0: "F",
    }
    for value, expected in cases.items():
        assert tier_for_score(value) == expected


def test_recommendation_boundaries() -> None:
    assert recommendation_for_score(100) == "Apply"
    assert recommendation_for_score(70) == "Apply"
    assert recommendation_for_score(69.999) == "Consider"
    assert recommendation_for_score(50) == "Consider"
    assert recommendation_for_score(49.999) == "Skip"
    assert recommendation_for_score(0) == "Skip"


def test_tier_and_recommendation_reflect_final_not_base() -> None:
    dragged = compute_v2_score(
        _assessment(
            match_score=100,
            role_fit=10,
            stack_match=10,
            ai_depth=10,
            salary_potential=10,
            growth=10,
            penalty=100,
            risk=100,
            friction=100,
        ),
        age_days=60,
    )
    assert dragged.positive_base == pytest.approx(100.0)
    assert dragged.final_score == pytest.approx(25.0)
    assert dragged.tier == "F"
    assert dragged.recommendation == "Skip"


# ---------------------------------------------------------------------------
# Result shape / calibration ordering
# ---------------------------------------------------------------------------


def test_result_exposes_every_input_and_formula_version() -> None:
    assessment = V2Assessment.model_validate(_assessment())
    result = compute_v2_score(assessment, age_days=10)
    assert isinstance(result, V2Computation)
    assert result.formula_version == FORMULA_VERSION_V2 == 2
    assert result.assessment.match_score == pytest.approx(80.0)
    assert result.assessment.penalty == pytest.approx(0.0)
    assert result.assessment.risk == pytest.approx(0.0)
    assert result.assessment.friction == pytest.approx(0.0)
    assert result.assessment.role_fit == pytest.approx(8.0)
    assert result.assessment.stack_match == pytest.approx(8.0)
    assert result.assessment.ai_depth == pytest.approx(8.0)
    assert result.assessment.salary_potential == pytest.approx(8.0)
    assert result.assessment.growth == pytest.approx(8.0)
    assert result.age_days == pytest.approx(10.0)
    # day 10: 1 - (10 - 7) / 30 == 0.9
    assert result.age_multiplier == pytest.approx(0.9)
    assert result.final_score == pytest.approx(80.0 * 1.0 * 0.9)
    assert result.tier == "B"
    assert result.recommendation == "Apply"


def test_calibration_ordering_monotonic_axes() -> None:
    for field in (
        "match_score",
        "role_fit",
        "stack_match",
        "ai_depth",
        "salary_potential",
        "growth",
    ):
        low = compute_v2_score(_assessment(**{field: 0}), age_days=0)
        high = compute_v2_score(_assessment(**{field: 2}), age_days=0)
        assert high.positive_base > low.positive_base
        assert high.final_score > low.final_score


# ---------------------------------------------------------------------------
# Strict numeric validation (no prose parsing, no coercion, no defaults)
# ---------------------------------------------------------------------------


def test_strict_finite_validation_rejects_non_numbers() -> None:
    for bad in (True, False, "80", "high", None, float("nan"), float("inf")):
        with pytest.raises(ValueError):
            compute_v2_score(_assessment(match_score=bad), age_days=0)
        with pytest.raises(ValueError):
            compute_v2_score(_assessment(role_fit=bad), age_days=0)
        with pytest.raises(ValueError):
            compute_v2_score(_assessment(penalty=bad), age_days=0)
        with pytest.raises(ValueError):
            compute_v2_score(_assessment(), age_days=bad)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            compute_age_multiplier(bad)  # type: ignore[arg-type]


def test_strict_validation_rejects_out_of_range() -> None:
    for bad in (-0.1, 100.1):
        with pytest.raises(ValueError):
            compute_v2_score(_assessment(match_score=bad), age_days=0)
        with pytest.raises(ValueError):
            compute_v2_score(_assessment(**{"penalty": bad}), age_days=0)
    for bad in (-0.1, 10.1):
        with pytest.raises(ValueError):
            compute_v2_score(_assessment(role_fit=bad), age_days=0)


def test_age_must_be_finite() -> None:
    for bad in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(ValueError):
            compute_age_multiplier(bad)


def test_assessment_requires_every_field_no_fabricated_defaults() -> None:
    full = _assessment()
    for field in full:
        partial = {key: value for key, value in full.items() if key != field}
        with pytest.raises(ValueError):
            V2Assessment.model_validate(partial)
    with pytest.raises(ValueError):
        V2Assessment.model_validate({"match_score": 80})


# ---------------------------------------------------------------------------
# Payload integration: optional assessment, formula version selection
# ---------------------------------------------------------------------------


def test_old_payload_without_assessment_stays_v1() -> None:
    parsed = _parse(_valid_payload())
    assert parsed.formula_version == 1
    assert parsed.v2_computation is None
    # raw_score audit field is the (unchanged) model fit for v1.
    expected_fit = 0.35 * 9 + 0.25 * 8 + 0.20 * 10 + 0.20 * 7
    assert parsed.model_fit == pytest.approx(expected_fit * 10)


def test_new_payload_with_assessment_is_v2_and_raw_stays_base() -> None:
    parsed = _parse(_valid_payload(assessment=_assessment()))
    assert parsed.formula_version == 2
    assert parsed.v2_computation is not None
    assert parsed.v2_computation.formula_version == 2
    assert parsed.model_fit == pytest.approx(80.0)
    assert parsed.v2_computation.positive_base == pytest.approx(80.0)
    assert parsed.v2_computation.final_score == pytest.approx(80.0)


def test_explicit_null_assessment_is_v1() -> None:
    parsed = _parse(_valid_payload(assessment=None))
    assert parsed.formula_version == 1
    assert parsed.v2_computation is None


def test_assessment_rejects_unknown_extra_and_wrong_types() -> None:
    with pytest.raises(MalformedScoreOutput):
        _parse(_valid_payload(assessment={**_assessment(), "extra": 1}))
    with pytest.raises(MalformedScoreOutput):
        _parse(_valid_payload(assessment=_assessment(match_score="80")))
    with pytest.raises(MalformedScoreOutput):
        _parse(_valid_payload(assessment=_assessment(match_score=True)))
    with pytest.raises(MalformedScoreOutput):
        _parse(_valid_payload(assessment=_assessment(match_score=150)))
    with pytest.raises(MalformedScoreOutput):
        _parse(_valid_payload(assessment=_assessment(role_fit=-1)))
    partial = {k: v for k, v in _assessment().items() if k != "growth"}
    with pytest.raises(MalformedScoreOutput):
        _parse(_valid_payload(assessment=partial))


def test_assessment_rejects_non_finite_json_constants() -> None:
    content = json.dumps(_valid_payload(assessment=_assessment(match_score=80)))
    content = content.replace('"match_score": 80', '"match_score": NaN')
    assert "NaN" in content
    with pytest.raises(MalformedScoreOutput):
        _parse(json.loads(content))  # type: ignore[arg-type]


def test_model_validate_rejects_non_finite_and_bool() -> None:
    for bad in (float("nan"), float("inf"), True, "80"):
        with pytest.raises(ValueError):
            ModelScorePayload.model_validate(
                _valid_payload(assessment=_assessment(match_score=bad))
            )


def test_finite_values_accepted_everywhere() -> None:
    assert all(math.isfinite(value) for value in _assessment().values() if isinstance(value, float))
    result = compute_v2_score(_assessment(), age_days=0)
    assert math.isfinite(result.final_score)
    assert math.isfinite(result.positive_base)
