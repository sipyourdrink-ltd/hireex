"""Unit tests for :mod:`core.scoring_prompts.resolver` (T-506).

The resolver is the back-compat linchpin for the onboarding wizard:
any scoring call with no archetype and no overrides MUST return the
legacy ``prompts/filter_job.md`` verbatim so the author's existing
setup is unaffected. ``test_legacy_verbatim`` is the golden test the
ticket asks for.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from core.scoring_prompts import (
    ARCHETYPES,
    build_scoring_prompt,
    load_user_overrides,
    overrides_hash,
    resolver as resolver_mod,
)


@pytest.fixture
def repo_prompts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Redirect the resolver's prompt dir to a scratch tmp_path layout.

    Mirrors the on-disk shape the resolver expects so each test can
    seed exactly the files it cares about.
    """
    prompts_dir = tmp_path / "prompts"
    arche_dir = prompts_dir / "archetypes"
    user_dir = prompts_dir / "user"
    arche_dir.mkdir(parents=True)
    user_dir.mkdir(parents=True)

    monkeypatch.setattr(resolver_mod, "_PROMPTS_DIR", prompts_dir)
    monkeypatch.setattr(
        resolver_mod,
        "_FILTER_BASE",
        prompts_dir / "filter_job_base.md",
    )
    monkeypatch.setattr(
        resolver_mod,
        "_LEGACY_FILTER_JOB",
        prompts_dir / "filter_job.md",
    )
    monkeypatch.setattr(
        resolver_mod,
        "_FILTER_EXAMPLE",
        prompts_dir / "filter_job.example.md",
    )
    monkeypatch.setattr(
        resolver_mod,
        "_USER_OVERRIDES",
        user_dir / "overrides.md",
    )
    return prompts_dir


def test_legacy_verbatim(repo_prompts: Path) -> None:
    """None + None → legacy filter_job.md returned byte-identical.

    This is the golden-test the ticket calls out — with no archetype
    and no overrides, the prompt must be the legacy file unchanged.
    """
    legacy = "LEGACY prompt body\nwith multiple lines\n"
    (repo_prompts / "filter_job.md").write_text(legacy, encoding="utf-8")
    (repo_prompts / "filter_job_base.md").write_text(
        "NEW base prompt — should NOT be returned\n",
        encoding="utf-8",
    )

    result = build_scoring_prompt(archetype=None, user_overrides=None)
    assert result == legacy


def test_legacy_verbatim_when_overrides_blank(repo_prompts: Path) -> None:
    """Whitespace-only overrides collapse to the legacy path too."""
    legacy = "LEGACY prompt body\n"
    (repo_prompts / "filter_job.md").write_text(legacy, encoding="utf-8")
    assert build_scoring_prompt(None, "   \n\n  ") == legacy


def test_falls_back_to_base_when_legacy_missing(repo_prompts: Path) -> None:
    """Fresh install (no filter_job.md) still returns a valid prompt."""
    (repo_prompts / "filter_job_base.md").write_text(
        "BASE prompt from shipped file\n",
        encoding="utf-8",
    )
    result = build_scoring_prompt(None, None)
    assert "BASE prompt from shipped file" in result


def test_archetype_appended_with_header(repo_prompts: Path) -> None:
    """Archetype layer adds a '## Archetype focus' section."""
    (repo_prompts / "filter_job_base.md").write_text("BASE\n", encoding="utf-8")
    (repo_prompts / "archetypes" / "backend.md").write_text(
        "Archetype content",
        encoding="utf-8",
    )
    result = build_scoring_prompt("backend", None)
    assert result.startswith("BASE")
    assert "## Archetype focus" in result
    assert "Archetype content" in result
    # Order: base, then archetype, nothing else.
    assert result.count("## ") == 1


def test_overrides_appended_with_header(repo_prompts: Path) -> None:
    """User overrides layer adds a '## User overrides' section."""
    (repo_prompts / "filter_job_base.md").write_text("BASE\n", encoding="utf-8")
    result = build_scoring_prompt(None, "MY RULES")
    assert result.startswith("BASE")
    assert "## User overrides" in result
    assert "MY RULES" in result


def test_all_three_layers(repo_prompts: Path) -> None:
    """All three layers appear in order with their headers."""
    (repo_prompts / "filter_job_base.md").write_text("BASE\n", encoding="utf-8")
    (repo_prompts / "archetypes" / "ai_engineer.md").write_text(
        "AI stuff",
        encoding="utf-8",
    )
    result = build_scoring_prompt("ai_engineer", "override\nlines")
    i_base = result.index("BASE")
    i_arch = result.index("## Archetype focus")
    i_over = result.index("## User overrides")
    assert i_base < i_arch < i_over


def test_unknown_archetype_degrades_to_none(repo_prompts: Path) -> None:
    """Unknown archetypes do not raise; they collapse to the legacy path."""
    legacy = "LEGACY\n"
    (repo_prompts / "filter_job.md").write_text(legacy, encoding="utf-8")
    result = build_scoring_prompt("not_a_real_archetype", None)
    assert result == legacy


def test_missing_archetype_file_skipped(repo_prompts: Path) -> None:
    """A valid slug whose file is missing logs but does not fail."""
    (repo_prompts / "filter_job_base.md").write_text("BASE\n", encoding="utf-8")
    # archetypes/devops.md is intentionally NOT written.
    result = build_scoring_prompt("devops", None)
    assert "BASE" in result
    assert "## Archetype focus" not in result


def test_load_user_overrides_absent(repo_prompts: Path) -> None:
    """Absent overrides file → empty string."""
    assert load_user_overrides() == ""


def test_load_user_overrides_present(repo_prompts: Path) -> None:
    """Present overrides file → exact content."""
    (repo_prompts / "user" / "overrides.md").write_text(
        "ok\n",
        encoding="utf-8",
    )
    assert load_user_overrides() == "ok\n"


def test_overrides_hash_stable() -> None:
    """Hash is deterministic and treats blank/None as 'none'."""
    assert overrides_hash(None) == "none"
    assert overrides_hash("") == "none"
    assert overrides_hash("  \n ") == "none"
    h1 = overrides_hash("abc")
    h2 = overrides_hash("abc")
    h3 = overrides_hash("def")
    assert h1 == h2
    assert h1 != h3
    assert len(h1) == 16


def test_all_shipped_archetypes_resolve() -> None:
    """Each shipped archetype file actually exists and resolves."""
    # Hit the real repo prompts dir (no monkeypatch) to verify the
    # archetype files committed to T-506 are all present.
    repo_root = Path(__file__).resolve().parents[2]
    for slug in ARCHETYPES:
        path = repo_root / "prompts" / "archetypes" / f"{slug}.md"
        assert path.exists(), f"missing archetype file: {path}"
        assert path.read_text(encoding="utf-8").strip(), f"empty archetype file: {path}"
