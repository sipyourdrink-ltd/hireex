"""Unit tests for core.filters.fuzz (ticket 321)."""

from __future__ import annotations

import pytest
from rapidfuzz import fuzz

from core.filters.fuzz import DEFAULT_THRESHOLD, is_query_relevant


def test_wratio_identical_returns_100() -> None:
    """Sanity-check the underlying WRatio behavior we rely on."""
    assert fuzz.WRatio("Applied AI Engineer", "Applied AI Engineer") == 100


def test_identical_title_and_query_is_relevant() -> None:
    assert is_query_relevant("Applied AI Engineer", "Applied AI Engineer")


def test_typo_in_title_still_passes_default_threshold() -> None:
    # One-letter typo: WRatio stays comfortably above 80.
    assert is_query_relevant("Applied AI Enginer", "Applied AI Engineer")


def test_unrelated_title_is_rejected() -> None:
    # Completely unrelated domain should not survive threshold 80.
    assert not is_query_relevant("Sales Manager", "Applied AI Engineer")


def test_word_order_variation_still_matches() -> None:
    # WRatio includes token_sort/token_set — word order shouldn't matter.
    assert is_query_relevant("AI Engineer, Applied", "Applied AI Engineer")


def test_empty_inputs_are_non_matches() -> None:
    assert not is_query_relevant("", "Applied AI Engineer")
    assert not is_query_relevant("Applied AI Engineer", "")
    assert not is_query_relevant("", "")


def test_threshold_is_configurable() -> None:
    # "Sales Manager" vs "AI Engineer" scores low; a high threshold rejects,
    # a very low threshold should accept the same pair.
    assert not is_query_relevant("Sales Manager", "AI Engineer", threshold=80)
    assert is_query_relevant("Sales Manager", "AI Engineer", threshold=10)


def test_default_threshold_constant() -> None:
    assert DEFAULT_THRESHOLD == 80


if __name__ == "__main__":  # pragma: no cover
    pytest.main([__file__, "-x", "-q"])
