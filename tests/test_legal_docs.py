"""Local-first legal drafts: required honest clauses, no overclaim, renderer-safe.

The documents at ``docs/legal/{privacy,terms}.md`` are rendered by the
minimal markdown reader in ``web/components/legal.tsx`` (one ``#`` title,
``##``/``###`` sections, ``-`` lists, paragraphs). These tests prove the
reviewed local-first concepts are present, the verified operator facts
match the public legal repository, and the text stays within what the
renderer and the code can honestly support.
"""

from __future__ import annotations

import re
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
LEGAL = PROJECT_ROOT / "docs" / "legal"


def _read(name: str) -> str:
    return (LEGAL / name).read_text(encoding="utf-8")


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text.lower()).strip()


# --- Renderer contract -----------------------------------------------------


def test_legal_docs_use_only_renderer_supported_markdown() -> None:
    for name in ("privacy.md", "terms.md"):
        text = _read(name)
        lines = text.splitlines()
        titles = [line for line in lines if line.startswith("# ")]
        assert len(titles) == 1, (name, titles)
        for line in lines:
            stripped = line.strip()
            if not stripped:
                continue
            assert not stripped.startswith(("> ", ">", "```", "    ", "\t")), (name, line)
            assert not re.match(r"^\d+\.\s", stripped), (name, line)
            assert not re.search(r"\[.+\]\(.+\)", stripped), (name, line)
            assert not re.match(r"^#{4,}\s", stripped), (name, line)


# --- Privacy: local-first concepts ------------------------------------------


def test_privacy_states_no_central_collection_and_local_control() -> None:
    text = _norm(_read("privacy.md"))
    assert "does not operate a central service" in text
    assert "local database on the machine you run it on" in text
    assert "export" in text
    assert "delete" in text


def test_privacy_own_key_goes_direct_to_provider() -> None:
    text = _read("privacy.md")
    assert "own_key" in text
    assert "reach that provider directly" in text
    assert "does not pool, resell, or proxy keys" in text


def test_privacy_local_and_none_make_no_external_ai_call() -> None:
    text = _read("privacy.md")
    assert "`local` (on-device)" in text
    assert "`none`" in text
    assert "No external AI provider is called" in text
    assert "No external AI call is made" in text


def test_privacy_public_sources_off_by_default() -> None:
    text = _norm(_read("privacy.md"))
    assert "public job sources are off by default" in text


def test_privacy_remote_operator_is_responsible_for_users() -> None:
    text = _norm(_read("privacy.md"))
    assert "if you host hireex for other people" in text
    assert "you are responsible for those users" in text


# --- Terms: liability + governing law ----------------------------------------


def test_terms_preserve_unwaivable_statutory_rights() -> None:
    text = _norm(_read("terms.md"))
    assert "nothing in these terms excludes or limits" in text
    assert "statutory right or liability that cannot be waived" in text
    assert "mandatory consumer-protection" in text


def test_terms_israel_haifa_with_consumer_carveout() -> None:
    text = _norm(_read("terms.md"))
    assert "governed by the laws of the state of israel" in text
    assert "competent courts in haifa, israel" in text
    assert "unwaivable right" in text
    assert "local courts" in text


def test_terms_no_zero_liability_overclaim() -> None:
    text = _read("terms.md")
    assert "not liable for any loss" not in text
    assert "not liable for any loss arising" not in text
    assert not re.search(
        r"not liable for (any|all|every)\b(?![^.]*limited)", text, re.I
    )


def test_terms_operator_responsible_for_users() -> None:
    text = _norm(_read("terms.md"))
    assert "you are responsible for how that instance is operated" in text


# --- Verified operator facts (public legal repository) ------------------------


def test_legal_docs_carry_verified_operator_identity() -> None:
    for name in ("privacy.md", "terms.md"):
        text = _read(name)
        assert "Alex Chernysh, an individual in Haifa, Israel" in text, name
        assert "unincorporated studio name" in text, name
        assert "not a registered company or limited-liability entity" in text, name
        assert "hey@sipyourdrink.ltd" in text, name


def test_privacy_rights_section11_30d_gdpr_and_complaint_authority() -> None:
    text = _norm(_read("privacy.md"))
    assert "section 11" in text
    assert "privacy protection law, 5741-1981" in text
    assert "gdpr" in text
    assert "30 days" in text
    assert "privacy protection authority" in text
    assert "eu/eea or uk data-protection authority" in text


def test_legal_docs_are_not_legal_advice() -> None:
    for name in ("privacy.md", "terms.md"):
        assert "not legal advice" in _norm(_read(name)), name


def test_legal_docs_do_not_invent_contact() -> None:
    for name in ("privacy.md", "terms.md"):
        contacts = sorted(
            {
                match.rstrip(".")
                for match in re.findall(r"[\w.+-]+@[\w.-]+", _read(name))
            }
        )
        assert contacts == ["hey@sipyourdrink.ltd"], (name, contacts)


# --- Namespace rename ---------------------------------------------------------


def test_install_namespace_is_hireex_not_hireex_oss() -> None:
    installer = (PROJECT_ROOT / "install.sh").read_text(encoding="utf-8")
    workflow = (
        PROJECT_ROOT / ".github" / "workflows" / "release.yml"
    ).read_text(encoding="utf-8")
    setup_doc = (PROJECT_ROOT / "docs" / "agent-setup.md").read_text(encoding="utf-8")
    skill = (PROJECT_ROOT / "skills" / "hireex-setup" / "SKILL.md").read_text(
        encoding="utf-8"
    )
    assert "ghcr.io/sipyourdrink-ltd/hireex" in installer
    assert "ghcr.io/sipyourdrink-ltd/hireex-oss" not in installer
    assert "ghcr.io/sipyourdrink-ltd/hireex" in workflow
    assert "ghcr.io/sipyourdrink-ltd/hireex-oss" not in workflow
    for text in (setup_doc, skill):
        assert "github.com/sipyourdrink-ltd/hireex" in text
        assert "sipyourdrink-ltd/hireex-oss" not in text


def test_license_stays_apache_20() -> None:
    license_text = (PROJECT_ROOT / "LICENSE").read_text(encoding="utf-8")
    assert "Apache License" in license_text
    assert "Version 2.0, January 2004" in license_text
