"""Canonical ATS-URL extractor for ``companies_seed`` rows (MT-360).

Given a ``companies_seed`` row with one of the ATS handle columns
populated (``greenhouse_id``, ``lever_id``, ``breezy_id``,
``comeet_id``), produce the public JD-listing URL the upstream
provider exposes. Returns ``None`` when no handle is set so the caller
can fall back to ``careers_url`` + Tavily-led discovery.

Why a separate module:

* Keeps the URL templates in one auditable place — every ATS provider
  has a stable JSON listing endpoint we already know how to scrape.
* Lets the ingest planner prefer ``companies_seed`` rows over
  Tavily-discovered ones when both surface the same company; saves a
  Tavily wallet hit on every cycle.
* Trivial to extend — new providers add a row to the registry below
  and a one-line guard to :func:`resolve_ats_url`.

The handle slugs are taken verbatim from the techmap dataset (mluggy/
techmap on GitHub) which itself extracts them from each company's
public careers page. We do not validate the slug shape here — a 404
from the resolved URL during ingest is the correct signal that the
slug is stale, and the ingest layer already handles 404 with a
back-off + flag write.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final


@dataclass(slots=True, frozen=True)
class _AtsTemplate:
    """One ATS provider's public listing-URL recipe."""

    name: str
    url_pattern: str  # ``{slug}`` placeholder substituted with the handle


# Registry — keys are the column names on ``companies_seed`` (lower
# snake_case), values are the matching URL recipe. Order matters only
# for the "which ATS wins on a tie" tiebreak; we prefer Greenhouse →
# Lever → Breezy → Comeet because that matches the dataset's coverage
# (greenhouse is the most common, comeet the rarest).
_ATS_REGISTRY: Final[Mapping[str, _AtsTemplate]] = {
    "greenhouse_id": _AtsTemplate(
        name="greenhouse",
        url_pattern="https://boards.greenhouse.io/{slug}.json",
    ),
    "lever_id": _AtsTemplate(
        name="lever",
        url_pattern="https://api.lever.co/v0/postings/{slug}?mode=json",
    ),
    "breezy_id": _AtsTemplate(
        name="breezy",
        url_pattern="https://{slug}.breezy.hr/json",
    ),
    "comeet_id": _AtsTemplate(
        name="comeet",
        url_pattern=(
            "https://www.comeet.com/careers-api/2.0/company/{slug}/positions?token=public"
        ),
    ),
}


@dataclass(slots=True, frozen=True)
class AtsResolution:
    """Outcome of :func:`resolve_ats_url`.

    ``provider`` is the registry name (``"greenhouse"`` / ``"lever"``
    / etc.); ``url`` is the canonical listing endpoint for the slug.
    """

    provider: str
    url: str


def resolve_ats_url(seed: Mapping[str, str | None]) -> AtsResolution | None:
    """Return the canonical JD-listing URL for ``seed``.

    Walks the registry in declared order and returns the first hit.
    The caller is responsible for stripping whitespace from the slug
    (the helper trims defensively but does not validate further).

    Args:
        seed: Mapping with the four ATS handle keys
            (``greenhouse_id``, ``lever_id``, ``breezy_id``,
            ``comeet_id``). Keys not present are treated as ``None``.
            Accepts a SQLModel row's ``.dict()`` or a plain dict.

    Returns:
        :class:`AtsResolution` with ``provider`` + ``url``, or
        ``None`` when no ATS handle is populated. ``None`` means the
        caller must fall back to ``careers_url`` + Tavily discovery.

    Examples:
        >>> resolve_ats_url({"greenhouse_id": "acme"})
        AtsResolution(provider='greenhouse', url='https://boards.greenhouse.io/acme.json')

        >>> resolve_ats_url({"greenhouse_id": None, "comeet_id": "acme"})
        AtsResolution(provider='comeet', url='https://www.comeet.com/careers-api/2.0/company/acme/positions?token=public')

        >>> resolve_ats_url({"careers_url": "https://example.com"}) is None
        True
    """
    for column, template in _ATS_REGISTRY.items():
        raw = seed.get(column)
        slug = (raw or "").strip()
        if not slug:
            continue
        return AtsResolution(
            provider=template.name,
            url=template.url_pattern.format(slug=slug),
        )
    return None


__all__ = ("AtsResolution", "resolve_ats_url")
