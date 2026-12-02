"""Path B — schema.org ``JobPosting`` extraction (A-11, blueprint §5.2).

Runs after Path A (ATS API) fails or is unavailable. Parses every
``<script type="application/ld+json">`` in the careers-page HTML, walks
the JSON tree (including ``@graph`` containers), and emits one
:class:`JobPostingDTO` per ``@type == "JobPosting"`` node. Falls back to
a lightweight HTML Microdata walk (``itemtype=".../JobPosting"``) when
no JSON-LD surfaces a posting.

Still deterministic, still free — no LLM involved. Stops before the
cache-heavy Path C/D.
"""

from __future__ import annotations

from datetime import UTC, datetime
import json
import logging
import re
from typing import Any
from uuid import uuid4

import httpx
from lxml import html as lxml_html

from core.agents.models import JobPostingStatus, JobWorkType
from core.agents.schemas import (
    CompanyDTO,
    JobPostingDTO,
    JobPostingProvenanceDTO,
)

log = logging.getLogger(__name__)

_TIMEOUT = httpx.Timeout(20.0, connect=5.0)

_JSON_LD_PATTERN = re.compile(
    r'<script[^>]*type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
    re.IGNORECASE | re.DOTALL,
)

_WORK_TYPE_MAP = {
    "remote": JobWorkType.REMOTE,
    "telecommute": JobWorkType.REMOTE,
    "telecommuting": JobWorkType.REMOTE,
    "hybrid": JobWorkType.HYBRID,
    "in-person": JobWorkType.ONSITE,
    "on-site": JobWorkType.ONSITE,
    "onsite": JobWorkType.ONSITE,
}


# ---------------------------------------------------------------------- #
# JSON-LD node walker.
# ---------------------------------------------------------------------- #


def _iter_jobposting_nodes(data: Any) -> list[dict]:
    """Return every node whose ``@type`` mentions ``JobPosting``.

    Handles four common layouts: a bare ``JobPosting`` dict, a JSON
    array of nodes, a node with ``@graph`` container, and a list of
    ``@type`` values.
    """
    out: list[dict] = []
    stack: list[Any] = [data]
    while stack:
        node = stack.pop()
        if isinstance(node, list):
            stack.extend(node)
            continue
        if not isinstance(node, dict):
            continue
        type_value = node.get("@type")
        if isinstance(type_value, list):
            types = [str(t) for t in type_value]
        elif isinstance(type_value, str):
            types = [type_value]
        else:
            types = []
        if any("JobPosting" in t for t in types):
            out.append(node)
        graph = node.get("@graph")
        if isinstance(graph, list):
            stack.extend(graph)
    return out


def _coerce_str(value: Any) -> str | None:
    """Return ``value`` as a trimmed string or ``None``."""
    if value is None:
        return None
    if isinstance(value, (list, tuple)) and value:
        return _coerce_str(value[0])
    if isinstance(value, dict):
        return _coerce_str(
            value.get("name") or value.get("@id") or value.get("value"),
        )
    text = str(value).strip()
    return text or None


def _parse_datetime(value: Any) -> datetime | None:
    """Parse an ISO-8601 datetime, returning ``None`` on failure."""
    raw = _coerce_str(value)
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt


def _extract_location(node: dict) -> str | None:
    """Flatten ``jobLocation`` / ``applicantLocationRequirements`` to text."""
    loc = node.get("jobLocation")
    if isinstance(loc, list):
        loc = loc[0] if loc else None
    if isinstance(loc, dict):
        addr = loc.get("address") or loc
        if isinstance(addr, dict):
            parts = [
                _coerce_str(addr.get("streetAddress")),
                _coerce_str(addr.get("addressLocality")),
                _coerce_str(addr.get("addressRegion")),
                _coerce_str(addr.get("addressCountry")),
            ]
            joined = ", ".join(p for p in parts if p)
            if joined:
                return joined
    alt = node.get("applicantLocationRequirements")
    if isinstance(alt, list):
        alt = alt[0] if alt else None
    if isinstance(alt, dict):
        name = _coerce_str(alt.get("name"))
        if name:
            return name
    return _coerce_str(node.get("jobLocationType"))


def _extract_work_type(node: dict) -> JobWorkType:
    """Map schema.org ``jobLocationType`` / remote flags to ``JobWorkType``."""
    raw = _coerce_str(node.get("jobLocationType"))
    if raw is not None:
        key = raw.lower()
        for needle, wt in _WORK_TYPE_MAP.items():
            if needle in key:
                return wt
    employment = _coerce_str(node.get("employmentType"))
    if employment and "remote" in employment.lower():
        return JobWorkType.REMOTE
    return JobWorkType.UNKNOWN


def _node_to_dto(
    node: dict,
    company: CompanyDTO,
    now: datetime,
) -> JobPostingDTO | None:
    """Map one JSON-LD / Microdata node to a :class:`JobPostingDTO`."""
    title = _coerce_str(node.get("title")) or _coerce_str(node.get("name"))
    url = _coerce_str(node.get("url")) or _coerce_str(node.get("@id"))
    if not title or not url:
        return None
    external_id = (
        _coerce_str(node.get("identifier")) or _coerce_str(node.get("@id")) or url
    )
    external_id = external_id[:200]
    description = _coerce_str(node.get("description"))
    location = _extract_location(node)
    posted = _parse_datetime(node.get("datePosted"))
    return JobPostingDTO(
        uuid=uuid4(),
        company=company,
        external_id=external_id,
        source_channel="schema_org",
        role_title=title[:500],
        role_location=location,
        work_type=_extract_work_type(node),
        description_text=description,
        apply_url=url[:2000],
        posted_date=posted,
        first_seen_ts=now,
        last_verified_ts=now,
        status=JobPostingStatus.LIVE,
        provenance=JobPostingProvenanceDTO(),
    )


# ---------------------------------------------------------------------- #
# Microdata fallback — only when JSON-LD is absent / empty.
# ---------------------------------------------------------------------- #


def _microdata_nodes(html: str) -> list[dict]:
    """Extract ``schema.org/JobPosting`` microdata items from ``html``."""
    try:
        tree = lxml_html.fromstring(html)
    except (ValueError, lxml_html.etree.ParserError):
        return []
    out: list[dict] = []
    for item in tree.xpath(
        '//*[contains(@itemtype, "schema.org/JobPosting")]',
    ):
        node: dict[str, Any] = {"@type": "JobPosting"}
        for prop in item.xpath(".//*[@itemprop]"):
            name = prop.get("itemprop")
            if not name:
                continue
            # ``<a itemprop="url" href="...">`` / ``<meta content="...">``.
            value = (
                prop.get("content") or prop.get("href") or prop.text_content().strip()
            )
            if value and name not in node:
                node[name] = value
        out.append(node)
    return out


# ---------------------------------------------------------------------- #
# Public API.
# ---------------------------------------------------------------------- #


def extract_from_html(html: str, company: CompanyDTO) -> list[JobPostingDTO]:
    """Parse JSON-LD + Microdata out of ``html``. Pure, synchronous."""
    if not html:
        return []
    nodes: list[dict] = []
    for match in _JSON_LD_PATTERN.finditer(html):
        payload = match.group(1).strip()
        if not payload:
            continue
        try:
            data = json.loads(payload)
        except json.JSONDecodeError:
            # JSON-LD blocks often carry HTML-escaped entities or stray
            # comments; skip silently — caller falls through to
            # microdata.
            continue
        nodes.extend(_iter_jobposting_nodes(data))
    if not nodes:
        nodes.extend(_microdata_nodes(html))
    now = datetime.now(UTC)
    out: list[JobPostingDTO] = []
    for node in nodes:
        dto = _node_to_dto(node, company=company, now=now)
        if dto is not None:
            out.append(dto)
    return out


async def extract_schema_org(
    company: CompanyDTO,
    *,
    client: httpx.AsyncClient,
    url: str | None = None,
) -> list[JobPostingDTO]:
    """Fetch ``company.careers_url`` (or explicit ``url``) and parse.

    Args:
        company: DTO of the target company; used for the emitted
            ``JobPostingDTO.company`` field and as the default fetch
            target via ``careers_url``.
        client: Shared async HTTP client.
        url: Override careers URL; defaults to ``company.careers_url``.

    Returns:
        List of :class:`JobPostingDTO`, possibly empty.
    """
    target = url or company.careers_url
    if not target:
        return []
    try:
        resp = await client.get(
            target,
            timeout=_TIMEOUT,
            follow_redirects=True,
        )
    except httpx.HTTPError as exc:
        log.info("path_b: fetch failed url=%s err=%s", target, exc)
        return []
    if resp.status_code >= 400:
        return []
    return extract_from_html(resp.text, company=company)


__all__ = ("extract_from_html", "extract_schema_org")
