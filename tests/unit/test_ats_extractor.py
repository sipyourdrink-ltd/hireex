"""MT-360 — canonical ATS-URL extractor unit tests.

The extractor is a pure function over a ``companies_seed`` row's
ATS handle columns. Tests cover the four supported providers, the
priority ordering on tie, the empty-handle short-circuit, and the
whitespace-defensive trim.
"""

from __future__ import annotations

import pytest

from core.sources.ats_extractor import AtsResolution, resolve_ats_url


@pytest.mark.parametrize(
    ("seed", "expected_provider", "expected_url"),
    [
        (
            {"greenhouse_id": "acme"},
            "greenhouse",
            "https://boards.greenhouse.io/acme.json",
        ),
        (
            {"lever_id": "acme"},
            "lever",
            "https://api.lever.co/v0/postings/acme?mode=json",
        ),
        (
            {"breezy_id": "acme"},
            "breezy",
            "https://acme.breezy.hr/json",
        ),
        (
            {"comeet_id": "acme"},
            "comeet",
            "https://www.comeet.com/careers-api/2.0/company/acme/positions?token=public",
        ),
    ],
)
def test_resolve_each_supported_provider(
    seed: dict[str, str | None],
    expected_provider: str,
    expected_url: str,
) -> None:
    """Each provider's URL recipe substitutes the slug verbatim."""
    out = resolve_ats_url(seed)
    assert out == AtsResolution(
        provider=expected_provider,
        url=expected_url,
    )


def test_resolve_returns_none_when_no_handle() -> None:
    """A row with only ``careers_url`` short-circuits to ``None``."""
    assert resolve_ats_url({"careers_url": "https://example.com"}) is None


def test_resolve_priority_order_on_tie() -> None:
    """Greenhouse beats lever beats breezy beats comeet on a tie.

    The dataset's coverage mirrors this order; the priority is the
    documented contract for callers that want a deterministic pick.
    """
    seed = {
        "greenhouse_id": "g",
        "lever_id": "l",
        "breezy_id": "b",
        "comeet_id": "c",
    }
    out = resolve_ats_url(seed)
    assert out is not None
    assert out.provider == "greenhouse"


def test_resolve_strips_whitespace() -> None:
    """Slugs with stray surrounding whitespace are trimmed before the format."""
    out = resolve_ats_url({"greenhouse_id": "  acme  "})
    assert out == AtsResolution(
        provider="greenhouse",
        url="https://boards.greenhouse.io/acme.json",
    )


def test_resolve_empty_string_treated_as_missing() -> None:
    """Empty-string handles fall through to the next registry slot."""
    seed = {"greenhouse_id": "", "lever_id": "real-slug"}
    out = resolve_ats_url(seed)
    assert out is not None
    assert out.provider == "lever"
    assert "real-slug" in out.url


def test_resolve_missing_keys_treated_as_none() -> None:
    """Sparse mapping — missing keys behave like ``None``."""
    out = resolve_ats_url({"greenhouse_id": "only-this"})
    assert out is not None
    assert out.provider == "greenhouse"
