"""MT-256 — per-user IngestCheckpoint isolation.

Pre-fix the checkpoint was a single global file; two tenants on the
same ``(query, location)`` combo collided and the second tenant's
``dropped_user_reject`` filter never got to apply. This module asserts
the per-user files are isolated end-to-end.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from core.checkpoint import IngestCheckpoint, _path_for_user, _slug_for_user


def test_alice_done_does_not_skip_bob(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Alice marking a combo done must NOT short-circuit Bob's combo."""
    monkeypatch.chdir(tmp_path)

    ckpt_a = IngestCheckpoint(user_id="alice@example.com")
    ckpt_a.mark_done("ML engineer", "Remote", {"source": "greenhouse"})

    ckpt_b = IngestCheckpoint(user_id="bob@example.com")
    assert ckpt_b.is_done("ML engineer", "Remote", {"source": "greenhouse"}) is False


def test_per_user_paths_are_distinct() -> None:
    """The resolver must produce distinct paths for distinct users."""
    p_a = _path_for_user("alice@example.com")
    p_b = _path_for_user("bob@example.com")
    assert p_a != p_b
    assert p_a.parent.name == "checkpoints"
    assert p_b.parent.name == "checkpoints"


def test_legacy_global_path_for_no_user() -> None:
    """``user_id=None`` returns the legacy global checkpoint path."""
    legacy = _path_for_user(None)
    assert legacy.name == "checkpoint.json"
    assert legacy.parent.name == ".hireex"


def test_slug_is_filesystem_safe() -> None:
    """The slug must collapse special chars but stay deterministic."""
    slug_a = _slug_for_user("Alex.O'Brien+test@example.com")
    slug_b = _slug_for_user("Alex.O'Brien+test@example.com")
    assert slug_a == slug_b
    assert "/" not in slug_a
    assert "@" not in slug_a
    # Hash suffix preserves uniqueness for collapsing emails.
    other = _slug_for_user("alex_obrien_test_example.com")
    assert other != slug_a


def test_alice_load_after_bob_writes_keeps_alice_clean(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Loading Alice's checkpoint AFTER Bob writes must see no Alice combos."""
    monkeypatch.chdir(tmp_path)

    ckpt_b = IngestCheckpoint(user_id="bob@example.com")
    ckpt_b.mark_done("Backend dev", "Berlin", {"source": "indeed"})

    fresh_alice = IngestCheckpoint(user_id="alice@example.com").load()
    assert fresh_alice.done == set()
    assert fresh_alice.is_done("Backend dev", "Berlin", {"source": "indeed"}) is False
