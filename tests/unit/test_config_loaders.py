"""Unit tests for the MT-03 per-user config loaders.

Covers:

* TTL invalidation: an edited per-user TOML surfaces after the 60 s TTL
  elapses (verified via :mod:`freezegun`).
* Strict-mode FileNotFoundError when ``HIREEX_AUTH__STRICT_USER_CONFIG=true``.
* Slugifier hard-rejects path-traversal punctuation.
* Migration script is byte-stable on the second invocation.
* Deprecation warnings on the legacy globals.
* Global fallback when the per-user file is absent.
* User-specific TOML wins for both profile + settings loaders.
"""

from __future__ import annotations

from collections.abc import Iterator
import os
from pathlib import Path
import shutil
import subprocess
import sys

from freezegun import freeze_time
import pytest

from core import config as cfg

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _reset_caches() -> Iterator[None]:
    """Drop cached entries between cases so state never bleeds."""
    cfg._clear_user_caches()
    yield
    cfg._clear_user_caches()


@pytest.fixture
def _toml_factory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point the loaders at an isolated ``config/`` tree under ``tmp_path``.

    Yields the temp config dir. The original loaders' ``_config_dir``
    helper is patched so tests can write per-user TOMLs without
    touching the repo's ``config/`` tree.
    """
    cfg_dir = tmp_path / "config"
    (cfg_dir / "profiles").mkdir(parents=True)
    (cfg_dir / "queries").mkdir(parents=True)
    (cfg_dir / "user_settings").mkdir(parents=True)
    monkeypatch.setattr(cfg, "_config_dir", lambda: cfg_dir)
    return cfg_dir


# ---------------------------------------------------------------------------
# Slugifier
# ---------------------------------------------------------------------------


def test_slugify_user_email_normalises_case_and_whitespace() -> None:
    assert (
        cfg._slugify_user_email("  Alice+Foo@Example.COM  ") == "alice+foo@example.com"
    )


def test_slugify_user_email_rejects_path_traversal() -> None:
    """Reject anything that could escape ``config/profiles/``."""
    for evil in ("../etc/passwd", "..", "x/../y", "a\\b", "a/b@c.com"):
        with pytest.raises(ValueError):
            cfg._slugify_user_email(evil)


def test_slugify_user_email_rejects_empty() -> None:
    with pytest.raises(ValueError):
        cfg._slugify_user_email("   ")


# ---------------------------------------------------------------------------
# Profile loader
# ---------------------------------------------------------------------------


def test_user_specific_profile_returned_when_present(_toml_factory: Path) -> None:
    """A per-user TOML wins over the global ``candidate_profile.toml``."""
    user = "alice@example.com"
    (_toml_factory / "profiles" / f"{user}.toml").write_text(
        '[candidateProfile]\nsummary = "ALICE_SENTINEL"\n',
        encoding="utf-8",
    )
    profile = cfg.get_candidate_profile_for_user(user)
    assert profile.candidateProfile["summary"] == "ALICE_SENTINEL"


def test_global_fallback_when_user_file_missing(_toml_factory: Path) -> None:
    """Without a per-user TOML the loader reads the global file + logs once."""
    (_toml_factory / "candidate_profile.toml").write_text(
        '[candidateProfile]\nsummary = "GLOBAL_SENTINEL"\n',
        encoding="utf-8",
    )
    profile = cfg.get_candidate_profile_for_user("nobody@example.com")
    assert profile.candidateProfile["summary"] == "GLOBAL_SENTINEL"
    assert ("nobody@example.com", "profile") in cfg._FALLBACK_LOGGED


# ---------------------------------------------------------------------------
# Strict-mode
# ---------------------------------------------------------------------------


def test_strict_mode_raises_on_missing_user_file(
    _toml_factory: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HIREEX_AUTH__STRICT_USER_CONFIG", "true")
    with pytest.raises(FileNotFoundError):
        cfg.get_candidate_profile_for_user("ghost@example.com")


def test_strict_mode_raises_for_settings_loader(
    _toml_factory: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HIREEX_AUTH__STRICT_USER_CONFIG", "true")
    with pytest.raises(FileNotFoundError):
        cfg.get_settings_for_user("ghost@example.com")


# ---------------------------------------------------------------------------
# TTL
# ---------------------------------------------------------------------------


def test_ttl_cache_invalidates_after_60s(_toml_factory: Path) -> None:
    """An edit surfaces after the 60 s TTL elapses."""
    user = "ttl@example.com"
    user_path = _toml_factory / "profiles" / f"{user}.toml"
    user_path.write_text(
        '[candidateProfile]\nsummary = "BEFORE"\n',
        encoding="utf-8",
    )

    with freeze_time("2026-04-25 12:00:00") as frozen:
        first = cfg.get_candidate_profile_for_user(user)
        assert first.candidateProfile["summary"] == "BEFORE"

        # Mutate the TOML on disk; the cache should still hand back the
        # previous payload because the TTL has not yet elapsed.
        user_path.write_text(
            '[candidateProfile]\nsummary = "AFTER"\n',
            encoding="utf-8",
        )
        cached = cfg.get_candidate_profile_for_user(user)
        assert cached.candidateProfile["summary"] == "BEFORE"

        # Advance past the 60 s TTL — next call must re-read the file.
        frozen.tick(delta=65)
        refreshed = cfg.get_candidate_profile_for_user(user)
        assert refreshed.candidateProfile["summary"] == "AFTER"


# ---------------------------------------------------------------------------
# Settings loader
# ---------------------------------------------------------------------------


def test_settings_loader_applies_user_specific_toml(
    _toml_factory: Path,
) -> None:
    user = "alice@example.com"
    (_toml_factory / "user_settings" / f"{user}.toml").write_text(
        "[scoring]\nbatch_size = 99\n",
        encoding="utf-8",
    )
    settings = cfg.get_settings_for_user(user)
    assert settings.scoring.batch_size == 99


def test_settings_loader_falls_back_to_global(_toml_factory: Path) -> None:
    (_toml_factory / "settings.toml").write_text(
        "[scoring]\nbatch_size = 7\n",
        encoding="utf-8",
    )
    settings = cfg.get_settings_for_user("nobody@example.com")
    assert settings.scoring.batch_size == 7
    assert ("nobody@example.com", "settings") in cfg._FALLBACK_LOGGED


# ---------------------------------------------------------------------------
# Migration script
# ---------------------------------------------------------------------------


def _seed_global_tomls(cfg_dir: Path) -> None:
    """Write the three legacy global TOMLs the migration script reads."""
    (cfg_dir / "candidate_profile.toml").write_text(
        '[candidateProfile]\nsummary = "GLOBAL"\n',
        encoding="utf-8",
    )
    (cfg_dir / "search_queries.toml").write_text(
        '[[search_queries]]\nkeywords = "x"\n',
        encoding="utf-8",
    )
    (cfg_dir / "settings.toml").write_text(
        "[scoring]\nbatch_size = 5\n",
        encoding="utf-8",
    )


def _run_migration(cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            str(_REPO_ROOT / "scripts" / "migrate_global_to_user_configs.py"),
        ],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=True,
        env={**os.environ, "PYTHONPATH": str(_REPO_ROOT)},
    )


def test_migration_script_is_idempotent(tmp_path: Path) -> None:
    """Two consecutive runs leave the target files byte-identical."""
    cfg_dir = tmp_path / "config"
    cfg_dir.mkdir()
    _seed_global_tomls(cfg_dir)

    # The script reads the cwd-relative ``config/`` tree so we run it
    # from a sibling directory that mirrors the repo layout.
    work_dir = tmp_path
    # The script resolves config/ relative to its own location — copy
    # it next to the temp config tree so the resolution finds our seeds.
    scripts_dir = work_dir / "scripts"
    scripts_dir.mkdir()
    shutil.copy2(
        _REPO_ROOT / "scripts" / "migrate_global_to_user_configs.py",
        scripts_dir / "migrate_global_to_user_configs.py",
    )

    out1 = _run_migration(work_dir)
    snapshot = {p: p.read_bytes() for p in (work_dir / "config").rglob("*.toml")}
    assert (
        any(
            "copied" in line
            for line in out1.stderr.splitlines() + out1.stdout.splitlines()
        )
        or any("copied" in line for line in out1.stderr.splitlines())
        or "copied" in (out1.stdout + out1.stderr)
    )

    out2 = _run_migration(work_dir)
    after = {p: p.read_bytes() for p in (work_dir / "config").rglob("*.toml")}
    assert snapshot == after
    assert "skip:" in (out2.stdout + out2.stderr)


# ---------------------------------------------------------------------------
# Deprecation
# ---------------------------------------------------------------------------


def test_deprecated_wrappers_emit_warning(_toml_factory: Path) -> None:
    """The three legacy globals must emit a ``DeprecationWarning``."""
    with pytest.warns(DeprecationWarning):
        cfg.get_settings()
    with pytest.warns(DeprecationWarning):
        cfg.get_search_queries()
    with pytest.warns(DeprecationWarning):
        cfg.get_candidate_profile()
