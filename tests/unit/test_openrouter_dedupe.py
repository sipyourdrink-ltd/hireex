"""MT-90: Tests for the DB-driven dedupe pass.

Incident shape (2026-04-26): 20+ OpenRouter sub-keys all named
``hireex-c25a33ae`` exist in the master account. Exactly one is the
canonical per-user key recorded in ``users.openrouter_key_hash``; the
others are duplicates from a racy create path. The dedupe pass MUST
delete only the non-canonical members of each name-group.

Also covers the safety guards:

* No DB match in a duplicate group → no deletion (operator surface).
* Singleton group → no deletion regardless of DB state.
* Protected labels (``hireex``, ``homepage``) → never deleted.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest


pytestmark = pytest.mark.skip(
    reason="cut-step-2: scripts/cleanup_openrouter_orphan_keys.py was removed as an ops script"
)

# --------------------------------------------------------------------------- #
# Module loader — keep the script importable without polluting sys.path
# --------------------------------------------------------------------------- #


def _load_cleanup_module() -> ModuleType:
    """Import ``scripts/cleanup_openrouter_orphan_keys.py`` as a module.

    The file lives outside the regular package tree (``scripts/`` is a
    declared package via pyproject ``[tool.hatch.build.targets.wheel]``
    but only via the wheel build; tests run from source). Loading by
    spec keeps the test isolated from build config drift.
    """
    repo_root = Path(__file__).resolve().parents[2]
    target = repo_root / "scripts" / "cleanup_openrouter_orphan_keys.py"
    spec = importlib.util.spec_from_file_location(
        "cleanup_openrouter_orphan_keys",
        target,
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def cleanup_mod(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    """Cleanup module with the management-key loader stubbed.

    The script's ``_load_management_key`` aborts the process when the
    env var is missing; tests don't need the real key, just a non-empty
    string the auth-headers builder can splice into a Bearer.
    """
    monkeypatch.setenv("OPENROUTER_MANAGEMENT_KEY", "sk-or-mgmt-test")
    return _load_cleanup_module()


# --------------------------------------------------------------------------- #
# Happy-path: 3 keys in a group, 1 canonical → 2 duplicates deleted.
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_dedupe_keeps_canonical_deletes_others(
    cleanup_mod: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Three keys named ``hireex-userX``, one matches DB → 2 deletions.

    Spec for the live incident shape: only ``users.openrouter_key_hash``
    determines who is canonical. The other two are revoked.
    """
    KeyRecord = cleanup_mod.KeyRecord
    canonical_hash = "hash-canonical-userX"
    duplicate_hashes = ["hash-dup-1", "hash-dup-2"]

    keys = [
        KeyRecord(
            hash=canonical_hash,
            name="hireex-userX",
            created_at="2026-04-25T10:00:00Z",
            usage=0.0,
        ),
        KeyRecord(
            hash=duplicate_hashes[0],
            name="hireex-userX",
            created_at="2026-04-26T11:00:00Z",
            usage=0.0,
        ),
        KeyRecord(
            hash=duplicate_hashes[1],
            name="hireex-userX",
            created_at="2026-04-26T11:05:00Z",
            usage=0.0,
        ),
    ]

    deleted: list[str] = []

    async def fake_delete(client, key_hash, *, dry_run) -> bool:  # type: ignore[no-untyped-def]
        if not dry_run:
            deleted.append(key_hash)
        return True

    monkeypatch.setattr(cleanup_mod, "delete_key", fake_delete)

    counters = await cleanup_mod.dedupe_user_keys(
        dry_run=False,
        canonical_hashes={canonical_hash},
        keys=keys,
    )

    assert counters["deleted"] == 2
    assert counters["kept"] == 1
    assert counters["ambiguous"] == 0
    assert counters["errors"] == 0
    assert sorted(deleted) == sorted(duplicate_hashes)
    # Canonical MUST NOT be in the delete list.
    assert canonical_hash not in deleted


# --------------------------------------------------------------------------- #
# Dry-run path — no HTTP DELETE issued, counters still accurate.
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_dedupe_dry_run_does_not_delete(
    cleanup_mod: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``--dry-run`` simulates: counters report deletes, HTTP path skipped."""
    KeyRecord = cleanup_mod.KeyRecord
    keys = [
        KeyRecord(hash="hash-good", name="hireex-u", created_at="", usage=0),
        KeyRecord(hash="hash-bad-1", name="hireex-u", created_at="", usage=0),
        KeyRecord(hash="hash-bad-2", name="hireex-u", created_at="", usage=0),
    ]

    actual_http_calls: list[str] = []

    async def fake_delete(client, key_hash, *, dry_run) -> bool:  # type: ignore[no-untyped-def]
        if not dry_run:
            actual_http_calls.append(key_hash)
        return True

    monkeypatch.setattr(cleanup_mod, "delete_key", fake_delete)

    counters = await cleanup_mod.dedupe_user_keys(
        dry_run=True,
        canonical_hashes={"hash-good"},
        keys=keys,
    )

    assert counters["deleted"] == 2
    assert actual_http_calls == []  # dry-run: no real HTTP call.


# --------------------------------------------------------------------------- #
# Safety: ambiguous group (no DB match, >1 keys) → no-op + loud log.
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_dedupe_ambiguous_group_is_not_deleted(
    cleanup_mod: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """No DB row owns any key in a duplicate group → leave them alone.

    The script must surface this to the operator (warning log) instead
    of guessing — guessing wrong revokes a real user's key.
    """
    KeyRecord = cleanup_mod.KeyRecord
    keys = [
        KeyRecord(hash="hash-a", name="hireex-orphan", created_at="", usage=0),
        KeyRecord(hash="hash-b", name="hireex-orphan", created_at="", usage=0),
    ]
    deleted: list[str] = []

    async def fake_delete(client, key_hash, *, dry_run) -> bool:  # type: ignore[no-untyped-def]
        deleted.append(key_hash)
        return True

    monkeypatch.setattr(cleanup_mod, "delete_key", fake_delete)

    with caplog.at_level("WARNING"):
        counters = await cleanup_mod.dedupe_user_keys(
            dry_run=False,
            canonical_hashes=set(),  # empty DB → ambiguous group.
            keys=keys,
        )

    assert deleted == []
    assert counters["deleted"] == 0
    assert counters["ambiguous"] == 2
    assert any("AMBIGUOUS" in rec.message for rec in caplog.records)


# --------------------------------------------------------------------------- #
# Safety: singleton group is always kept (master, fresh provisions).
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_dedupe_singleton_group_kept(
    cleanup_mod: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A name-group of 1 key is always preserved, DB-match or not."""
    KeyRecord = cleanup_mod.KeyRecord
    keys = [
        KeyRecord(hash="solo-1", name="hireex-master-noop", created_at="", usage=0),
        KeyRecord(hash="solo-2", name="hireex-other-user", created_at="", usage=0),
    ]
    deleted: list[str] = []

    async def fake_delete(client, key_hash, *, dry_run) -> bool:  # type: ignore[no-untyped-def]
        deleted.append(key_hash)
        return True

    monkeypatch.setattr(cleanup_mod, "delete_key", fake_delete)

    counters = await cleanup_mod.dedupe_user_keys(
        dry_run=False,
        canonical_hashes={"solo-1"},  # only one matches; other has no row.
        keys=keys,
    )

    assert deleted == []
    assert counters["deleted"] == 0
    assert counters["kept"] == 2


# --------------------------------------------------------------------------- #
# Safety: protected labels (master, homepage) — never touched by dedupe.
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_dedupe_protected_labels_skipped(
    cleanup_mod: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``hireex`` master label MUST never be deleted, even if duplicates exist.

    Two ``hireex`` keys is a recovery-scenario shape (rotation in
    progress). The orphan sweep's protected-label list owns this; the
    dedupe pass must defer.
    """
    KeyRecord = cleanup_mod.KeyRecord
    keys = [
        KeyRecord(hash="master-1", name="hireex", created_at="", usage=10),
        KeyRecord(hash="master-2", name="hireex", created_at="", usage=0),
    ]
    deleted: list[str] = []

    async def fake_delete(client, key_hash, *, dry_run) -> bool:  # type: ignore[no-untyped-def]
        deleted.append(key_hash)
        return True

    monkeypatch.setattr(cleanup_mod, "delete_key", fake_delete)

    counters = await cleanup_mod.dedupe_user_keys(
        dry_run=False,
        canonical_hashes={"master-1"},
        keys=keys,
    )

    assert deleted == []
    assert counters["deleted"] == 0
    assert counters["kept"] == 2
