"""Path C — HTML heuristic extractor (A-11, blueprint §5.3).

Fallback for sites that are neither on a supported ATS nor expose
schema.org JSON-LD / Microdata. We:

1. Fetch the careers landing page + a bounded set of discovered routes
   (``/jobs``, ``/careers``, ``/careers/openings`` plus anchors that
   already look role-shaped).
2. Walk the DOM with ``lxml`` and score every ``<h2>`` / ``<h3>`` whose
   text matches a compiled role-title pattern, pairing it with the
   nearest ``<a href>`` that looks like a job route.
3. Emit one :class:`JobPostingDTO` per scored pair when the overall
   confidence on a page is ``>= 0.7``; otherwise return an empty list
   so the cascade falls through to the LLM probe.

When a :class:`SupportsCrawl` tool (Tavily) is wired in, a heuristic
miss against every built-in route triggers a bounded crawl of the
canonical careers URL: every crawled page's body is fed right back
through :func:`extract_from_html` before the cascade falls through to
Path D. Keeps the "cheapest path first" invariant — crawling pre-scraped
markdown costs zero LLM tokens.

``lxml`` keeps us free of BeautifulSoup (blueprint acceptance criterion)
while still handling real-world ragged HTML. Confidence is a simple
``matched_headings / candidate_headings`` ratio — the 0.7 gate was
picked from the ticket; unit tests pin it.
"""

from __future__ import annotations

from datetime import UTC, datetime
import logging
import re
from typing import TYPE_CHECKING
from urllib.parse import urljoin, urlparse
from uuid import uuid4

import httpx
from lxml import html as lxml_html

from core.agents.adapters.web_search import SupportsCrawl
from core.agents.models import JobPostingStatus, JobWorkType
from core.agents.schemas import (
    CompanyDTO,
    JobPostingDTO,
    JobPostingProvenanceDTO,
)

if TYPE_CHECKING:
    from core.agents.adapters.web_search import WebSearchTool
    from core.agents.audit_log import AuditLog

log = logging.getLogger(__name__)

_TIMEOUT = httpx.Timeout(20.0, connect=5.0)

CONFIDENCE_THRESHOLD: float = 0.7
_EXTRA_ROUTES: tuple[str, ...] = (
    "/jobs",
    "/careers",
    "/careers/openings",
    "/careers/jobs",
    "/about/careers",
)
_MAX_ROUTES = 4

# Tavily crawl bounds — deep enough to find posting sub-pages on most
# careers domains, shallow enough to stay well under the free-tier
# per-crawl cost. Tuned against Greenhouse, Lever, Ashby, and a handful
# of custom-built careers sites during A-13+.
_CRAWL_MAX_DEPTH: int = 2
_CRAWL_MAX_BREADTH: int = 10
_CRAWL_LIMIT: int = 30

ROLE_TITLE_PATTERN = re.compile(
    r"""
    \b
    (?:
        (?:Senior|Sr\.?|Lead|Staff|Principal|Junior|Jr\.?|Mid|Head\ of|VP|
           Director\ of)
        \s+
    )?
    (?:Software|Backend|Front[-\ ]?End|Full[-\ ]?Stack|Data|Machine\ Learning|
       ML|AI|Site\ Reliability|DevOps|Platform|Security|Product|Research|
       Growth|Solutions|Marketing|Sales|Customer|Operations|Design)?
    \s*
    (?:Engineer|Developer|Scientist|Analyst|Manager|Designer|Researcher|
       Architect|Lead|Specialist|Consultant|Recruiter|Accountant|Counsel|
       Coordinator)
    s?
    \b
    """,
    re.VERBOSE | re.IGNORECASE,
)

_JOB_HREF_PATTERN = re.compile(
    r"/(?:jobs?|careers|openings|positions|roles|apply)(?:/|$|\?)",
    re.IGNORECASE,
)

_WORK_TYPE_HINTS = (
    ("remote", JobWorkType.REMOTE),
    ("hybrid", JobWorkType.HYBRID),
    ("on-site", JobWorkType.ONSITE),
    ("onsite", JobWorkType.ONSITE),
    ("in-person", JobWorkType.ONSITE),
)


# ---------------------------------------------------------------------- #
# Fetch + discovery.
# ---------------------------------------------------------------------- #


def _route_candidates(company: CompanyDTO) -> list[str]:
    """Return URLs to probe, in order. First is the authoritative careers."""
    out: list[str] = []
    if company.careers_url:
        out.append(company.careers_url)
    parsed = urlparse(company.careers_url or f"https://{company.domain}")
    base = f"{parsed.scheme or 'https'}://{parsed.netloc or company.domain}"
    for path in _EXTRA_ROUTES:
        url = base + path
        if url not in out:
            out.append(url)
    return out[:_MAX_ROUTES]


async def _fetch(url: str, client: httpx.AsyncClient) -> str | None:
    """GET helper; returns body text or ``None`` on error / 4xx / 5xx."""
    try:
        resp = await client.get(
            url,
            timeout=_TIMEOUT,
            follow_redirects=True,
        )
    except httpx.HTTPError as exc:
        log.debug("path_c: fetch failed url=%s err=%s", url, exc)
        return None
    if resp.status_code >= 400:
        return None
    return resp.text


# ---------------------------------------------------------------------- #
# DOM scoring.
# ---------------------------------------------------------------------- #


def _absolutize(base_url: str, href: str) -> str:
    """Turn a relative href into an absolute URL."""
    if not href:
        return base_url
    return urljoin(base_url, href)


def _find_linked_anchor(
    heading: lxml_html.HtmlElement,
    base_url: str,
) -> str | None:
    """Return the most likely apply-URL near ``heading``.

    Strategy: anchors *inside* the heading win first; otherwise, we walk
    up to two ancestors and take the first anchor whose href looks like
    a job route.
    """
    inner = heading.xpath(".//a[@href]")
    for node in inner:
        href = node.get("href", "")
        if _JOB_HREF_PATTERN.search(href) or href:
            return _absolutize(base_url, href)

    parent = heading.getparent()
    depth = 0
    while parent is not None and depth < 3:
        for node in parent.xpath(".//a[@href]"):
            href = node.get("href", "")
            if _JOB_HREF_PATTERN.search(href):
                return _absolutize(base_url, href)
        parent = parent.getparent()
        depth += 1

    # Very last resort — take the closest anchor sibling.
    sibling_parent = heading.getparent()
    if sibling_parent is not None:
        for node in sibling_parent.xpath(".//a[@href]"):
            href = node.get("href", "")
            if href and not href.startswith("#"):
                return _absolutize(base_url, href)
    return None


def _work_type_from_context(heading: lxml_html.HtmlElement) -> JobWorkType:
    """Inspect heading + nearby text for remote/hybrid/onsite hints."""
    parent = heading.getparent()
    text = heading.text_content() if parent is None else parent.text_content()
    text = text.lower()
    for needle, wt in _WORK_TYPE_HINTS:
        if needle in text:
            return wt
    return JobWorkType.UNKNOWN


def _location_near(heading: lxml_html.HtmlElement) -> str | None:
    """Best-effort location lookup within the heading's enclosing block."""
    parent = heading.getparent()
    if parent is None:
        return None
    # Look for <span class="location"> or data-location attributes first.
    for el in parent.xpath(
        ".//*[@data-location or contains(@class, 'location')]",
    ):
        value = el.get("data-location") or el.text_content().strip()
        if value:
            return value[:300]
    return None


def _score_page(
    html: str,
    base_url: str,
    company: CompanyDTO,
) -> tuple[list[JobPostingDTO], float]:
    """Return ``(candidates, confidence)`` for the ``html`` body.

    ``confidence`` is ``matched / candidates`` where ``candidates`` is
    the number of ``h2``/``h3`` elements inspected. A page with zero
    headings returns confidence ``0.0`` so the cascade escalates.
    """
    try:
        tree = lxml_html.fromstring(html)
    except (ValueError, lxml_html.etree.ParserError):
        return [], 0.0

    headings = tree.xpath("//h1 | //h2 | //h3")
    total = len(headings)
    if total == 0:
        return [], 0.0

    now = datetime.now(UTC)
    dtos: list[JobPostingDTO] = []
    seen_external: set[str] = set()

    for heading in headings:
        text = heading.text_content().strip()
        if not text or len(text) > 200:
            continue
        match = ROLE_TITLE_PATTERN.search(text)
        if match is None:
            continue
        href = _find_linked_anchor(heading, base_url)
        if href is None:
            continue
        external_id = href.rsplit("/", 1)[-1] or href
        external_id = external_id[:200]
        if external_id in seen_external:
            continue
        seen_external.add(external_id)
        dtos.append(
            JobPostingDTO(
                uuid=uuid4(),
                company=company,
                external_id=external_id,
                source_channel="html_heuristic",
                role_title=text[:500],
                role_location=_location_near(heading),
                work_type=_work_type_from_context(heading),
                description_text=None,
                apply_url=href[:2000],
                posted_date=None,
                first_seen_ts=now,
                last_verified_ts=now,
                status=JobPostingStatus.LIVE,
                provenance=JobPostingProvenanceDTO(),
            ),
        )

    confidence = len(dtos) / total if total else 0.0
    return dtos, confidence


# ---------------------------------------------------------------------- #
# Public API.
# ---------------------------------------------------------------------- #


def extract_from_html(
    html: str,
    *,
    company: CompanyDTO,
    base_url: str,
    threshold: float = CONFIDENCE_THRESHOLD,
) -> list[JobPostingDTO]:
    """Score a single HTML body; return DTOs only when ``conf >= threshold``."""
    dtos, conf = _score_page(html, base_url=base_url, company=company)
    if conf < threshold or not dtos:
        return []
    return dtos


async def _maybe_crawl(
    company: CompanyDTO,
    *,
    tool: WebSearchTool | None,
    threshold: float,
    audit: AuditLog | None = None,
) -> list[JobPostingDTO]:
    """Bounded Tavily crawl fallback — feeds each page back through the heuristic.

    Only runs when ``tool`` satisfies :class:`SupportsCrawl` and the
    company has a ``careers_url`` to seed the crawl. Each crawled page
    is scored by :func:`extract_from_html`; the first page whose
    confidence clears ``threshold`` short-circuits further scoring.
    Returns ``[]`` on any crawler failure so the cascade escalates to
    Path D as if the crawl never happened.

    T-507 step C: every exit path emits an ``audit.write("tavily.*")``
    event so operators can answer "why didn't Path C use Tavily?" by
    grepping ``agent_audit_entries`` rather than reading code.
    """
    from core.agents.config import TavilySkipReason
    from core.agents.tavily_gate import emit_called, emit_skipped

    if tool is None:
        await emit_skipped(
            audit,
            reason=TavilySkipReason.NO_KEY,
            site="path_c",
        )
        return []
    if not isinstance(tool, SupportsCrawl):
        await emit_skipped(
            audit,
            reason=TavilySkipReason.FEATURE_FLAG_OFF,
            site="path_c",
            extra={"hint": "tool_lacks_crawl_capability"},
        )
        return []
    if not company.careers_url:
        await emit_skipped(
            audit,
            reason=TavilySkipReason.FEATURE_FLAG_OFF,
            site="path_c",
            extra={"hint": "no_careers_url"},
        )
        return []
    await emit_called(audit, site="path_c")
    try:
        pages = await tool.crawl(
            company.careers_url,
            max_depth=_CRAWL_MAX_DEPTH,
            max_breadth=_CRAWL_MAX_BREADTH,
            limit=_CRAWL_LIMIT,
        )
    except Exception as exc:  # graceful degrade — adapter already logs
        log.debug(
            "path_c: tavily crawl raised url=%s err=%s",
            company.careers_url,
            exc,
        )
        await emit_skipped(
            audit,
            reason=TavilySkipReason.RATE_LIMIT,
            site="path_c",
            extra={"error": type(exc).__name__},
        )
        return []
    if not pages:
        return []
    dtos: list[JobPostingDTO] = []
    seen_external: set[str] = set()
    for page in pages:
        if not isinstance(page, dict):
            continue
        body = page.get("raw_content") or page.get("markdown")
        page_url = str(page.get("url") or company.careers_url)
        if not isinstance(body, str) or not body.strip():
            continue
        emitted = extract_from_html(
            body,
            company=company,
            base_url=page_url,
            threshold=threshold,
        )
        for dto in emitted:
            if dto.external_id in seen_external:
                continue
            seen_external.add(dto.external_id)
            dtos.append(dto)
    return dtos


async def extract_html_heuristic(
    company: CompanyDTO,
    *,
    client: httpx.AsyncClient,
    threshold: float = CONFIDENCE_THRESHOLD,
    tool: WebSearchTool | None = None,
    audit: AuditLog | None = None,
) -> list[JobPostingDTO]:
    """Discover careers routes, score each, return first high-confidence hit.

    Args:
        company: DTO of the company under extraction.
        client: Shared async HTTP client.
        threshold: Confidence gate (default 0.7 per blueprint).
        tool: Optional :class:`WebSearchTool`. When it satisfies
            :class:`SupportsCrawl` and every built-in route misses, the
            helper crawls the canonical careers URL via Tavily and
            re-scores each crawled page. A Tavily miss falls through to
            Path D.
        audit: Optional audit-log writer. When provided, every Tavily
            decision at this call site emits a ``tavily.called`` or
            ``tavily.skipped`` event (T-507 step C).

    Returns:
        List of :class:`JobPostingDTO` from the first route that scores
        at or above ``threshold``. Empty list if no route qualifies.
    """
    for url in _route_candidates(company):
        html = await _fetch(url, client)
        if html is None:
            continue
        dtos = extract_from_html(
            html,
            company=company,
            base_url=url,
            threshold=threshold,
        )
        if dtos:
            return dtos
    # Built-in routes all missed. Try a Tavily crawl before letting the
    # cascade fall through to the LLM probe.
    return await _maybe_crawl(
        company,
        tool=tool,
        threshold=threshold,
        audit=audit,
    )


__all__ = (
    "CONFIDENCE_THRESHOLD",
    "ROLE_TITLE_PATTERN",
    "extract_from_html",
    "extract_html_heuristic",
)
