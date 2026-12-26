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

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
LEGAL = PROJECT_ROOT / "docs" / "legal"


def _read(name: str) -> str:
    return (LEGAL / name).read_text(encoding="utf-8")


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text.lower()).strip()


# --- Renderer contract -----------------------------------------------------


def test_legal_docs_use_only_renderer_supported_markdown() -> None:
    for name in ("privacy.md", "terms.md", "demo.md"):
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
    assert "`local`:" in text
    assert "loopback or private-network address" in text
    assert "another machine on your network" in text
    assert "`apple_local`:" in text
    assert "Mac companion" in text
    assert "does not fall back to a cloud provider" in text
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


def test_privacy_rights_section11_gdpr_and_complaint_authority() -> None:
    text = _norm(_read("privacy.md"))
    assert "section 11" in text
    assert "privacy protection law, 5741-1981" in text
    assert "gdpr" in text
    assert "giving personal data is voluntary" in text
    assert "purposes" in text
    assert "recipients" in text
    assert "access, correction or deletion" in text
    assert "you will get a reply within 30 days" in text
    assert "it removes old records by itself" in text
    assert "legal review" not in text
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


# --- Source repository and reviewed image namespace ---------------------------


def test_source_repo_and_reviewed_image_namespace_are_distinct() -> None:
    installer = (PROJECT_ROOT / "install.sh").read_text(encoding="utf-8")
    workflow = (
        PROJECT_ROOT / ".github" / "workflows" / "release.yml"
    ).read_text(encoding="utf-8")
    setup_doc = (PROJECT_ROOT / "docs" / "agent-setup.md").read_text(encoding="utf-8")
    skill = (PROJECT_ROOT / "skills" / "hireex-setup" / "SKILL.md").read_text(
        encoding="utf-8"
    )
    image = "ghcr.io/sipyourdrink-ltd/hireex-oss"
    assert "IMAGE=${HIREEX_IMAGE:-" + image + "}" in installer
    assert "tags: " + image + ":${{ github.event.release.tag_name }}" in workflow
    for text in (setup_doc, skill):
        assert "github.com/sipyourdrink-ltd/hireex" in text
        assert "sipyourdrink-ltd/hireex-oss" not in text


LICENSE_ID = "LicenseRef-Hireex-JSL-1.0"


def test_license_is_hireex_job_seeker_license() -> None:
    license_text = (PROJECT_ROOT / "LICENSE").read_text(encoding="utf-8")
    assert license_text.startswith("# Hireex Job Seeker License\n")
    assert "Version 1.0" in license_text
    assert "Apache License" not in license_text
    for heading in (
        "## 7. Permitted Purposes",
        "## 8. No Monetization",
        "## 9. Free Service Conditions",
        "## 10. Plugins",
    ):
        assert heading in license_text, heading


def test_license_identifier_is_consistent_in_metadata() -> None:
    pyproject = (PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    plugin = (PROJECT_ROOT / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8")
    assert f'license = "{LICENSE_ID}"' in pyproject
    assert f'"license": "{LICENSE_ID}"' in plugin


def test_readme_and_hero_state_the_license() -> None:
    readme = (PROJECT_ROOT / "README.md").read_text(encoding="utf-8")
    hero = (PROJECT_ROOT / "docs" / "assets" / "hero.svg").read_text(encoding="utf-8")
    top = readme.split("\n## ", 1)[0]
    assert "[Hireex Job Seeker License 1.0](LICENSE)" in top
    assert "free for job seekers and not sold, with custom terms" in top
    assert "Source-available, not open source." in top
    for path, text in (("README.md", readme), ("docs/assets/hero.svg", hero)):
        assert "apache" not in text.lower(), path
    assert "FREE FOR JOB SEEKERS · SOURCE-AVAILABLE" in hero
    for text in (readme, hero):
        assert "non-profit" not in text.lower()
    assert "open source" not in _norm(hero).replace("-", " ")


def test_terms_and_page_metadata_do_not_claim_open_source() -> None:
    for path in ("docs/legal/terms.md", "web/src/app/layout.tsx"):
        text = _norm((PROJECT_ROOT / path).read_text(encoding="utf-8")).replace("-", " ")
        assert "open source" not in text, path


# --- Scope of the claims ------------------------------------------------------


def test_privacy_scopes_the_analytics_claim_to_local_installs() -> None:
    text = _norm(_read("privacy.md"))
    assert "no analytics, tracking, or account system operated by the project" not in text
    assert "hireex.ai" in text and "cookieless" in text
    assert "demo.hireex.ai" in text and "one hour" in text
    assert "https://demo.hireex.ai/legal/demo" not in text
    assert "former cookieless page counter" in text


def test_terms_keep_the_release_licence_and_forum_scope() -> None:
    terms = _norm(_read("terms.md"))
    assert "claims against the licensor" in terms
    assert "each release stays under the licence version it shipped with" in terms
    assert "continued use after a change" not in terms


def test_privacy_covers_contact_details_inside_postings() -> None:
    text = _read("privacy.md")
    assert "recruiter" in text
    assert "https://hireex.ai/employers/" in text


def test_operator_of_another_installation_is_not_the_maintainer() -> None:
    for name in ("privacy.md", "terms.md"):
        assert "about this installation" in _norm(_read(name)), name


def test_demo_notice_states_what_the_hosted_demo_handles() -> None:
    text = _norm(_read("demo.md"))
    for phrase in (
        "demo.hireex.ai",
        "fictional",
        "one hour",
        "cloudflare",
        "ip address",
        "cv",
        "ai model",
        "voluntary",
        "alex chernysh, an individual in haifa, israel",
        "hey@sipyourdrink.ltd",
    ):
        assert phrase in text, phrase
    assert "todo" not in text
    assert "30 days" not in text
    assert "0.7 server can accept notes" in text
    assert "0.8 server blocks these changes" in text
    assert "access logging turned off" in text


@pytest.mark.parametrize("path", ["README.md", "docs/agent-setup.md"])
def test_recommendation_carries_an_independence_disclosure(path: str) -> None:
    text = (PROJECT_ROOT / path).read_text(encoding="utf-8")
    start = text.index("We recommend Claude Code")
    nearby = _norm(text[start : start + 900])
    assert "hireex is independent" in nearby
    assert "not affiliated with or endorsed by anthropic, openai, job boards or employers" in nearby
    assert "is not paid for this recommendation" in nearby
    assert "assistant-compatibility.md" in nearby
    assert "ai turned off" in nearby
