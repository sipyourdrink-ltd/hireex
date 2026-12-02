"""Path D — LLM-backed HTML extractor (A-11, blueprint §5.4).

Last-resort path. Pulls the careers-page HTML, normalizes + truncates it
to 30k chars, and delegates to the A-08 ``ExtractCustomHtmlProbe``. The
probe caches by (normalized_html, domain) so repeat calls on an
unchanged page cost zero tokens.

When a Tavily-shaped :class:`SupportsExtract` tool is wired in, the
entry point asks Tavily for clean markdown of the careers URL first;
Tavily has usually seen the page before and returns a JS-rendered,
de-obfuscated markdown blob that the LLM probe can actually reason
about. On any Tavily failure (no key, rate-limit, empty response) the
path falls through to the original raw-HTML round-trip so the cascade
is a strict upgrade.

Output is converted into :class:`JobPostingDTO` with
``source_channel="html_llm_extract"`` so downstream readers can tell
LLM-extracted rows from deterministic ones at query time.
"""

from __future__ import annotations

from datetime import UTC, datetime
import logging
from typing import TYPE_CHECKING
from uuid import uuid4

import httpx

from core.agents.adapters.web_search import SupportsExtract
from core.agents.extraction.html_normalize import normalize
from core.agents.models import JobPostingStatus, JobWorkType
from core.agents.probes.schemas import ExtractedPosting, ExtractHtmlInput
from core.agents.schemas import (
    CompanyDTO,
    JobPostingDTO,
    JobPostingProvenanceDTO,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from core.agents.adapters.web_search import WebSearchTool
    from core.agents.audit_log import AuditLog
    from core.agents.probes.extract_custom_html import ExtractCustomHtmlProbe
    from core.llm.backends.openrouter import OpenRouterBackend


log = logging.getLogger(__name__)

_TIMEOUT = httpx.Timeout(20.0, connect=5.0)

_WORK_TYPE_MAP = {
    "remote": JobWorkType.REMOTE,
    "hybrid": JobWorkType.HYBRID,
    "onsite": JobWorkType.ONSITE,
    "unknown": JobWorkType.UNKNOWN,
}


def _posting_to_dto(
    posting: ExtractedPosting,
    *,
    company: CompanyDTO,
    now: datetime,
) -> JobPostingDTO:
    """Convert one ``ExtractedPosting`` into a :class:`JobPostingDTO`."""
    external_id = posting.apply_url.rsplit("/", 1)[-1] or posting.apply_url
    return JobPostingDTO(
        uuid=uuid4(),
        company=company,
        external_id=external_id[:200],
        source_channel="html_llm_extract",
        role_title=posting.role_title[:500],
        role_location=posting.location,
        work_type=_WORK_TYPE_MAP.get(posting.work_type, JobWorkType.UNKNOWN),
        description_text=posting.description,
        apply_url=posting.apply_url[:2000],
        posted_date=None,
        first_seen_ts=now,
        last_verified_ts=now,
        status=JobPostingStatus.LIVE,
        provenance=JobPostingProvenanceDTO(),
    )


async def _tavily_markdown(
    tool: WebSearchTool | None,
    url: str,
    *,
    audit: AuditLog | None = None,
) -> str | None:
    """Return Tavily-extracted markdown for ``url`` or ``None``.

    Isolated so the cascade entry stays tidy; any exception from the
    adapter is swallowed — Tavily is optional enrichment, never load-
    bearing. T-507 step C: every decision emits a structured audit
    event so operators can diagnose why Tavily did or did not fire.
    """
    from core.agents.config import TavilySkipReason
    from core.agents.tavily_gate import emit_called, emit_skipped

    if tool is None:
        await emit_skipped(
            audit,
            reason=TavilySkipReason.NO_KEY,
            site="path_d",
        )
        return None
    if not isinstance(tool, SupportsExtract):
        await emit_skipped(
            audit,
            reason=TavilySkipReason.FEATURE_FLAG_OFF,
            site="path_d",
            extra={"hint": "tool_lacks_extract_capability"},
        )
        return None
    await emit_called(audit, site="path_d")
    try:
        payload = await tool.extract(url)
    except Exception as exc:  # graceful degrade — adapter already logs
        log.debug("path_d: tavily extract raised url=%s err=%s", url, exc)
        await emit_skipped(
            audit,
            reason=TavilySkipReason.RATE_LIMIT,
            site="path_d",
            extra={"error": type(exc).__name__},
        )
        return None
    if not payload:
        return None
    markdown = payload.get("markdown") or payload.get("raw_content")
    if not isinstance(markdown, str) or not markdown.strip():
        return None
    return markdown


async def extract_via_llm(
    company: CompanyDTO,
    *,
    probe: ExtractCustomHtmlProbe,
    backend: OpenRouterBackend,
    session: AsyncSession,
    client: httpx.AsyncClient,
    audit: AuditLog | None = None,
    max_chars: int = 30_000,
    tool: WebSearchTool | None = None,
) -> list[JobPostingDTO]:
    """Fetch + normalize + probe the careers page. Empty list on failure.

    When ``tool`` satisfies :class:`SupportsExtract`, Tavily's ``/extract``
    is tried first; its markdown (already de-JS-ed, already truncated by
    Tavily's own extractor) is fed to the LLM probe instead of the raw
    HTML. On any Tavily miss, the path falls back to the original
    GET + ``normalize`` round-trip so agents without a Tavily key see
    identical behaviour.

    Args:
        company: Target company DTO.
        probe: Instantiated :class:`ExtractCustomHtmlProbe` (A-08).
        backend: Shared OpenRouter backend chain.
        session: Caller-owned async session for the ``agent_probes``
            cache write.
        client: Shared async HTTP client for the careers-page GET.
        audit: Optional audit-log writer for probe fallbacks.
        max_chars: Upper bound on the normalized HTML length passed to
            the probe (default 30k per blueprint §7.1).
        tool: Optional :class:`WebSearchTool` used to pre-clean the
            careers page via Tavily ``/extract`` before handing it to
            the probe.

    Returns:
        Zero or more :class:`JobPostingDTO` — one per LLM-extracted
        posting. An empty list indicates probe outage, empty page, or
        failed fetch.
    """
    if not company.careers_url:
        return []

    # Preferred path: Tavily-cleaned markdown. Only drop to raw HTML when
    # the tool is absent or returned nothing usable.
    tavily_markdown = await _tavily_markdown(
        tool,
        company.careers_url,
        audit=audit,
    )
    if tavily_markdown is not None:
        normalized = tavily_markdown[:max_chars]
    else:
        try:
            resp = await client.get(
                company.careers_url,
                timeout=_TIMEOUT,
                follow_redirects=True,
            )
        except httpx.HTTPError as exc:
            log.info(
                "path_d: careers fetch failed url=%s err=%s",
                company.careers_url,
                exc,
            )
            return []
        if resp.status_code >= 400:
            return []
        normalized = normalize(resp.text, max_chars=max_chars)
    if not normalized:
        return []

    inputs = ExtractHtmlInput(
        html=normalized,
        company_name=company.name_canonical,
        company_domain=company.domain,
        careers_url=company.careers_url,
    )
    output = await probe(
        inputs=inputs,
        backend=backend,
        session=session,
        audit=audit,
    )
    if not output.postings:
        return []
    now = datetime.now(UTC)
    return [_posting_to_dto(p, company=company, now=now) for p in output.postings]


__all__ = ("extract_via_llm",)
