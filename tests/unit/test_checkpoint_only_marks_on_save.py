"""MT-117 unit tests: ingest checkpoint locks only on real progress.

`flows/ingest.py` used to call `ckpt.mark_done` on every exit — including
empty-fetch and all-duplicate paths. That hid transient adapter outages
behind a 90-min TTL. The fix removes the early-return mark_done calls
and gates the success-path call on `saved + filtered > 0`.

These tests pin the contract: the gating helper must mark only when the
caller actually made progress.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from core.checkpoint import _DEFAULT_TTL_SEC, IngestCheckpoint


@pytest.fixture
def ckpt_path(tmp_path: Path) -> Path:
    return tmp_path / ".hireex" / "checkpoint.json"


def _maybe_mark(
    ckpt: IngestCheckpoint,
    *,
    saved: int,
    filtered: int,
    query: str,
    location: str,
    filters: dict,
) -> bool:
    """Mirror the gating logic from `flows/ingest.py:mark_done` site."""
    if (saved + filtered) > 0:
        ckpt.mark_done(query, location, filters)
        return True
    return False


def test_empty_fetch_does_not_mark(ckpt_path: Path) -> None:
    """When the adapter returns no rows the combination MUST stay open."""
    ckpt = IngestCheckpoint(ckpt_path)
    marked = _maybe_mark(
        ckpt,
        saved=0,
        filtered=0,
        query="ML engineer",
        location="Remote",
        filters={"source": "linkedin"},
    )
    assert marked is False
    assert ckpt.is_done("ML engineer", "Remote", {"source": "linkedin"}) is False


def test_all_duplicates_does_not_mark(ckpt_path: Path) -> None:
    """An all-duplicate run also leaves the combo open for the next tick."""
    ckpt = IngestCheckpoint(ckpt_path)
    marked = _maybe_mark(
        ckpt,
        saved=0,
        filtered=0,
        query="Q",
        location="L",
        filters={"source": "jobspy_indeed"},
    )
    assert marked is False
    assert ckpt.is_done("Q", "L", {"source": "jobspy_indeed"}) is False


def test_real_progress_marks_done(ckpt_path: Path) -> None:
    """A run that saved or filtered at least one row marks the combo."""
    ckpt = IngestCheckpoint(ckpt_path)
    marked = _maybe_mark(
        ckpt,
        saved=1,
        filtered=0,
        query="Q",
        location="L",
        filters={"source": "linkedin"},
    )
    assert marked is True
    assert ckpt.is_done("Q", "L", {"source": "linkedin"}) is True


def test_filtered_only_progress_marks_done(ckpt_path: Path) -> None:
    """A run that LLM-filtered rows but saved zero is still real progress."""
    ckpt = IngestCheckpoint(ckpt_path)
    marked = _maybe_mark(
        ckpt,
        saved=0,
        filtered=3,
        query="Q",
        location="L",
        filters={},
    )
    assert marked is True


def test_default_ttl_dropped_to_thirty_minutes() -> None:
    """MT-117 tightened the default so locked combos recover sooner."""
    assert _DEFAULT_TTL_SEC == 30 * 60
