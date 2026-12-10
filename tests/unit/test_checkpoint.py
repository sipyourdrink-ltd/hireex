"""Unit tests for :mod:`core.checkpoint` (T-322)."""

from __future__ import annotations

import json
from pathlib import Path
import threading

import pytest

from core.checkpoint import IngestCheckpoint, _combo_key


@pytest.fixture
def ckpt_path(tmp_path: Path) -> Path:
    """Return a fresh checkpoint path inside a pytest tmpdir."""
    return tmp_path / ".hireex" / "checkpoint.json"


def test_mark_and_is_done_roundtrip(ckpt_path: Path) -> None:
    """mark_done persists; a fresh instance sees the combo as done."""
    ckpt = IngestCheckpoint(ckpt_path)
    assert ckpt.is_done("Python Developer", "Remote", {"limit": 30}) is False

    ckpt.mark_done("Python Developer", "Remote", {"limit": 30})
    assert ckpt.is_done("Python Developer", "Remote", {"limit": 30}) is True

    # A fresh checkpoint loaded from disk must see the same combo as done.
    reloaded = IngestCheckpoint(ckpt_path).load()
    assert reloaded.is_done("Python Developer", "Remote", {"limit": 30}) is True


def test_is_done_false_before_mark(ckpt_path: Path) -> None:
    """is_done returns False for combos that were never marked."""
    ckpt = IngestCheckpoint(ckpt_path).load()
    assert ckpt.is_done("ML Engineer", "Berlin", {"f": 1}) is False


def test_filter_hash_is_part_of_key(ckpt_path: Path) -> None:
    """Changing filters produces a distinct key — same query rescraped."""
    ckpt = IngestCheckpoint(ckpt_path)
    ckpt.mark_done("SRE", "NYC", {"listed_at_hours": 24})
    assert ckpt.is_done("SRE", "NYC", {"listed_at_hours": 24}) is True
    # Different filter → different key → not done.
    assert ckpt.is_done("SRE", "NYC", {"listed_at_hours": 168}) is False


def test_combo_key_is_deterministic_regardless_of_filter_order() -> None:
    """_combo_key must not depend on dict insertion order."""
    a = _combo_key("q", "loc", {"a": 1, "b": 2})
    b = _combo_key("q", "loc", {"b": 2, "a": 1})
    assert a == b


def test_reset_clears_file_and_memory(ckpt_path: Path) -> None:
    """reset() empties the in-memory set and deletes the on-disk file."""
    ckpt = IngestCheckpoint(ckpt_path)
    ckpt.mark_done("q", "loc", {})
    assert ckpt_path.exists()

    ckpt.reset()
    assert ckpt.done == set()
    assert not ckpt_path.exists()

    # is_done is False after reset.
    assert ckpt.is_done("q", "loc", {}) is False


def test_reset_is_idempotent_when_file_missing(ckpt_path: Path) -> None:
    """reset() on a never-written checkpoint must not raise."""
    ckpt = IngestCheckpoint(ckpt_path)
    ckpt.reset()  # no-op, must not raise
    assert ckpt.done == set()


def test_atomic_write_produces_valid_json(ckpt_path: Path) -> None:
    """The on-disk file must always be valid JSON with a 'done' list."""
    ckpt = IngestCheckpoint(ckpt_path)
    ckpt.mark_done("q", "loc", {})
    payload = json.loads(ckpt_path.read_text(encoding="utf-8"))
    assert isinstance(payload, dict)
    assert isinstance(payload["done"], list)
    assert len(payload["done"]) == 1


def test_corrupt_checkpoint_is_treated_as_empty(ckpt_path: Path) -> None:
    """A malformed checkpoint file must not break load()."""
    ckpt_path.parent.mkdir(parents=True, exist_ok=True)
    ckpt_path.write_text("{not json", encoding="utf-8")

    ckpt = IngestCheckpoint(ckpt_path).load()
    assert ckpt.done == set()
    # Subsequent writes must succeed and overwrite the corrupt file.
    ckpt.mark_done("q", "loc", {})
    assert ckpt.is_done("q", "loc", {}) is True


def test_concurrent_writes_do_not_corrupt_file(ckpt_path: Path) -> None:
    """Two threads marking different combos must leave the file valid."""
    ckpt_a = IngestCheckpoint(ckpt_path)
    ckpt_b = IngestCheckpoint(ckpt_path)

    def worker(ckpt: IngestCheckpoint, tag: str) -> None:
        for i in range(20):
            ckpt.mark_done(f"{tag}-{i}", "loc", {"i": i})

    t1 = threading.Thread(target=worker, args=(ckpt_a, "a"))
    t2 = threading.Thread(target=worker, args=(ckpt_b, "b"))
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    # The on-disk file must still be valid JSON. The union of keys that
    # survive is whatever won the last atomic rename — but it must be a
    # well-formed document (no partial writes).
    payload = json.loads(ckpt_path.read_text(encoding="utf-8"))
    assert isinstance(payload["done"], list)
    assert all(isinstance(x, str) for x in payload["done"])


def test_none_location_is_normalised(ckpt_path: Path) -> None:
    """Passing ``None`` for location must equal passing ``''``."""
    ckpt = IngestCheckpoint(ckpt_path)
    ckpt.mark_done("q", "", {})
    # Passing None should hash the same as ''.
    assert ckpt.is_done("q", "", {}) is True
    assert _combo_key("q", None, {}) == _combo_key("q", "", {})  # type: ignore[arg-type]
