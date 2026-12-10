"""Unit tests for the eval runner aggregation helpers.

Covers the three pure paths:

1. bucket thresholds at the 86 / 50 / None boundaries.
2. aggregate() on a perfectly-aligned sample (agreement == 1.0).
3. aggregate() on a flipped sample (regression flavor) — agreement drops
   and the largest |delta| surfaces as the top disagreement.

OpenRouter is never called — the runner is exercised through its pure
helpers, and the ``scorer`` injection point keeps HTTP out of this file.
"""

from __future__ import annotations

import pytest

from core.eval.runner import Bucket, EvalRow, _aggregate, bucket_of


def test_bucket_thresholds() -> None:
    """Bucket boundaries must lie at 86 (applied) and 50 (next)."""
    assert bucket_of(99) is Bucket.applied
    assert bucket_of(86) is Bucket.applied
    assert bucket_of(85.9) is Bucket.next
    assert bucket_of(50) is Bucket.next
    assert bucket_of(49.9) is Bucket.skipped
    assert bucket_of(0) is Bucket.skipped
    assert bucket_of(None) is Bucket.skipped


def test_aggregate_perfect_agreement() -> None:
    """When every new_score bucket matches user_action, agreement == 1.0."""
    rows = [
        EvalRow(1, "FDE", "Anthropic", "applied", 92.0, 93.0, 1.0),
        EvalRow(2, "SWE", "Tavily", "skipped", 14.0, 18.0, 4.0),
        EvalRow(3, "Agent", "Poggio", "applied", 88.0, 90.0, 2.0),
    ]

    result = _aggregate(rows)

    assert result.n == 3
    assert result.agreement == 1.0
    assert result.confusion["applied"]["applied"] == 2
    assert result.confusion["skipped"]["skipped"] == 1
    # MAE is the mean of |delta| for rows with a non-None old_score.
    assert result.mae == pytest.approx((1.0 + 4.0 + 2.0) / 3)


def test_aggregate_regression_flip() -> None:
    """A flipped applied→skipped row drops agreement and surfaces on top."""
    rows = [
        # Anthropic used to score 92 (applied); now 40 (skipped) — hard flip.
        EvalRow(1, "FDE", "Anthropic", "applied", 92.0, 40.0, -52.0),
        EvalRow(2, "SWE", "Tavily", "skipped", 14.0, 18.0, 4.0),
    ]

    result = _aggregate(rows)

    assert result.n == 2
    assert result.agreement == 0.5
    assert result.mae == pytest.approx((52.0 + 4.0) / 2)  # 28.0
    # Top disagreement is the biggest |delta|, i.e. the flipped row.
    assert result.top_disagreements[0].id == 1
    # Confusion off-diagonal must capture the flip.
    assert result.confusion["applied"]["skipped"] == 1
    assert result.confusion["skipped"]["skipped"] == 1
