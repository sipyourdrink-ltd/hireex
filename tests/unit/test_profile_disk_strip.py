"""Trait sections do not survive on disk (review n1).

At startup the profile store is scanned once; only files that still carry
a trait section or key are rewritten, atomically, keeping every other
line byte-for-byte where possible. Logs carry counts only.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
import stat
import tomllib
from typing import Any

import pytest

from core.profile import disk_strip
from core.profile.traits import strip_excluded_profile_traits

LEGACY = """\
# Candidate profile (hand-edited; keep this comment)
name = "Dana"

[experience]
years = 7 # total
target_roles = ["Backend Engineer", "Platform Engineer"]

[psych_traits]
adhd = true
stress_sensitivity = true
overwhelmed_by = [
  "open-plan offices",
  "live coding",
]
triggers = ["noise"]

[personality]
stress_tolerance = "low"
style = "calm"   # kept

[psych_traits.extra]
diagnoses = ["x"]

[skill_levels]
python = 5
"""

EXPECTED = """\
# Candidate profile (hand-edited; keep this comment)
name = "Dana"

[experience]
years = 7 # total
target_roles = ["Backend Engineer", "Platform Engineer"]

[personality]
style = "calm"   # kept

[skill_levels]
python = 5
"""

CLEAN = '# no traits here\nname = "Lee"\n\n[experience]\nyears = 3\n'


def _write(path: Path, text: str, mode: int = 0o600) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(mode)
    return path


def test_trait_lines_are_removed_and_the_rest_kept_byte_for_byte(
    tmp_path: Path,
) -> None:
    target = _write(tmp_path / "config" / "candidate_profile.toml", LEGACY)
    report = disk_strip.strip_trait_sections_on_disk(tmp_path)
    assert report == disk_strip.StripReport(scanned=1, rewritten=1, failed=0)
    assert target.read_text(encoding="utf-8") == EXPECTED
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    # The result is exactly what the shared sanitiser keeps.
    assert tomllib.loads(EXPECTED) == strip_excluded_profile_traits(
        tomllib.loads(LEGACY)
    )
    # No temporary file is left behind.
    assert sorted(p.name for p in target.parent.iterdir()) == ["candidate_profile.toml"]


def test_every_profile_store_location_is_scanned(tmp_path: Path) -> None:
    uid = "00000000-0000-4000-8000-0000000000aa"
    files = [
        _write(tmp_path / "config" / "candidate_profile.bak.toml", LEGACY),
        _write(tmp_path / "config" / "profiles" / "dana-example-com.toml", LEGACY),
        _write(tmp_path / "users" / uid / "config" / "candidate_profile.toml", LEGACY),
        _write(
            tmp_path / "users" / uid / "config" / "candidate_profile.bak.toml", LEGACY
        ),
    ]
    report = disk_strip.strip_trait_sections_on_disk(tmp_path)
    assert report.rewritten == len(files)
    for path in files:
        assert path.read_text(encoding="utf-8") == EXPECTED


def test_clean_files_are_not_touched_and_a_second_run_is_a_no_op(
    tmp_path: Path,
) -> None:
    clean = _write(tmp_path / "config" / "profiles" / "lee.toml", CLEAN)
    legacy = _write(tmp_path / "config" / "candidate_profile.toml", LEGACY)
    os.utime(clean, (1_000_000_000, 1_000_000_000))
    first = disk_strip.strip_trait_sections_on_disk(tmp_path)
    assert (first.scanned, first.rewritten) == (2, 1)
    assert clean.read_text(encoding="utf-8") == CLEAN
    assert clean.stat().st_mtime == 1_000_000_000
    os.utime(legacy, (1_000_000_000, 1_000_000_000))
    second = disk_strip.strip_trait_sections_on_disk(tmp_path)
    assert (second.scanned, second.rewritten, second.failed) == (2, 0, 0)
    assert legacy.stat().st_mtime == 1_000_000_000


def test_lifted_languages_fall_back_to_the_shared_sanitiser(tmp_path: Path) -> None:
    text = 'name = "Ana"\n\n[psych_traits]\nlanguages = ["en", "he"]\nadhd = true\n'
    target = _write(tmp_path / "config" / "candidate_profile.toml", text)
    disk_strip.strip_trait_sections_on_disk(tmp_path)
    data = tomllib.loads(target.read_text(encoding="utf-8"))
    assert data == {"name": "Ana", "languages": ["en", "he"]}


def test_top_level_trait_keys_and_dotted_keys_are_removed(tmp_path: Path) -> None:
    text = 'adhd = true\nname = "Ari"\npsych_traits.triggers = ["x"]\n'
    target = _write(tmp_path / "config" / "candidate_profile.toml", text)
    disk_strip.strip_trait_sections_on_disk(tmp_path)
    assert target.read_text(encoding="utf-8") == 'name = "Ari"\n'


def test_invalid_toml_still_loses_its_trait_lines(tmp_path: Path) -> None:
    text = "[psych_traits]\nadhd = true\n[broken\n"
    target = _write(tmp_path / "config" / "candidate_profile.toml", text)
    report = disk_strip.strip_trait_sections_on_disk(tmp_path)
    assert report.rewritten == 1
    assert "adhd" not in target.read_text(encoding="utf-8")
    assert "psych_traits" not in target.read_text(encoding="utf-8")


def test_symlinks_are_not_followed(tmp_path: Path) -> None:
    outside = _write(tmp_path / "outside.toml", LEGACY)
    link = tmp_path / "config" / "candidate_profile.toml"
    link.parent.mkdir(parents=True)
    link.symlink_to(outside)
    report = disk_strip.strip_trait_sections_on_disk(tmp_path)
    assert report.scanned == 0
    assert outside.read_text(encoding="utf-8") == LEGACY


def test_logs_carry_counts_only(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    uid = "00000000-0000-4000-8000-0000000000bb"
    _write(tmp_path / "users" / uid / "config" / "candidate_profile.toml", LEGACY)
    with caplog.at_level(logging.DEBUG, logger=disk_strip.__name__):
        disk_strip.strip_trait_sections_on_disk(tmp_path)
    text = " ".join(record.getMessage() for record in caplog.records)
    assert "rewritten=1" in text
    for leaked in ("adhd", "psych_traits", "Dana", uid, str(tmp_path)):
        assert leaked not in text


def test_a_failed_write_is_counted_and_the_file_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = _write(tmp_path / "config" / "candidate_profile.toml", LEGACY)

    def _boom(*_args: Any, **_kwargs: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(disk_strip.Path, "replace", _boom)
    report = disk_strip.strip_trait_sections_on_disk(tmp_path)
    assert (report.rewritten, report.failed) == (0, 1)
    assert target.read_text(encoding="utf-8") == LEGACY
    assert sorted(p.name for p in target.parent.iterdir()) == ["candidate_profile.toml"]


@pytest.mark.asyncio
async def test_api_startup_runs_the_strip(monkeypatch: pytest.MonkeyPatch) -> None:
    import api.main as main_mod

    calls: list[Any] = []

    def _strip(root: Path | None = None) -> disk_strip.StripReport:
        calls.append(root)
        return disk_strip.StripReport()

    async def _no_probe(*_args: Any) -> None:
        return None

    monkeypatch.setattr(disk_strip, "strip_trait_sections_on_disk", _strip)
    monkeypatch.setattr(main_mod, "_run_resend_boot_probe", _no_probe)
    monkeypatch.setattr(main_mod.supervisor, "is_enabled", lambda: False)
    app = main_mod.create_app()
    async with app.router.lifespan_context(app):
        pass
    assert calls == [None]
