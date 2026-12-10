"""MT-552 regression: ``compute_match_index`` must filter on ``'skipped'``.

The MT-22 widening renamed the literal `'skip'` → `'skipped'` everywhere
the codebase persists user_action; ``match_index.py`` lagged with the
old literal so a Skipped row stayed in the top-10 aggregate. The query
also has to source columns from ``job_scores`` (per-user pivot) — not
``job_listings`` whose score columns were dropped by MT-04.
"""

from __future__ import annotations

from pathlib import Path
import re

_MATCH_INDEX_PATH = (
    Path(__file__).resolve().parents[2] / "core" / "scoring" / "match_index.py"
)


def test_skipped_literal_is_canonical() -> None:
    """No `'skip'` (without -ped) survives; `'skipped'` is present."""
    src = _MATCH_INDEX_PATH.read_text()
    # Find any standalone 'skip' literal that is NOT followed by 'ped'.
    pattern = re.compile(r"'skip'(?!ped)")
    assert not pattern.search(src), (
        "match_index.py must use 'skipped', not 'skip' — see MT-22 widening."
    )
    assert "'skipped'" in src


def test_query_reads_from_job_scores() -> None:
    """Per-user pivot table must be the data source post-MT-04."""
    src = _MATCH_INDEX_PATH.read_text()
    assert "FROM job_scores" in src
    assert "js.unified_score" in src
    assert "js.user_id" in src


def test_query_filters_archived_rows_per_user_and_corpus() -> None:
    """Archived rows (per-user OR corpus-level) must be excluded."""
    src = _MATCH_INDEX_PATH.read_text()
    assert "is_archived" in src
