"""Source requests name the installed release and a contact page that exists."""

from __future__ import annotations

from importlib.metadata import version
from pathlib import Path

import pytest

from domain.sources import user_agent_for
from domain.sources.base import DEFAULT_CONTACT, source_contact

ROOT = Path(__file__).resolve().parents[1]


def test_the_default_identity_is_the_release_and_the_employer_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("HIREEX_CONTACT", raising=False)
    expected = f"Hireex/{version('hireex')} (+https://hireex.ai/employers/)"
    assert DEFAULT_CONTACT == "https://hireex.ai/employers/"
    assert user_agent_for(source_contact()) == expected
    # Compose passes an unset variable through as an empty string.
    monkeypatch.setenv("HIREEX_CONTACT", "")
    assert user_agent_for(source_contact()) == expected
    monkeypatch.setenv("HIREEX_CONTACT", "ops@example.org")
    assert user_agent_for(source_contact()).endswith(" (+ops@example.org)")


def test_no_shipped_module_keeps_a_placeholder_identity() -> None:
    for package in ("app", "domain", "mcp"):
        for path in (ROOT / package).rglob("*.py"):
            source = path.read_text(encoding="utf-8")
            assert "hireex.local\"" not in source and "Hireex/0.1" not in source, path
            assert '"HIREEX_CONTACT"' not in source or path.name == "base.py", path
