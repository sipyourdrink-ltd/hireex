"""Unit tests for :mod:`core.settings.personalization` (T-508).

Covers every permutation the pill + strip rely on: personalized / stub /
missing per file, and the aggregate ``default`` / ``partial`` /
``personalized`` summary rule.
"""

from __future__ import annotations

import itertools
from pathlib import Path

import pytest

from core.settings.personalization import (
    FILE_KEYS,
    FileStatusLiteral,
    build_response,
    classify_files,
    role_headline,
    summarise,
)

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


# Mapping of each file key to its (live, example) relative paths inside
# the scratch repo tree. Keeps the fixture setup compact below.
_PATHS: dict[str, tuple[str, str]] = {
    "candidate_profile": (
        "config/candidate_profile.toml",
        "config/candidate_profile.example.toml",
    ),
    "score_prompt": (
        "prompts/score_job.md",
        "prompts/score_job.example.md",
    ),
    "filter_prompt": (
        "prompts/filter_job.md",
        "prompts/filter_job.example.md",
    ),
    "search_queries": (
        "config/search_queries.toml",
        "config/search_queries.example.toml",
    ),
    "ats_companies": (
        "config/ats_companies.toml",
        "config/ats_companies.example.toml",
    ),
}


def _build_repo(
    tmp_path: Path,
    spec: dict[str, FileStatusLiteral],
) -> Path:
    """Build a scratch repo with the per-file statuses in ``spec``."""
    repo = tmp_path / "repo"
    (repo / "config").mkdir(parents=True)
    (repo / "prompts").mkdir(parents=True)
    example_body = "EXAMPLE CONTENT - <placeholder>\n"
    personalized_body = "TOTALLY TUNED CONTENT FOR THE USER\n"
    for key, status in spec.items():
        live_rel, example_rel = _PATHS[key]
        (repo / example_rel).write_text(example_body, encoding="utf-8")
        live_path = repo / live_rel
        if status == "missing":
            continue
        if status == "stub":
            live_path.write_text(example_body, encoding="utf-8")
            continue
        # personalized
        live_path.write_text(personalized_body, encoding="utf-8")
    return repo


# ---------------------------------------------------------------------------
# classify_files
# ---------------------------------------------------------------------------


def test_classify_all_personalized(tmp_path: Path) -> None:
    """Every live file differs from the example → all personalized."""
    repo = _build_repo(
        tmp_path,
        dict.fromkeys(FILE_KEYS, "personalized"),
    )
    files = classify_files(repo)
    statuses = {f.key: f.status for f in files}
    assert all(s == "personalized" for s in statuses.values())
    assert [f.key for f in files] == list(FILE_KEYS)


def test_classify_all_missing(tmp_path: Path) -> None:
    """Empty repo → every file is ``missing`` (size=0, mtime=None)."""
    repo = _build_repo(
        tmp_path,
        dict.fromkeys(FILE_KEYS, "missing"),
    )
    files = classify_files(repo)
    for f in files:
        assert f.status == "missing"
        assert f.size == 0
        assert f.last_modified is None


def test_classify_all_stub(tmp_path: Path) -> None:
    """Live files byte-identical to example → all stub."""
    repo = _build_repo(tmp_path, dict.fromkeys(FILE_KEYS, "stub"))
    files = classify_files(repo)
    assert all(f.status == "stub" for f in files)


def test_classify_empty_file_is_stub(tmp_path: Path) -> None:
    """A zero-byte live file is a stub even if the example is non-empty."""
    repo = _build_repo(tmp_path, dict.fromkeys(FILE_KEYS, "personalized"))
    (repo / "config" / "candidate_profile.toml").write_text(
        "",
        encoding="utf-8",
    )
    files = {f.key: f for f in classify_files(repo)}
    assert files["candidate_profile"].status == "stub"
    assert files["candidate_profile"].size == 0


def test_classify_missing_example_logs_and_returns_personalized(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """When the shipped example is missing we best-effort mark personalized."""
    repo = _build_repo(tmp_path, dict.fromkeys(FILE_KEYS, "personalized"))
    # Remove the example for one file.
    (repo / "config" / "candidate_profile.example.toml").unlink()
    with caplog.at_level("WARNING"):
        files = {f.key: f.status for f in classify_files(repo)}
    assert files["candidate_profile"] == "personalized"
    assert any(
        "personalization_example_missing" in rec.message for rec in caplog.records
    )


# ---------------------------------------------------------------------------
# summarise: exercise every combination of the five statuses
# ---------------------------------------------------------------------------


def test_summarise_all_personalized() -> None:
    files = _stub_files(dict.fromkeys(FILE_KEYS, "personalized"))
    assert summarise(files).status == "personalized"
    assert summarise(files).personalized_count == len(FILE_KEYS)


def test_summarise_all_stub() -> None:
    files = _stub_files(dict.fromkeys(FILE_KEYS, "stub"))
    assert summarise(files).status == "default"
    assert summarise(files).personalized_count == 0


def test_summarise_all_missing() -> None:
    files = _stub_files(dict.fromkeys(FILE_KEYS, "missing"))
    assert summarise(files).status == "default"


def test_summarise_mixed_stub_and_missing_is_default() -> None:
    """Mix of stub and missing still counts as the clean/default install."""
    layout: dict[str, FileStatusLiteral] = {
        "candidate_profile": "missing",
        "score_prompt": "stub",
        "filter_prompt": "missing",
        "search_queries": "stub",
        "ats_companies": "stub",
    }
    files = _stub_files(layout)
    assert summarise(files).status == "default"


def test_summarise_any_personalized_is_partial() -> None:
    """A single personalized file flips the summary out of ``default``."""
    layout: dict[str, FileStatusLiteral] = dict.fromkeys(FILE_KEYS, "stub")
    layout["candidate_profile"] = "personalized"
    files = _stub_files(layout)
    assert summarise(files).status == "partial"


@pytest.mark.parametrize(
    "combo",
    list(
        itertools.product(
            ("personalized", "stub", "missing"),
            repeat=len(FILE_KEYS),
        )
    ),
)
def test_summarise_every_combination(
    combo: tuple[FileStatusLiteral, ...],
) -> None:
    """Every 3^5 combination resolves to one of {default, partial, personalized}."""
    layout = dict(zip(FILE_KEYS, combo, strict=False))
    files = _stub_files(layout)
    expected: str
    personalized = sum(1 for s in combo if s == "personalized")
    if personalized == 0:
        expected = "default"
    elif personalized == len(combo):
        expected = "personalized"
    else:
        expected = "partial"
    assert summarise(files).status == expected


# ---------------------------------------------------------------------------
# role_headline
# ---------------------------------------------------------------------------


def test_role_headline_valid_profile(tmp_path: Path) -> None:
    """Personalized profile with role_titles + seniority produces the label."""
    repo = _build_repo(tmp_path, dict.fromkeys(FILE_KEYS, "stub"))
    # Overwrite candidate profile with a parseable TOML.
    (repo / "config" / "candidate_profile.toml").write_text(
        "[candidateProfile]\n"
        'role_titles = ["Applied AI Systems", "FDE"]\n'
        'seniority = "Staff"\n',
        encoding="utf-8",
    )
    files = classify_files(repo)
    assert role_headline(files) == "Applied AI Systems · Staff"


def test_role_headline_falls_back_to_target_roles(tmp_path: Path) -> None:
    """The existing schema uses ``target_roles`` — the helper reads it."""
    repo = _build_repo(tmp_path, dict.fromkeys(FILE_KEYS, "stub"))
    (repo / "config" / "candidate_profile.toml").write_text(
        '[candidateProfile]\ntarget_roles = ["Forward Deployed Engineer"]\n',
        encoding="utf-8",
    )
    files = classify_files(repo)
    assert role_headline(files) == "Forward Deployed Engineer"


def test_role_headline_missing_profile(tmp_path: Path) -> None:
    """No personalized profile → ``"—"``."""
    repo = _build_repo(tmp_path, dict.fromkeys(FILE_KEYS, "stub"))
    files = classify_files(repo)
    assert role_headline(files) == "—"


def test_role_headline_malformed_profile_logs_and_returns_dash(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Parse error surfaces a warning and returns ``"—"``, never raises."""
    repo = _build_repo(tmp_path, dict.fromkeys(FILE_KEYS, "stub"))
    (repo / "config" / "candidate_profile.toml").write_text(
        "this is\nnot = valid toml =\n",
        encoding="utf-8",
    )
    files = classify_files(repo)
    with caplog.at_level("WARNING"):
        result = role_headline(files)
    assert result == "—"
    assert any("role_headline_parse_failed" in rec.message for rec in caplog.records)


def test_role_headline_empty_titles_returns_dash(tmp_path: Path) -> None:
    """Profile with empty role_titles array returns the em-dash sentinel."""
    repo = _build_repo(tmp_path, dict.fromkeys(FILE_KEYS, "stub"))
    (repo / "config" / "candidate_profile.toml").write_text(
        "[candidateProfile]\nrole_titles = []\n",
        encoding="utf-8",
    )
    files = classify_files(repo)
    assert role_headline(files) == "—"


# ---------------------------------------------------------------------------
# build_response
# ---------------------------------------------------------------------------


def test_build_response_shape(tmp_path: Path) -> None:
    """Response bundles summary + files[] + role_headline + timestamps."""
    repo = _build_repo(
        tmp_path,
        dict.fromkeys(FILE_KEYS, "personalized"),
    )
    (repo / "config" / "candidate_profile.toml").write_text(
        '[candidateProfile]\nrole_titles = ["FDE"]\n',
        encoding="utf-8",
    )
    resp = build_response(repo)
    assert resp.summary.status == "personalized"
    assert len(resp.files) == len(FILE_KEYS)
    assert [f.key for f in resp.files] == list(FILE_KEYS)
    assert resp.role_headline == "FDE"
    assert resp.generated_at is not None


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _stub_files(
    spec: dict[str, FileStatusLiteral],
) -> list:  # type: ignore[type-arg]
    """Build a list of stub FileStatus objects without touching disk."""
    from datetime import UTC, datetime  # local import to keep module top clean

    from core.settings.personalization import FileStatus

    base = Path("/tmp/hireex-fake")
    return [
        FileStatus(
            key=key,  # type: ignore[arg-type]
            label=key.replace("_", " ").title(),
            path=base / f"{key}.live",
            example_path=base / f"{key}.example",
            status=status,
            size=1 if status == "personalized" else 0,
            example_size=1,
            last_modified=datetime.now(tz=UTC) if status != "missing" else None,
        )
        for key, status in spec.items()
    ]
