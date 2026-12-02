"""ATS provider fingerprinting (A-11, blueprint §5 + §14.1).

Given a company's public domain (and optional careers-URL hint), decide
which of the five supported ATS providers hosts its careers postings
(the third-party page the agent team will cite from):

* ``greenhouse`` — ``boards.greenhouse.io/{slug}``
* ``lever`` — ``jobs.lever.co/{slug}``
* ``ashby`` — ``careers.{slug}.ashbyhq.com`` / ``jobs.ashbyhq.com/{slug}``
* ``workable`` — ``apply.workable.com/{slug}``
* ``smartrecruiters`` — ``careers.smartrecruiters.com/{slug}`` /
  ``jobs.smartrecruiters.com/{slug}``

Signals are examined in order of specificity:

1. Known-subdomain probes against vendor URL patterns. If the careers
   URL already points at a vendor subdomain, we just parse the slug.
2. HTML scan of the careers page for embed-script / iframe markers the
   vendor injects even when the board is reverse-proxied under the
   company's own domain.
3. Response-header hints (``Server``, ``X-Powered-By``, ``Set-Cookie``)
   as a tiebreaker.

First match wins. Result is cached forever on :pyattr:`Company.ats`; the
coordinator re-probes only on a 404 per blueprint §14.1.
"""

from __future__ import annotations

from dataclasses import dataclass
import logging
import re
from typing import Literal

import httpx

log = logging.getLogger(__name__)

AtsProvider = Literal[
    "greenhouse",
    "lever",
    "ashby",
    "workable",
    "smartrecruiters",
]

_PROVIDERS: tuple[AtsProvider, ...] = (
    "greenhouse",
    "lever",
    "ashby",
    "workable",
    "smartrecruiters",
)


@dataclass(frozen=True, slots=True)
class ATSFingerprint:
    """Identified ATS provider + the slug used to query it."""

    provider: AtsProvider
    slug: str


# ---------------------------------------------------------------------- #
# Pattern tables.
# ---------------------------------------------------------------------- #

# URL / href patterns that expose a board slug directly.
KNOWN_SUBDOMAIN_PATTERNS: dict[AtsProvider, re.Pattern[str]] = {
    "greenhouse": re.compile(
        r"https?://boards\.greenhouse\.io/(?P<slug>[\w\-]+)",
    ),
    "lever": re.compile(
        r"https?://jobs\.lever\.co/(?P<slug>[\w\-]+)",
    ),
    "ashby": re.compile(
        r"https?://(?:careers|jobs)\.(?:ashbyhq\.com/(?P<slug_alt>[\w\-]+)"
        r"|(?P<slug>[\w\-]+)\.ashbyhq\.com)",
    ),
    "workable": re.compile(
        r"https?://apply\.workable\.com/(?P<slug>[\w\-]+)",
    ),
    "smartrecruiters": re.compile(
        r"https?://(?:careers|jobs)\.smartrecruiters\.com/(?P<slug>[\w\-]+)",
    ),
}

# Inline embed markers — show up on self-hosted careers pages that still
# embed the vendor's widget/iframe.
EMBED_PATTERNS: dict[AtsProvider, re.Pattern[str]] = {
    "greenhouse": re.compile(
        r"""(?:boards\.greenhouse\.io/embed/job_board/js\?for=|
              greenhouse\.io/embed/job_board\?for=|
              data-gh-src[^>]*for=['"]?)(?P<slug>[\w\-]+)""",
        re.VERBOSE | re.IGNORECASE,
    ),
    "lever": re.compile(
        r"""<iframe[^>]+(?:src|data-src)=['"]?
            https?://jobs\.lever\.co/(?P<slug>[\w\-]+)""",
        re.VERBOSE | re.IGNORECASE,
    ),
    "ashby": re.compile(
        r"""(?:jobs\.ashbyhq\.com/(?P<slug_alt>[\w\-]+)|
              data-ashby-job-board-id=['"](?P<slug>[\w\-]+))""",
        re.VERBOSE | re.IGNORECASE,
    ),
    "workable": re.compile(
        r"""(?:apply\.workable\.com/(?P<slug>[\w\-]+)|
              workable-careers-page[^>]*data-account=['"]
              (?P<slug_alt>[\w\-]+))""",
        re.VERBOSE | re.IGNORECASE,
    ),
    "smartrecruiters": re.compile(
        r"""(?:careers\.smartrecruiters\.com/(?P<slug>[\w\-]+)|
              smartrecruiters\.com/api/company/(?P<slug_alt>[\w\-]+))""",
        re.VERBOSE | re.IGNORECASE,
    ),
}

# Response-header hints. Both header name (lowercased) and substring
# match against the value. Only used as a last-resort provider hint
# (slug still has to come from URL or HTML).
HEADER_HINTS: dict[AtsProvider, tuple[tuple[str, str], ...]] = {
    "greenhouse": (("x-powered-by", "greenhouse"),),
    "lever": (("server", "lever"),),
    "ashby": (("x-ashby", ""),),
    "workable": (("server", "workable"),),
    "smartrecruiters": (("x-smartrecruiters", ""),),
}

_COMMON_CAREERS_PATHS: tuple[str, ...] = (
    "/careers",
    "/jobs",
    "/careers/",
    "/careers/jobs",
)

_HTTP_TIMEOUT = httpx.Timeout(10.0, connect=5.0)


# ---------------------------------------------------------------------- #
# Public API.
# ---------------------------------------------------------------------- #


def _match_subdomain(url: str) -> ATSFingerprint | None:
    """Parse a URL and return a fingerprint if it's a vendor subdomain."""
    for provider in _PROVIDERS:
        match = KNOWN_SUBDOMAIN_PATTERNS[provider].search(url)
        if match is None:
            continue
        slug = match.groupdict().get("slug") or match.groupdict().get("slug_alt")
        if slug:
            return ATSFingerprint(provider=provider, slug=slug)
    return None


def _match_embed(html: str) -> ATSFingerprint | None:
    """Scan ``html`` body for vendor embed markers; return first match."""
    if not html:
        return None
    for provider in _PROVIDERS:
        match = EMBED_PATTERNS[provider].search(html)
        if match is None:
            continue
        slug = match.groupdict().get("slug") or match.groupdict().get("slug_alt")
        if slug:
            return ATSFingerprint(provider=provider, slug=slug)
    return None


def _match_headers(headers: httpx.Headers) -> AtsProvider | None:
    """Return a provider hint from response headers, or ``None``."""
    for provider in _PROVIDERS:
        for name, needle in HEADER_HINTS[provider]:
            value = headers.get(name)
            if value is None:
                continue
            if not needle or needle.lower() in value.lower():
                return provider
    # Set-Cookie rarely names the vendor but Greenhouse/Workable do.
    cookie = headers.get("set-cookie", "").lower()
    if "greenhouse" in cookie:
        return "greenhouse"
    if "workable" in cookie:
        return "workable"
    if "lever" in cookie:
        return "lever"
    return None


def _careers_candidates(
    domain: str,
    careers_url_hint: str | None,
) -> list[str]:
    """Return the URL list we probe for an ATS embed, in priority order."""
    hostport = domain.strip().strip("/").lstrip("/")
    if hostport.startswith("http://") or hostport.startswith("https://"):
        base = hostport.rstrip("/")
    else:
        base = f"https://{hostport}"
    seen: list[str] = []
    if careers_url_hint:
        seen.append(careers_url_hint)
    for path in _COMMON_CAREERS_PATHS:
        candidate = f"{base}{path}"
        if candidate not in seen:
            seen.append(candidate)
    return seen


async def _fetch(
    url: str,
    *,
    client: httpx.AsyncClient,
) -> httpx.Response | None:
    """``GET`` ``url``; return response or ``None`` on error / non-2xx."""
    try:
        resp = await client.get(url, follow_redirects=True, timeout=_HTTP_TIMEOUT)
    except httpx.HTTPError as exc:
        log.debug("fingerprint: fetch failed url=%s err=%s", url, exc)
        return None
    if resp.status_code >= 400:
        return None
    return resp


async def detect_ats(
    domain: str,
    *,
    client: httpx.AsyncClient,
    careers_url_hint: str | None = None,
) -> ATSFingerprint | None:
    """Return the ATS fingerprint for ``domain`` or ``None``.

    Args:
        domain: Company public domain (``acme.com``). Schemed URLs are
            accepted too — the scheme is normalized away.
        client: Shared async HTTP client. Must be caller-owned; this
            function never instantiates or closes a client.
        careers_url_hint: Optional prior knowledge of the careers URL
            (from ``Company.careers_url``). Tried before the path probe
            list.

    Returns:
        :class:`ATSFingerprint` on first match across known-subdomain,
        HTML-embed, or header-hint signals; otherwise ``None``.
    """
    # Step 1 — the hint alone may already be a vendor subdomain.
    if careers_url_hint:
        fp = _match_subdomain(careers_url_hint)
        if fp is not None:
            return fp

    # Step 2 — walk candidate careers URLs. First 200 wins and drives
    # all subsequent signal extraction. We never try every path if one
    # came back with content — page-visit budget is precious.
    header_hint: AtsProvider | None = None
    for url in _careers_candidates(domain, careers_url_hint):
        resp = await _fetch(url, client=client)
        if resp is None:
            continue

        # Redirected URL may have become a vendor subdomain.
        fp = _match_subdomain(str(resp.url))
        if fp is not None:
            return fp

        fp = _match_embed(resp.text)
        if fp is not None:
            return fp

        if header_hint is None:
            header_hint = _match_headers(resp.headers)

        # First successful fetch exhausts the path list — trying more
        # paths after a 200 is wasted traffic.
        break

    # Step 3 — header hint without a slug is not enough, but we log it
    # so the coordinator can flag these domains for manual triage.
    if header_hint is not None:
        log.info(
            "fingerprint: header-hint without slug domain=%s provider=%s",
            domain,
            header_hint,
        )
    return None


__all__ = (
    "EMBED_PATTERNS",
    "HEADER_HINTS",
    "KNOWN_SUBDOMAIN_PATTERNS",
    "ATSFingerprint",
    "AtsProvider",
    "detect_ats",
)
