from __future__ import annotations

import hashlib
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from domain.sources import registry
from domain.sources.admission import ADMISSIONS, AdmissionError, load_verified


def test_bundled_source_matches_named_version_hash_and_provenance() -> None:
    admission = ADMISSIONS[0]
    source = Path(registry.__file__).parent / f"{admission.module}.py"
    assert admission.name == "jobicy"
    assert admission.version == "1.0.0"
    assert admission.sha256 == hashlib.sha256(source.read_bytes()).hexdigest()
    assert admission.provenance == "https://github.com/sipyourdrink-ltd/hireex"
    assert admission.adapter_license == "LicenseRef-Hireex-JSL-1.0"
    assert admission.data_terms.endswith("#fair-use")
    assert admission.capabilities
    admitted = registry.get_adapter(admission.name)
    assert admitted is not None and admitted.available and not admitted.enabled_by_default


def test_unknown_source_module_is_never_imported(tmp_path: Path, monkeypatch) -> None:
    (tmp_path / "unvetted.py").write_text("raise AssertionError('unvetted code executed')")
    monkeypatch.setattr(registry, "ADMISSIONS", ())
    monkeypatch.setattr(registry, "_PLUGIN_ROOT", tmp_path)
    monkeypatch.setattr(registry, "_discovered", False)
    before = registry._entries.copy()
    assert registry.list_adapters() == tuple(before.values())
    assert "domain.sources.unvetted" not in sys.modules


def test_failed_admission_never_executes_or_replaces_a_working_source(
    tmp_path: Path, monkeypatch
) -> None:
    marker = tmp_path / "executed"
    (tmp_path / "jobicy.py").write_text(f"open({str(marker)!r}, 'w').write('bad')")
    working = registry.get_adapter("jobicy")
    assert working is not None and working.available
    monkeypatch.setattr(registry, "_PLUGIN_ROOT", tmp_path)
    monkeypatch.setattr(registry, "_discovered", False)
    assert registry.get_adapter("jobicy") is working
    assert not marker.exists()


def test_initial_hash_failure_lists_unavailable_source_without_executing(
    tmp_path: Path, monkeypatch
) -> None:
    (tmp_path / "jobicy.py").write_text("raise AssertionError('must not execute')")
    entries = registry._entries.copy()
    entries.pop("jobicy", None)
    monkeypatch.setattr(registry, "_entries", entries)
    monkeypatch.setattr(registry, "_PLUGIN_ROOT", tmp_path)
    monkeypatch.setattr(registry, "_discovered", False)
    entry = registry.get_adapter("jobicy")
    assert entry is not None and not entry.available
    assert "integrity" in (entry.unavailable_reason or "")


def test_admission_rejects_path_input_and_symlink(tmp_path: Path) -> None:
    admission = ADMISSIONS[0]
    with pytest.raises(AdmissionError, match="invalid admitted module"):
        load_verified(replace(admission, module="../external"), tmp_path)
    original = tmp_path / "outside.py"
    original.write_text("pass")
    (tmp_path / "jobicy.py").symlink_to(original)
    with pytest.raises(AdmissionError, match="regular bundled file"):
        load_verified(admission, tmp_path)


def test_linkedin_is_explicitly_unavailable_without_a_read_contract() -> None:
    entry = registry.get_adapter("linkedin")
    assert entry is not None and not entry.available and not entry.enabled_by_default
    assert entry.factory is None
    assert "approved LinkedIn read API" in (entry.unavailable_reason or "")
