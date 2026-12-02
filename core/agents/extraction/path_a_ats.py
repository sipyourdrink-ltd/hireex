"""Path A — ATS provider APIs (A-11, blueprint §5.1).

Cheapest / most-structured extraction. Given a known ATS fingerprint we
hit the provider's public JSON endpoint and convert rows into
:class:`JobPostingDTO`. Parsers from :mod:`core.sources.ats_direct.parsers`
do the heavy field mapping so the two ingest paths (cron-driven
``ats_direct`` and agent-driven cascade) stay bit-identical on
canonical fields.

Contract:

* ``200`` → list of DTOs (possibly empty if the board is empty).
* ``404`` / any 4xx / connection error → raises :class:`ATSAPIError`
  so the cascade can fall through to Path B.
* ``5xx`` → also :class:`ATSAPIError`; retries are the caller's job.
"""

from __future__ import annotations

from datetime import UTC, datetime
import logging
from typing import TYPE_CHECKING, Any
from uuid import uuid4

import httpx

from core.agents.models import JobPostingStatus, JobWorkType
from core.agents.schemas import (
    CompanyDTO,
    JobPostingDTO,
    JobPostingProvenanceDTO,
)
from core.sources.ats_direct.parsers import (
    parse_ashby_job,
    parse_greenhouse_job,
    parse_lever_job,
    parse_workable_job,
)

if TYPE_CHECKING:
    from core.agents.extraction.fingerprint import ATSFingerprint


log = logging.getLogger(__name__)

_TIMEOUT = httpx.Timeout(20.0, connect=5.0)


class ATSAPIError(RuntimeError):
    """Raised when the ATS endpoint is unreachable or returns 4xx/5xx.

    The cascade catches this to fall through to Path B. It is *not*
    raised on an empty ``jobs`` array — an empty board is a valid
    200 and returns an empty DTO list.
    """

    def __init__(self, *, provider: str, slug: str, cause: str) -> None:
        """Bind provider identity for audit logging."""
        super().__init__(
            f"ATS API error provider={provider} slug={slug}: {cause}",
        )
        self.provider = provider
        self.slug = slug
        self.cause = cause


# ---------------------------------------------------------------------- #
# Endpoint URL builders.
# ---------------------------------------------------------------------- #


def _endpoint(provider: str, slug: str) -> str:
    """Return the public JSON endpoint for ``(provider, slug)``."""
    if provider == "greenhouse":
        return f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true"
    if provider == "lever":
        return f"https://api.lever.co/v0/postings/{slug}?mode=json"
    if provider == "ashby":
        return (
            f"https://api.ashbyhq.com/posting-api/job-board/{slug}"
            "?includeCompensation=true"
        )
    if provider == "workable":
        return f"https://{slug}.workable.com/spi/v3/jobs"
    if provider == "smartrecruiters":
        return f"https://api.smartrecruiters.com/v1/companies/{slug}/postings"
    raise ValueError(f"unsupported ATS provider: {provider}")


# ---------------------------------------------------------------------- #
# Row → DTO helpers.
# ---------------------------------------------------------------------- #


def _work_type_from_raw(raw: Any) -> JobWorkType:
    """Coerce the parser's ``WorkType`` enum value into ``JobWorkType``."""
    v = getattr(raw, "value", raw)
    if isinstance(v, str):
        lowered = v.lower()
        if lowered == "remote":
            return JobWorkType.REMOTE
        if lowered == "hybrid":
            return JobWorkType.HYBRID
        if lowered == "onsite":
            return JobWorkType.ONSITE
    return JobWorkType.UNKNOWN


def _dto_from_parsed(
    *,
    parsed: dict,
    company: CompanyDTO,
    provider: str,
    now: datetime,
) -> JobPostingDTO:
    """Convert a ``parse_*_job`` canonical dict into a ``JobPostingDTO``."""
    return JobPostingDTO(
        uuid=uuid4(),
        company=company,
        external_id=str(parsed.get("external_id") or "")[:200] or "unknown",
        source_channel=f"ats_{provider}",
        role_title=(parsed.get("role_title") or "Unknown role")[:500],
        role_location=(parsed.get("role_location") or None),
        work_type=_work_type_from_raw(parsed.get("work_type")),
        description_text=parsed.get("role_description") or None,
        apply_url=(parsed.get("job_posting_url") or company.careers_url or "")[:2000]
        or "https://example.invalid/unknown",
        posted_date=parsed.get("posting_date"),
        first_seen_ts=now,
        last_verified_ts=now,
        status=JobPostingStatus.LIVE,
        provenance=JobPostingProvenanceDTO(),
    )


# ---------------------------------------------------------------------- #
# Inline parsers for providers with no ats_direct sibling yet.
# ---------------------------------------------------------------------- #


def _parse_smartrecruiters_job(raw: dict, *, company_slug: str) -> dict:
    """Normalize one SmartRecruiters ``/v1/.../postings`` row.

    The public API returns ``{"content": [...], "offset", "limit",
    "totalFound"}``. Each content row has ``id``, ``name``, ``location``
    (dict with ``city``/``region``/``country``/``remote``), ``releasedDate``,
    ``jobAd`` (dict with ``sections`` → HTML blocks), and ``ref``.
    """
    job_id = str(raw.get("id") or raw.get("refNumber") or "")
    loc = raw.get("location") or {}
    location_name = ""
    if isinstance(loc, dict):
        parts = [loc.get("city"), loc.get("region"), loc.get("country")]
        location_name = ", ".join(p for p in parts if p)
        if loc.get("remote"):
            location_name = (location_name + ", Remote").strip(", ")
    job_ad = raw.get("jobAd") or {}
    description = ""
    if isinstance(job_ad, dict):
        sections = job_ad.get("sections") or {}
        if isinstance(sections, dict):
            description = "\n".join(
                str(v.get("text") or "")
                for v in sections.values()
                if isinstance(v, dict)
            )
    url = (
        raw.get("applyUrl")
        or raw.get("ref")
        or (
            f"https://careers.smartrecruiters.com/{company_slug}/{job_id}"
            if job_id
            else ""
        )
    )
    posted = raw.get("releasedDate") or raw.get("createdOn")
    posted_dt: datetime | None = None
    if isinstance(posted, str):
        try:
            posted_dt = datetime.fromisoformat(posted.replace("Z", "+00:00"))
        except ValueError:
            posted_dt = None
    work_type_val: str
    loc_is_remote = isinstance(loc, dict) and loc.get("remote")
    if loc_is_remote or "remote" in location_name.lower():
        work_type_val = "remote"
    elif "hybrid" in location_name.lower():
        work_type_val = "hybrid"
    elif location_name:
        work_type_val = "onsite"
    else:
        work_type_val = "unknown"
    return {
        "external_id": job_id,
        "role_title": (raw.get("name") or "").strip(),
        "company_title": company_slug,
        "role_location": location_name or "Unspecified",
        "role_description": description,
        "job_posting_url": url,
        "posting_date": posted_dt,
        "work_type": work_type_val,
        "source": "smartrecruiters",
        "raw_payload": raw,
    }


# ---------------------------------------------------------------------- #
# Top-level dispatch.
# ---------------------------------------------------------------------- #


def _rows_from_payload(provider: str, payload: Any) -> list[dict]:
    """Return the raw-row list for ``provider`` out of a JSON payload."""
    if provider == "lever":
        return payload if isinstance(payload, list) else []
    if not isinstance(payload, dict):
        return []
    if provider == "smartrecruiters":
        return payload.get("content") or []
    if provider == "workable":
        # ``/spi/v3/jobs`` returns ``{"results": [...], "next_page_token"}``.
        return payload.get("results") or payload.get("jobs") or []
    return payload.get("jobs") or []


def _parse_row(provider: str, row: dict, *, slug: str) -> dict:
    """Dispatch to the correct parser for ``provider``."""
    if provider == "greenhouse":
        return parse_greenhouse_job(row, company_slug=slug)
    if provider == "lever":
        return parse_lever_job(row, company_slug=slug)
    if provider == "ashby":
        return parse_ashby_job(row, company_slug=slug)
    if provider == "workable":
        return parse_workable_job(row, company_slug=slug)
    if provider == "smartrecruiters":
        return _parse_smartrecruiters_job(row, company_slug=slug)
    raise ValueError(f"unsupported ATS provider: {provider}")


async def fetch_ats_postings(
    company: CompanyDTO,
    fingerprint: ATSFingerprint,
    *,
    client: httpx.AsyncClient,
) -> list[JobPostingDTO]:
    """Fetch + parse one ATS board into ``list[JobPostingDTO]``.

    Args:
        company: Target company DTO; used to populate ``company`` on
            every emitted DTO.
        fingerprint: Previously-detected :class:`ATSFingerprint`.
        client: Shared async HTTP client. Caller owns the lifecycle.

    Returns:
        Zero or more :class:`JobPostingDTO`. Empty list on a valid
        200 with no jobs.

    Raises:
        ATSAPIError: on 4xx / 5xx / network error.
    """
    url = _endpoint(fingerprint.provider, fingerprint.slug)
    try:
        resp = await client.get(
            url,
            timeout=_TIMEOUT,
            headers={"Accept": "application/json"},
        )
    except httpx.HTTPError as exc:
        raise ATSAPIError(
            provider=fingerprint.provider,
            slug=fingerprint.slug,
            cause=f"network: {exc!r}",
        ) from exc

    if resp.status_code >= 400:
        raise ATSAPIError(
            provider=fingerprint.provider,
            slug=fingerprint.slug,
            cause=f"HTTP {resp.status_code}",
        )

    try:
        payload = resp.json()
    except ValueError as exc:
        raise ATSAPIError(
            provider=fingerprint.provider,
            slug=fingerprint.slug,
            cause=f"invalid JSON: {exc!r}",
        ) from exc

    rows = _rows_from_payload(fingerprint.provider, payload)
    now = datetime.now(UTC)
    out: list[JobPostingDTO] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        try:
            parsed = _parse_row(
                fingerprint.provider,
                row,
                slug=fingerprint.slug,
            )
        except Exception:
            log.exception(
                "path_a: row parse failed provider=%s slug=%s",
                fingerprint.provider,
                fingerprint.slug,
            )
            continue
        out.append(
            _dto_from_parsed(
                parsed=parsed,
                company=company,
                provider=fingerprint.provider,
                now=now,
            ),
        )
    return out


__all__ = (
    "ATSAPIError",
    "fetch_ats_postings",
)
