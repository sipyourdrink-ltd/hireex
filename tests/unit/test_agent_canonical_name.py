"""Unit tests for :mod:`core.agents.canonical_name`.

Binds the company-name derivation rules that commit a55473a's sibling
fix introduced after 278 companies landed in ``/agent/companies`` with
garbage display names ("Www", "Careers", "Ats", personal handles).

Pure-logic tests — no DB, no network. Each test documents one rule.
"""

from __future__ import annotations

from uuid import uuid4

from core.agents.canonical_name import (
    canonical_name_from_domain,
    canonical_name_from_signal,
    is_person_domain_like,
    is_rejected_domain,
)
from core.agents.models import AgentSignal

# --------------------------------------------------------------------------- #
# Factory — lightweight signal builder. We never touch the DB here; all
# tests run against in-memory ``AgentSignal`` instances.
# --------------------------------------------------------------------------- #


def _signal(
    *,
    url: str | None = None,
    raw_text: str = "",
    entity_mentions: list[dict] | None = None,
    metadata: dict | None = None,
    source_channel: str = "hn_who_hiring",
) -> AgentSignal:
    """Return an unsaved :class:`AgentSignal` with the given fields."""
    return AgentSignal(
        uuid=uuid4(),
        source_channel=source_channel,
        raw_text=raw_text,
        url=url,
        entity_mentions=entity_mentions or [],
        signal_strength=0.5,
        meta_=metadata or {},
    )


# --------------------------------------------------------------------------- #
# Domain stripping — www / careers / ats / app / join / about / hi.
# --------------------------------------------------------------------------- #


class TestDomainStripping:
    """Noise sub-domains must never leak into the canonical name."""

    def test_www_strips_to_sld(self) -> None:
        assert canonical_name_from_domain("www.temporal.io") == "Temporal"

    def test_careers_subdomain_strips(self) -> None:
        assert canonical_name_from_domain("careers.tether.io") == "Tether"

    def test_ats_subdomain_strips(self) -> None:
        assert canonical_name_from_domain("ats.rippling.com") == "Rippling"

    def test_app_subdomain_strips(self) -> None:
        assert canonical_name_from_domain("app.deel.com") == "Deel"

    def test_hi_subdomain_strips(self) -> None:
        assert canonical_name_from_domain("hi.telli.com") == "Telli"

    def test_join_subdomain_strips(self) -> None:
        # ``join.build`` — ``build`` is a legitimate TLD (new gTLD).
        # The stripper only peels noise when there is a label left
        # after the TLD slot; ``join.build`` has only two labels so it
        # stays. This test pins that semantics: we never strip when
        # the result would leave a bare TLD.
        # The fallback uses the raw sub-domain slug title-cased.
        assert canonical_name_from_domain("join.build") == "Join"

    def test_about_subdomain_with_camelcase_brand(self) -> None:
        assert canonical_name_from_domain("about.crazygames.com") == "CrazyGames"

    def test_hyphen_split_title_cases(self) -> None:
        # ``airspace-intelligence`` → "Airspace Intelligence"
        assert (
            canonical_name_from_domain("www.airspace-intelligence.com")
            == "Airspace Intelligence"
        )

    def test_bare_domain_no_noise(self) -> None:
        # No noise label to strip — the SLD is the canonical source.
        assert canonical_name_from_domain("rippling.com") == "Rippling"

    def test_url_with_scheme_and_path_still_works(self) -> None:
        assert (
            canonical_name_from_domain("https://www.temporal.io/careers") == "Temporal"
        )


# --------------------------------------------------------------------------- #
# ATS-host slug extraction.
# --------------------------------------------------------------------------- #


class TestATSHosts:
    """Known ATS tenants expose the real company in the sub-domain slug."""

    def test_teamtailor_strips_numeric_suffix(self) -> None:
        assert (
            canonical_name_from_domain(
                "testgorilla-1680540968.teamtailor.com",
            )
            == "TestGorilla"
        )

    def test_workable_slug_extracts_and_title_cases(self) -> None:
        assert canonical_name_from_domain("sumble-inc.workable.com") == "Sumble Inc"

    def test_greenhouse_slug(self) -> None:
        assert canonical_name_from_domain("acme-corp.greenhouse.io") == "Acme Corp"

    def test_lever_slug(self) -> None:
        assert canonical_name_from_domain("acmeco.lever.co") == "Acmeco"

    def test_ashbyhq_slug(self) -> None:
        assert canonical_name_from_domain("foobar.ashbyhq.com") == "Foobar"


# --------------------------------------------------------------------------- #
# Signal metadata preference — canonical_name_from_signal.
# --------------------------------------------------------------------------- #


class TestSignalMetadataPreference:
    """Adapter-supplied ``company_name`` wins over URL-derived names."""

    def test_metadata_company_name_wins_over_url(self) -> None:
        sig = _signal(
            url="https://www.temporal.io/careers",
            metadata={"company_name": "Temporal Technologies"},
        )
        assert canonical_name_from_signal(sig) == "Temporal Technologies"

    def test_metadata_organization_key_also_accepted(self) -> None:
        sig = _signal(
            url="https://ats.rippling.com/jobs",
            metadata={"organization": "Rippling People"},
        )
        assert canonical_name_from_signal(sig) == "Rippling People"

    def test_entity_mentions_company_name_preferred_over_url(self) -> None:
        sig = _signal(
            url="https://ats.rippling.com/jobs",
            entity_mentions=[
                {"kind": "company", "name": "Rippling", "domain": "rippling.com"},
            ],
        )
        assert canonical_name_from_signal(sig) == "Rippling"

    def test_falls_back_to_url_when_no_metadata(self) -> None:
        sig = _signal(url="https://careers.tether.io/apply")
        assert canonical_name_from_signal(sig) == "Tether"

    def test_falls_back_to_entity_domain_when_name_missing(self) -> None:
        sig = _signal(
            entity_mentions=[
                {"kind": "company", "domain": "www.airspace-intelligence.com"},
            ],
        )
        assert canonical_name_from_signal(sig) == "Airspace Intelligence"

    def test_returns_none_when_no_source(self) -> None:
        sig = _signal()
        assert canonical_name_from_signal(sig) is None


# --------------------------------------------------------------------------- #
# Person-name rejection.
# --------------------------------------------------------------------------- #


class TestPersonRejection:
    """``hani.benhabiles``-style personal handles are NOT company names."""

    def test_first_last_dotted_handle_is_person(self) -> None:
        assert is_person_domain_like("hani.benhabiles") is True
        assert is_person_domain_like("mansur.ashraf") is True
        assert is_person_domain_like("manish.gill") is True
        assert is_person_domain_like("parakh.jaggi") is True

    def test_title_case_first_last_pair_is_person(self) -> None:
        assert is_person_domain_like("Hani Benhabiles") is True
        assert is_person_domain_like("Mansur Ashraf") is True

    def test_real_domains_are_not_persons(self) -> None:
        assert is_person_domain_like("temporal.io") is False
        assert is_person_domain_like("rippling.com") is False
        assert is_person_domain_like("acme.ai") is False
        assert is_person_domain_like("foo.dev") is False

    def test_single_word_is_not_person(self) -> None:
        assert is_person_domain_like("Rippling") is False
        assert is_person_domain_like("temporal") is False

    def test_empty_and_none(self) -> None:
        assert is_person_domain_like(None) is False
        assert is_person_domain_like("") is False
        assert is_person_domain_like("   ") is False


# --------------------------------------------------------------------------- #
# Rejected domains — github.io personal pages.
# --------------------------------------------------------------------------- #


class TestRejectedDomains:
    """``*.github.io`` is personal by default — reject."""

    def test_github_io_subdomain_rejected(self) -> None:
        assert is_rejected_domain("cgrlab.github.io") is True
        assert is_rejected_domain("someone.github.io") is True

    def test_bare_github_io_rejected(self) -> None:
        assert is_rejected_domain("github.io") is True

    def test_regular_domain_not_rejected(self) -> None:
        assert is_rejected_domain("temporal.io") is False
        assert is_rejected_domain("acme.com") is False

    def test_canonical_name_from_rejected_returns_none(self) -> None:
        """The public canonicaliser honours the rejected list."""
        assert canonical_name_from_domain("cgrlab.github.io") is None
        assert canonical_name_from_domain("alice.github.io") is None


# --------------------------------------------------------------------------- #
# Edge cases — title-casing, empty input, unusual hosts.
# --------------------------------------------------------------------------- #


class TestEdgeCases:
    """Minor edge cases pinned for regression safety."""

    def test_none_input_returns_none(self) -> None:
        assert canonical_name_from_domain(None) is None
        assert canonical_name_from_domain("") is None

    def test_single_label_host_returns_none(self) -> None:
        # ``localhost`` has no TLD; the canonicaliser refuses.
        assert canonical_name_from_domain("localhost") is None

    def test_multiple_noise_labels_stripped_sequentially(self) -> None:
        # ``www.careers.foo.com`` — strip ``www`` then ``careers``.
        assert canonical_name_from_domain("www.careers.foo.com") == "Foo"

    def test_underscore_split_works(self) -> None:
        # Unusual but legal in slugs.
        assert canonical_name_from_domain("acme_corp.com") == "Acme Corp"

    def test_brand_exception_testgorilla(self) -> None:
        # Without the brand table this would be "Testgorilla".
        assert canonical_name_from_domain("testgorilla.com") == "TestGorilla"

    def test_brand_exception_crazygames(self) -> None:
        assert canonical_name_from_domain("crazygames.com") == "CrazyGames"
