"""Version-2 deterministic scoring: positive base, negative haircut, age decay.

The v2 computation is a pure function of an explicit numeric assessment and
an age in days. All inputs are validated strictly: non-numeric values,
booleans, non-finite numbers and out-of-range values are rejected, never
coerced, repaired or defaulted. Nothing here parses prose.

Formula (all results rounded to 4 decimals):

* positive base (0..100) = ``0.55 * (match/100) + 0.45 * (axis_sum/50)`` where
  ``axis_sum`` is the sum of the five 0..10 axes (max 50).
* haircut multiplier = ``1 - 0.25*(penalty/100) - 0.15*(risk/100)
  - 0.10*(friction/100)``; the negative inputs are each 0..100.
* age multiplier = ``1`` through day 7, then ``1 - (age-7)/30``, never below
  the 0.5 floor; ages at or below 7 (including negative, i.e. future-dated)
  keep the full multiplier.
* final score = ``positive_base * haircut_multiplier * age_multiplier``.

Tiers follow the final score: S >= 90, A >= 80, B >= 70, C >= 60, D >= 50,
else F. Recommendations follow the final score: Apply >= 70, Consider >= 50,
else Skip. ``raw_score`` in the persisted contract remains the positive base,
so the haircut and age effects can be audited separately from the base fit.
"""

from __future__ import annotations

import math
from typing import Final, Literal

from pydantic import BaseModel, ConfigDict, ValidationInfo, field_validator

FORMULA_VERSION_V2: Final = 2

MATCH_WEIGHT: Final = 0.55
AXES_WEIGHT: Final = 0.45
MAX_MATCH: Final = 100.0
MAX_AXIS: Final = 10.0
AXES_COUNT: Final = 5
MAX_AXIS_SUM: Final = AXES_COUNT * MAX_AXIS

PENALTY_WEIGHT: Final = 0.25
RISK_WEIGHT: Final = 0.15
FRICTION_WEIGHT: Final = 0.10
MAX_NEGATIVE: Final = 100.0

AGE_GRACE_DAYS: Final = 7.0
AGE_DECAY_DAYS: Final = 30.0
AGE_FLOOR: Final = 0.5

TIER_THRESHOLDS: Final[tuple[tuple[float, Literal["S", "A", "B", "C", "D"]], ...]] = (
    (90.0, "S"),
    (80.0, "A"),
    (70.0, "B"),
    (60.0, "C"),
    (50.0, "D"),
)
APPLY_THRESHOLD: Final = 70.0
CONSIDER_THRESHOLD: Final = 50.0

ASSESSMENT_NEGATIVE_FIELDS: Final[tuple[str, str, str]] = ("penalty", "risk", "friction")
ASSESSMENT_AXIS_FIELDS: Final[tuple[str, str, str, str, str]] = (
    "role_fit",
    "stack_match",
    "ai_depth",
    "salary_potential",
    "growth",
)

Tier = Literal["S", "A", "B", "C", "D", "F"]
Recommendation = Literal["Apply", "Consider", "Skip"]


def _finite_number(field: str, value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field} must be a number")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{field} must be finite")
    return number


def _bounded(field: str, value: object, *, low: float, high: float) -> float:
    number = _finite_number(field, value)
    if number < low or number > high:
        raise ValueError(f"{field} must be between {low} and {high}")
    return number


class V2Assessment(BaseModel):
    """Complete v2 assessment: every field required, no defaults."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    match_score: float
    penalty: float
    risk: float
    friction: float
    role_fit: float
    stack_match: float
    ai_depth: float
    salary_potential: float
    growth: float

    @field_validator("match_score", "penalty", "risk", "friction", mode="before")
    @classmethod
    def _hundred_scale(cls, value: object, info: ValidationInfo) -> float:
        return _bounded(info.field_name or "value", value, low=0.0, high=MAX_NEGATIVE)

    @field_validator(*ASSESSMENT_AXIS_FIELDS, mode="before")
    @classmethod
    def _ten_scale(cls, value: object, info: ValidationInfo) -> float:
        return _bounded(info.field_name or "value", value, low=0.0, high=MAX_AXIS)


class V2Computation(BaseModel):
    """Auditable v2 result: base, multipliers, final score, tier, inputs."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    formula_version: int
    assessment: V2Assessment
    age_days: float
    positive_base: float
    model_fit: float
    haircut_multiplier: float
    age_multiplier: float
    final_score: float
    tier: Tier
    recommendation: Recommendation


def compute_positive_base(assessment: V2Assessment) -> float:
    """Weighted match plus the five axes, mapped onto 0..100."""

    axis_sum = sum(float(getattr(assessment, name)) for name in ASSESSMENT_AXIS_FIELDS)
    base = MATCH_WEIGHT * (assessment.match_score / MAX_MATCH) + AXES_WEIGHT * (
        axis_sum / MAX_AXIS_SUM
    )
    return round(base * 100.0, 4)


def compute_haircut_multiplier(assessment: V2Assessment) -> float:
    """Negative-input discount; each input is a 0..100 share."""

    haircut = (
        1.0
        - PENALTY_WEIGHT * (assessment.penalty / MAX_NEGATIVE)
        - RISK_WEIGHT * (assessment.risk / MAX_NEGATIVE)
        - FRICTION_WEIGHT * (assessment.friction / MAX_NEGATIVE)
    )
    return round(haircut, 4)


def compute_age_multiplier(age_days: float) -> float:
    """1 through day 7, linear decay over 30 days, floored at 0.5."""

    age = _finite_number("age_days", age_days)
    if age <= AGE_GRACE_DAYS:
        return 1.0
    decayed = 1.0 - (age - AGE_GRACE_DAYS) / AGE_DECAY_DAYS
    return round(max(AGE_FLOOR, decayed), 4)


def tier_for_score(final_score: float) -> Tier:
    score = _finite_number("final_score", final_score)
    for threshold, tier in TIER_THRESHOLDS:
        if score >= threshold:
            return tier
    return "F"


def recommendation_for_score(final_score: float) -> Recommendation:
    score = _finite_number("final_score", final_score)
    if score >= APPLY_THRESHOLD:
        return "Apply"
    if score >= CONSIDER_THRESHOLD:
        return "Consider"
    return "Skip"


def compute_v2_score(
    assessment: V2Assessment | dict[str, object], *, age_days: float
) -> V2Computation:
    """Final v2 score from a validated assessment and an age in days.

    ``raw_score``/``model_fit`` stay the positive base; ``final_score`` is the
    base after the haircut and age multipliers.
    """

    validated = (
        assessment
        if isinstance(assessment, V2Assessment)
        else V2Assessment.model_validate(assessment)
    )
    age = _finite_number("age_days", age_days)
    positive_base = compute_positive_base(validated)
    haircut = compute_haircut_multiplier(validated)
    age_multiplier = compute_age_multiplier(age)
    final = round(positive_base * haircut * age_multiplier, 4)
    return V2Computation(
        formula_version=FORMULA_VERSION_V2,
        assessment=validated,
        age_days=age,
        positive_base=positive_base,
        model_fit=positive_base,
        haircut_multiplier=haircut,
        age_multiplier=age_multiplier,
        final_score=final,
        tier=tier_for_score(final),
        recommendation=recommendation_for_score(final),
    )


__all__ = [
    "APPLY_THRESHOLD",
    "ASSESSMENT_AXIS_FIELDS",
    "ASSESSMENT_NEGATIVE_FIELDS",
    "AXES_COUNT",
    "AXES_WEIGHT",
    "AGE_DECAY_DAYS",
    "AGE_FLOOR",
    "AGE_GRACE_DAYS",
    "CONSIDER_THRESHOLD",
    "FORMULA_VERSION_V2",
    "MATCH_WEIGHT",
    "MAX_AXIS",
    "MAX_AXIS_SUM",
    "MAX_MATCH",
    "MAX_NEGATIVE",
    "PENALTY_WEIGHT",
    "RISK_WEIGHT",
    "FRICTION_WEIGHT",
    "TIER_THRESHOLDS",
    "Recommendation",
    "Tier",
    "V2Assessment",
    "V2Computation",
    "compute_age_multiplier",
    "compute_haircut_multiplier",
    "compute_positive_base",
    "compute_v2_score",
    "recommendation_for_score",
    "tier_for_score",
]
