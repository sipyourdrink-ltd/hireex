"""MT-119 — semantic-dup mirror copies ``prefilter_match_score``.

The standalone prefilter sweep selects on ``prefilter_match_score IS
NULL``. Without copying that column from the source row onto a freshly
inserted dup mirror, the sweep re-bills the LLM on every dup hit and
can drop a shortlisted row when the second classify disagrees with the
first. Copying the column closes the gap.
"""

from __future__ import annotations

from core.semantic.store import _SCORED_AXES_COLUMNS


def test_prefilter_match_score_in_scored_axes() -> None:
    """The column-copy list must include ``prefilter_match_score``."""
    assert "prefilter_match_score" in _SCORED_AXES_COLUMNS


def test_scored_axes_columns_unchanged_otherwise() -> None:
    """Sanity: the well-known axes are still in the list."""
    expected = {
        "unified_score",
        "match_score",
        "penalty_score",
        "risk_score",
        "friction_score",
        "role_fit",
        "stack_match",
        "ai_depth",
        "salary_potential",
        "growth",
        "ai_model_reasoning",
        "tailoring_hint",
        "prefilter_match_score",
    }
    assert set(_SCORED_AXES_COLUMNS) == expected
