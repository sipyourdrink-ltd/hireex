"""Unit tests for core.filters.stoplists (ticket 321)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from core.filters.stoplists import Stoplists


def _write_settings(tmp_path: Path, *, titles: list[str], companies: list[str]) -> Path:
    settings_toml = tmp_path / "settings.toml"
    title_lines = ",\n  ".join(f'"{t}"' for t in titles)
    company_lines = ",\n  ".join(f'"{c}"' for c in companies)
    settings_toml.write_text(
        "[filters]\n"
        f"title_blacklist = [\n  {title_lines}\n]\n"
        f"company_blacklist = [\n  {company_lines}\n]\n",
        encoding="utf-8",
    )
    return settings_toml


def test_load_from_tmp_settings_populates_sets(tmp_path: Path) -> None:
    settings_p = _write_settings(
        tmp_path,
        titles=["QA Engineer", "Intern"],
        companies=["Acme Corp"],
    )
    reject_p = tmp_path / "rejected.json"

    sl = Stoplists.load(settings_path=settings_p, reject_path=reject_p)

    # Stored lowercased.
    assert "qa engineer" in sl.title_blacklist
    assert "intern" in sl.title_blacklist
    assert "acme corp" in sl.company_blacklist
    assert sl.rejected_ids == set()


def test_is_title_blacklisted_substring_match(tmp_path: Path) -> None:
    settings_p = _write_settings(
        tmp_path,
        titles=["qa engineer", "intern"],
        companies=[],
    )
    sl = Stoplists.load(
        settings_path=settings_p, reject_path=tmp_path / "rejected.json"
    )

    assert sl.is_title_blacklisted("Senior QA Engineer, EMEA")
    assert sl.is_title_blacklisted("Summer Intern - Backend")
    assert not sl.is_title_blacklisted("Staff Backend Engineer")
    # Empty title is not blacklisted.
    assert not sl.is_title_blacklisted("")


def test_is_title_blacklisted_word_boundary_no_false_positives(tmp_path: Path) -> None:
    """Bughunt-b regression: 'intern' substring must NOT match 'Internal
    Tools Engineer' / 'International Engineer'. These high-value infra
    roles were silently dropped before the word-boundary fix.
    """
    settings_p = _write_settings(
        tmp_path,
        titles=["qa engineer", "intern"],
        companies=[],
    )
    sl = Stoplists.load(
        settings_path=settings_p, reject_path=tmp_path / "rejected.json"
    )

    # These used to hit the 'intern' substring blacklist wrongly.
    assert not sl.is_title_blacklisted("Senior Internal Tools Engineer")
    assert not sl.is_title_blacklisted("Internal Developer Platform Engineer")
    assert not sl.is_title_blacklisted("International Engineer")
    assert not sl.is_title_blacklisted("Platform Engineer, Internal Tools")
    # But explicit intern titles still drop.
    assert sl.is_title_blacklisted("Intern - AI")
    assert sl.is_title_blacklisted("Software Engineer Intern")
    # QA-engineer multi-word phrase still matches with word boundary.
    assert sl.is_title_blacklisted("QA Engineer II")
    # ...but "QAEngineering Lead" (glued) does not.
    assert not sl.is_title_blacklisted("QAEngineering Lead")


def test_is_company_blacklisted_exact_normalized(tmp_path: Path) -> None:
    settings_p = _write_settings(
        tmp_path,
        titles=[],
        companies=["Acme Corp"],
    )
    sl = Stoplists.load(
        settings_path=settings_p, reject_path=tmp_path / "rejected.json"
    )

    # Case-insensitive + whitespace-trimmed exact match.
    assert sl.is_company_blacklisted("Acme Corp")
    assert sl.is_company_blacklisted("  acme corp  ")
    assert sl.is_company_blacklisted("ACME CORP")
    # Substring does NOT match (exact only).
    assert not sl.is_company_blacklisted("Acme Corporation")
    assert not sl.is_company_blacklisted("")
    assert not sl.is_company_blacklisted(None)  # type: ignore[arg-type]


def test_load_handles_missing_files(tmp_path: Path) -> None:
    sl = Stoplists.load(
        settings_path=tmp_path / "nope.toml",
        reject_path=tmp_path / "also_nope.json",
    )
    assert sl.title_blacklist == set()
    assert sl.company_blacklist == set()
    assert sl.rejected_ids == set()


def test_load_reads_existing_reject_file(tmp_path: Path) -> None:
    reject_p = tmp_path / "rejected.json"
    reject_p.write_text(json.dumps({"rejected": ["abc", "def"]}), encoding="utf-8")

    sl = Stoplists.load(settings_path=tmp_path / "missing.toml", reject_path=reject_p)
    assert sl.rejected_ids == {"abc", "def"}
    assert sl.is_in_reject_list("abc")
    assert not sl.is_in_reject_list("zzz")
    assert not sl.is_in_reject_list("")


def test_add_reject_writes_atomically(tmp_path: Path) -> None:
    reject_p = tmp_path / "rejected.json"
    sl = Stoplists.load(
        settings_path=tmp_path / "missing.toml",
        reject_path=reject_p,
    )

    sl.add_reject("hash-one")
    sl.add_reject("hash-two")
    sl.add_reject("hash-one")  # idempotent

    assert sl.rejected_ids == {"hash-one", "hash-two"}
    # File was written; content round-trips.
    payload = json.loads(reject_p.read_text(encoding="utf-8"))
    assert set(payload["rejected"]) == {"hash-one", "hash-two"}

    # A fresh load sees the same IDs.
    reloaded = Stoplists.load(
        settings_path=tmp_path / "missing.toml",
        reject_path=reject_p,
    )
    assert reloaded.rejected_ids == {"hash-one", "hash-two"}


def test_add_reject_ignores_empty_hash(tmp_path: Path) -> None:
    reject_p = tmp_path / "rejected.json"
    sl = Stoplists.load(
        settings_path=tmp_path / "missing.toml",
        reject_path=reject_p,
    )
    sl.add_reject("")
    assert sl.rejected_ids == set()
    assert not reject_p.exists()


def test_add_reject_no_temp_file_left_behind(tmp_path: Path) -> None:
    reject_p = tmp_path / "rejected.json"
    sl = Stoplists.load(
        settings_path=tmp_path / "missing.toml",
        reject_path=reject_p,
    )
    sl.add_reject("hash-xyz")

    leftovers = [
        p
        for p in tmp_path.iterdir()
        if p.name.startswith("rejected.json.") and p.suffix == ".tmp"
    ]
    assert leftovers == []


def test_malformed_reject_json_is_ignored(tmp_path: Path) -> None:
    reject_p = tmp_path / "rejected.json"
    reject_p.write_text("{ not valid json", encoding="utf-8")

    sl = Stoplists.load(
        settings_path=tmp_path / "missing.toml",
        reject_path=reject_p,
    )
    assert sl.rejected_ids == set()


if __name__ == "__main__":  # pragma: no cover
    pytest.main([__file__, "-x", "-q"])
