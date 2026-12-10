"""MT-125 — ``JobScore`` clamps out-of-range axes instead of rejecting.

The legacy schema used ``Field(ge=..., le=...)``; an LLM emitting
``role_fit: 11.5`` raised ``ValidationError`` and the retry path burnt
2x cost on a deterministic schema mismatch. With clamps in place, the
row parses on the first call and the misbehaviour count surfaces as a
WARN log line.
"""

from __future__ import annotations

import pytest

from core.scoring.schemas import JobScore


def _good_payload(**overrides: object) -> dict[str, object]:
    """Return a baseline good JobScore payload, optionally overridden."""
    base: dict[str, object] = {
        "match_score": 80,
        "penalty_score": 10,
        "risk_score": 10,
        "friction_score": 10,
        "role_fit": 7.0,
        "stack_match": 8.0,
        "ai_depth": 7.0,
        "salary_potential": 6.0,
        "growth": 7.0,
        "reasoning": "x",
    }
    base.update(overrides)
    return base


@pytest.mark.parametrize(
    "axis",
    [
        "role_fit",
        "stack_match",
        "ai_depth",
        "salary_potential",
        "growth",
    ],
)
def test_float_axis_overflow_clamped_to_ten(axis: str) -> None:
    payload = _good_payload(**{axis: 11.5})
    js = JobScore.model_validate(payload)
    assert getattr(js, axis) == 10.0


@pytest.mark.parametrize(
    "axis",
    [
        "role_fit",
        "stack_match",
        "ai_depth",
        "salary_potential",
        "growth",
    ],
)
def test_float_axis_underflow_clamped_to_zero(axis: str) -> None:
    payload = _good_payload(**{axis: -2.5})
    js = JobScore.model_validate(payload)
    assert getattr(js, axis) == 0.0


@pytest.mark.parametrize(
    "axis",
    [
        "match_score",
        "penalty_score",
        "risk_score",
        "friction_score",
    ],
)
def test_int_axis_overflow_clamped_to_99(axis: str) -> None:
    payload = _good_payload(**{axis: 150})
    js = JobScore.model_validate(payload)
    assert getattr(js, axis) == 99


@pytest.mark.parametrize(
    "axis",
    [
        "match_score",
        "penalty_score",
        "risk_score",
        "friction_score",
    ],
)
def test_int_axis_underflow_clamped_to_one(axis: str) -> None:
    payload = _good_payload(**{axis: -10})
    js = JobScore.model_validate(payload)
    assert getattr(js, axis) == 1


def test_in_range_values_pass_through_unchanged() -> None:
    payload = _good_payload(role_fit=7.5, match_score=42)
    js = JobScore.model_validate(payload)
    assert js.role_fit == 7.5
    assert js.match_score == 42


def test_clamp_emits_warning(caplog: pytest.LogCaptureFixture) -> None:
    """Out-of-range value must surface a structured WARN line."""
    import logging

    with caplog.at_level(logging.WARNING, logger="core.scoring.schemas"):
        JobScore.model_validate(_good_payload(role_fit=11.5))
    assert any("score.axis_clamped" in rec.getMessage() for rec in caplog.records)
