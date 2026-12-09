"""RapidFuzz-based query relevance check.

A cheap pre-LLM gate that rejects off-topic results (e.g. a broad feed
or board returning unrelated roles for a narrow search). See ADR-013
and ticket 321.
"""

from __future__ import annotations

from rapidfuzz import fuzz

DEFAULT_THRESHOLD: int = 80


def is_query_relevant(
    title: str,
    query: str,
    threshold: int = DEFAULT_THRESHOLD,
) -> bool:
    """Return True if ``title`` is fuzzy-similar enough to ``query``.

    Uses ``rapidfuzz.fuzz.WRatio`` which combines ratio / partial_ratio /
    token_sort / token_set and picks the best — tolerant of word order and
    minor typos, strict against genuinely unrelated titles.

    Args:
        title: Job title returned by the scraper.
        query: Search query the user supplied.
        threshold: Minimum WRatio score (0-100) to consider relevant. Default
            is 80, which keeps typo-matches but drops most off-topic results.

    Returns:
        ``True`` when ``WRatio(title, query) >= threshold``. Empty inputs are
        treated as non-matches.
    """
    if not title or not query:
        return False
    return fuzz.WRatio(title, query) >= threshold
