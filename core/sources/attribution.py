"""Source attribution for job postings (compliance conditions C-3 and RO-1).

Every posting the API returns names its source as plain text and carries
the original posting URL. Remote OK postings also carry an attribution
hint: Remote OK's API terms ask consumers to credit Remote OK and link
back to the posting with a followed link, so ``nofollow`` is ``False``.
Provider names are text only; no logos are served.
"""

from __future__ import annotations

from typing import Final, TypedDict

from domain.remoteok import posting_url

#: Display names for the job sources this build ships.
SOURCE_NAMES: Final[dict[str, str]] = {
    "greenhouse": "Greenhouse",
    "lever": "Lever",
    "ashby": "Ashby",
    "remoteok": "Remote OK",
}

#: Plain-text attribution a UI shows next to each source (no logos).
SOURCE_ATTRIBUTION: Final[dict[str, str]] = {
    "greenhouse": (
        "Postings from employers' public Greenhouse job boards. "
        "Each posting links to the original."
    ),
    "lever": (
        "Postings from employers' public Lever job boards. Each posting links to the original."
    ),
    "ashby": (
        "Postings from employers' public Ashby job boards. Each posting links to the original."
    ),
    "remoteok": (
        "Postings from Remote OK. Each posting credits Remote OK and links back "
        "to the original posting."
    ),
}

#: Sources whose terms ask for a visible, followed link back.
_LINK_BACK: Final[frozenset[str]] = frozenset({"remoteok"})


class Attribution(TypedDict):
    """Link-back hint for a UI: show ``name``, link ``url`` as given."""

    name: str
    url: str
    nofollow: bool


def source_display_name(source: str | None) -> str | None:
    """Return the provider name for ``source`` (the raw key when unknown)."""
    if not source:
        return None
    return SOURCE_NAMES.get(source, source)


def attribution_for(source: str | None, url: str | None) -> Attribution | None:
    """Return the link-back hint for sources that require one, else ``None``."""
    if not source or source not in _LINK_BACK or not url:
        return None
    if source == "remoteok" and posting_url(url) is None:
        return None
    return {"name": SOURCE_NAMES[source], "url": url, "nofollow": False}


__all__ = [
    "SOURCE_ATTRIBUTION",
    "SOURCE_NAMES",
    "Attribution",
    "attribution_for",
    "source_display_name",
]
