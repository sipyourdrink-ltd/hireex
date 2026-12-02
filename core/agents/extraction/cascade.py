"""Extraction cascade orchestrator (A-11, blueprint §5).

Drives the A → B → C → D cascade:

1. **Path A — ATS API** (:mod:`path_a_ats`) — cheapest, structured, free.
2. **Path B — schema.org** (:mod:`path_b_schema_org`) — free, structured.
3. **Path C — HTML heuristic** (:mod:`path_c_html_heuristic`) — free,
   deterministic, confidence-gated.
4. **Path D — LLM probe** (:mod:`path_d_llm`) — token-cost last resort.

Before Path A, an :class:`ATSFingerprint` is detected (once per company
lifetime) and written back onto the :class:`CompanyDTO`. Every stage
writes an ``agent_audit_entries`` row with
``event='extraction_path_<letter>_<outcome>'`` so operators can replay
which path fired per cycle.
"""

from __future__ import annotations

from dataclasses import dataclass
import logging
from typing import TYPE_CHECKING, Literal

import httpx

from core.agents.extraction.fingerprint import ATSFingerprint, detect_ats
from core.agents.extraction.path_a_ats import ATSAPIError, fetch_ats_postings
from core.agents.extraction.path_b_schema_org import extract_schema_org
from core.agents.extraction.path_c_html_heuristic import (
    extract_html_heuristic,
)
from core.agents.extraction.path_d_llm import extract_via_llm
from core.agents.schemas import CompanyDTO, JobPostingDTO

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from core.agents.audit_log import AuditLog
    from core.agents.probes.extract_custom_html import ExtractCustomHtmlProbe
    from core.llm.backends.openrouter import OpenRouterBackend


log = logging.getLogger(__name__)

Outcome = Literal["hit", "miss", "error", "skip"]


@dataclass(frozen=True, slots=True)
class PathReport:
    """One-stage outcome — surfaced to the coordinator for telemetry."""

    path: Literal["A", "B", "C", "D"]
    outcome: Outcome
    emitted: int


async def _audit(
    audit: AuditLog | None,
    *,
    path: str,
    outcome: str,
    company: CompanyDTO,
    extra: dict[str, object] | None = None,
) -> None:
    """Write an ``extraction_path_<letter>_<outcome>`` audit row."""
    if audit is None:
        return
    ref_ids: dict[str, object] = {
        "path": path,
        "outcome": outcome,
        "company_domain": company.domain,
        "company_uuid": str(company.uuid),
    }
    if extra:
        ref_ids.update(extra)
    try:
        await audit.write(
            event=f"extraction_path_{path.lower()}_{outcome}",
            ref_ids=ref_ids,
        )
    except Exception:
        # An audit-writer failure must never block extraction progress.
        log.exception("extraction cascade: audit write failed")


def _apply_fingerprint(company: CompanyDTO, fp: ATSFingerprint) -> CompanyDTO:
    """Return ``company`` with ``ats`` populated from ``fp``.

    ``CompanyDTO`` is a pydantic BaseModel — ``model_copy`` returns a
    new instance instead of mutating the caller's.
    """
    return company.model_copy(
        update={"ats": {"provider": fp.provider, "slug": fp.slug}},
    )


def _ats_from_company(company: CompanyDTO) -> ATSFingerprint | None:
    """Convert ``company.ats`` (JSONB dict) into an :class:`ATSFingerprint`."""
    ats = company.ats
    if not isinstance(ats, dict):
        return None
    provider = ats.get("provider")
    slug = ats.get("slug")
    if isinstance(provider, str) and isinstance(slug, str) and provider and slug:
        return ATSFingerprint(provider=provider, slug=slug)  # type: ignore[arg-type]
    return None


class ExtractionCascade:
    """§5 A→B→C→D orchestrator with ATS fingerprinting + audit emission."""

    def __init__(self) -> None:
        """Stateless — the cascade carries no instance state of its own."""

    async def extract(
        self,
        company: CompanyDTO,
        *,
        probe: ExtractCustomHtmlProbe,
        backend: OpenRouterBackend,
        session: AsyncSession,
        client: httpx.AsyncClient,
        audit: AuditLog | None = None,
    ) -> list[JobPostingDTO]:
        """Run the cascade for ``company`` and return extracted DTOs.

        Args:
            company: Target company — mutated (via ``model_copy``) when
                a fresh fingerprint is detected; caller should re-bind.
            probe: Instantiated :class:`ExtractCustomHtmlProbe` for
                Path D.
            backend: Shared OpenRouter backend.
            session: Async DB session for the probe cache writes.
            client: Shared async HTTP client.
            audit: Optional audit-log writer.

        Returns:
            First non-empty path's DTOs. Empty list if all four paths
            fail.
        """
        current = company
        fingerprint = _ats_from_company(current)
        if fingerprint is None:
            try:
                fingerprint = await detect_ats(
                    current.domain,
                    client=client,
                    careers_url_hint=current.careers_url,
                )
            except Exception:
                log.exception("extraction cascade: fingerprint failed")
                fingerprint = None
            if fingerprint is not None:
                current = _apply_fingerprint(current, fingerprint)

        # Path A — ATS API.
        if fingerprint is not None:
            try:
                postings = await fetch_ats_postings(
                    current,
                    fingerprint,
                    client=client,
                )
            except ATSAPIError as exc:
                await _audit(
                    audit,
                    path="A",
                    outcome="error",
                    company=current,
                    extra={"cause": exc.cause},
                )
                log.warning(
                    "cascade: path A error company=%s err=%s",
                    current.domain,
                    exc,
                )
            else:
                if postings:
                    await _audit(
                        audit,
                        path="A",
                        outcome="hit",
                        company=current,
                        extra={"count": len(postings)},
                    )
                    return postings
                await _audit(
                    audit,
                    path="A",
                    outcome="miss",
                    company=current,
                )

        # Path B — schema.org.
        try:
            postings = await extract_schema_org(current, client=client)
        except Exception:
            postings = []
            await _audit(audit, path="B", outcome="error", company=current)
            log.exception("cascade: path B error company=%s", current.domain)
        if postings:
            await _audit(
                audit,
                path="B",
                outcome="hit",
                company=current,
                extra={"count": len(postings)},
            )
            return postings
        await _audit(audit, path="B", outcome="miss", company=current)

        # Path C — HTML heuristic.
        try:
            postings = await extract_html_heuristic(current, client=client)
        except Exception:
            postings = []
            await _audit(audit, path="C", outcome="error", company=current)
            log.exception("cascade: path C error company=%s", current.domain)
        if postings:
            await _audit(
                audit,
                path="C",
                outcome="hit",
                company=current,
                extra={"count": len(postings)},
            )
            return postings
        await _audit(audit, path="C", outcome="miss", company=current)

        # Path D — LLM probe.
        try:
            postings = await extract_via_llm(
                current,
                probe=probe,
                backend=backend,
                session=session,
                client=client,
                audit=audit,
            )
        except Exception:
            await _audit(audit, path="D", outcome="error", company=current)
            log.exception("cascade: path D error company=%s", current.domain)
            return []
        outcome: Outcome = "hit" if postings else "miss"
        await _audit(
            audit,
            path="D",
            outcome=outcome,
            company=current,
            extra={"count": len(postings)},
        )
        return postings


__all__ = ("ExtractionCascade", "PathReport")
