"""Per-ATS JSON → canonical-dict parsers.

Each parser converts one raw job object from an ATS public endpoint
into the canonical dict the ``JobListing`` model consumes. The
canonical keys::

    external_id      -> str, unique within (source, slug)
    role_title       -> str
    company_title    -> str   (we use the board slug as a stable fallback)
    role_location    -> str
    role_description -> str   (HTML or plain; the scoring pipeline
                                strips markup downstream)
    job_posting_url  -> str
    posting_date     -> datetime | None (UTC-aware)
    work_type        -> WorkType
    source           -> str   (one of greenhouse/lever/ashby/workable)
    raw_payload      -> dict  (original JSON row, for audit)

Location-to-WorkType mapping is deliberately simple: substring match
on "remote" / "hybrid" in whichever location string the ATS exposes.
Downstream LLM enrichment refines the signal further.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from core.db.models import WorkType
from core.utils.html import strip_html


def _parse_iso(value: Any) -> datetime | None:
    """Parse an ISO-8601 timestamp into a UTC-aware datetime.

    Accepts a trailing ``Z`` for UTC. Returns ``None`` when the input
    is falsy or malformed.
    """
    if not value or not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt


def _parse_epoch_ms(value: Any) -> datetime | None:
    """Parse an epoch-millisecond integer into a UTC-aware datetime."""
    if value is None:
        return None
    try:
        return datetime.fromtimestamp(int(value) / 1000, tz=UTC)
    except (TypeError, ValueError, OSError):
        return None


def _infer_work_type(*parts: str | None) -> WorkType:
    """Cheap substring-based work-type inference from location strings."""
    joined = " ".join(p for p in parts if p).lower()
    if not joined:
        return WorkType.UNKNOWN
    if "remote" in joined:
        return WorkType.REMOTE
    if "hybrid" in joined:
        return WorkType.HYBRID
    return WorkType.ONSITE


def parse_greenhouse_job(raw: dict, *, company_slug: str) -> dict:
    """Normalize one Greenhouse ``boards-api`` job row.

    Greenhouse payload shape::

        {"id": 1234, "title": "...", "absolute_url": "...",
         "content": "<p>...</p>", "updated_at": "...",
         "location": {"name": "..."}, "departments": [...], ...}

    ``content`` is HTML for every observed Greenhouse board; MT-544
    strips it to plaintext at the parser boundary so XSS / prompt-
    injection cannot reach the LLM scorer or any FE rendering path.
    """
    job_id = str(raw.get("id") or "")
    location_obj = raw.get("location") or {}
    location_name = location_obj.get("name") if isinstance(location_obj, dict) else ""
    # Synthesize a canonical URL when absolute_url is missing — keeps the
    # row from getting rejected by JobListing's URL validator (bug A #5).
    url = raw.get("absolute_url") or (
        f"https://boards.greenhouse.io/{company_slug}/jobs/{job_id}" if job_id else ""
    )
    return {
        "external_id": job_id,
        "role_title": (raw.get("title") or "").strip(),
        "company_title": company_slug,
        "role_location": (location_name or "").strip() or "Unspecified",
        "role_description": strip_html(raw.get("content") or ""),
        "job_posting_url": url,
        "posting_date": _parse_iso(raw.get("updated_at")),
        "work_type": _infer_work_type(location_name),
        "source": "greenhouse",
        "raw_payload": raw,
    }


def parse_lever_job(raw: dict, *, company_slug: str) -> dict:
    """Normalize one Lever ``/v0/postings`` job row.

    Lever payload shape (abbrev)::

        {"id": "...", "text": "...", "hostedUrl": "...",
         "description": "<p>...</p>", "descriptionPlain": "...",
         "categories": {"location": "...", "team": "...",
                        "commitment": "Full-time"},
         "createdAt": 1710000000000}
    """
    categories = raw.get("categories") or {}
    location_name = categories.get("location") or ""
    commitment = categories.get("commitment") or ""
    # MT-544: prefer plaintext `descriptionPlain` when available; fall
    # back to stripping the HTML `description`. Either branch lands a
    # plaintext string in the canonical dict.
    description = raw.get("descriptionPlain") or strip_html(
        raw.get("description") or "",
    )
    job_id = str(raw.get("id") or "")
    url = (
        raw.get("hostedUrl")
        or raw.get("applyUrl")
        or (f"https://jobs.lever.co/{company_slug}/{job_id}" if job_id else "")
    )
    return {
        "external_id": job_id,
        "role_title": (raw.get("text") or "").strip(),
        "company_title": company_slug,
        "role_location": (location_name or "").strip() or "Unspecified",
        "role_description": description,
        "job_posting_url": url,
        "posting_date": _parse_epoch_ms(raw.get("createdAt")),
        "work_type": _infer_work_type(location_name, commitment),
        "source": "lever",
        "raw_payload": raw,
    }


def parse_ashby_job(raw: dict, *, company_slug: str) -> dict:
    """Normalize one Ashby posting row from their ``posting-api`` board.

    Ashby payload shape::

        {"id": "...", "title": "...", "departmentName": "...",
         "locationName": "...", "employmentType": "FullTime",
         "descriptionPlain": "...", "descriptionHtml": "...",
         "jobUrl": "...", "publishedAt": "2025-..."}
    """
    location_name = raw.get("locationName") or ""
    # MT-544: prefer Ashby's already-clean descriptionPlain over the
    # HTML variant; only strip when the plain field is absent.
    description = raw.get("descriptionPlain") or strip_html(
        raw.get("descriptionHtml") or "",
    )
    job_id = str(raw.get("id") or "")
    url = raw.get("jobUrl") or (
        f"https://jobs.ashbyhq.com/{company_slug}/{job_id}" if job_id else ""
    )
    return {
        "external_id": job_id,
        "role_title": (raw.get("title") or "").strip(),
        "company_title": company_slug,
        "role_location": (location_name or "").strip() or "Unspecified",
        "role_description": description,
        "job_posting_url": url,
        "posting_date": _parse_iso(raw.get("publishedAt")),
        "work_type": _infer_work_type(location_name, raw.get("employmentType")),
        "source": "ashby",
        "raw_payload": raw,
    }


def parse_workable_job(raw: dict, *, company_slug: str) -> dict:
    """Normalize one Workable widget job row.

    Workable widget payload is undocumented and varies; observed keys::

        {"id": "...", "shortcode": "ABC123", "title": "...",
         "full_title": "...", "description": "...", "location": {...},
         "state": "published", "created_at": "2025-...",
         "url": "...", "application_url": "..."}

    We synthesize a canonical URL from the shortcode when the payload
    omits ``url`` / ``application_url``.
    """
    location_obj = raw.get("location") or {}
    location_name = ""
    if isinstance(location_obj, dict):
        parts = [
            location_obj.get("city"),
            location_obj.get("region"),
            location_obj.get("country"),
        ]
        location_name = ", ".join(p for p in parts if p)

    telecommuting = bool(raw.get("telecommuting") or raw.get("remote"))
    shortcode = raw.get("shortcode") or raw.get("id") or ""
    url = (
        raw.get("application_url")
        or raw.get("url")
        or (
            f"https://apply.workable.com/{company_slug}/j/{shortcode}/"
            if shortcode
            else ""
        )
    )
    # MT-544: Workable's `description` and `full_description` are HTML;
    # strip both to plaintext before persisting.
    description = strip_html(
        raw.get("description") or raw.get("full_description") or "",
    )
    return {
        "external_id": str(shortcode or raw.get("id") or ""),
        "role_title": (raw.get("title") or raw.get("full_title") or "").strip(),
        "company_title": company_slug,
        "role_location": (location_name or "").strip() or "Unspecified",
        "role_description": description,
        "job_posting_url": url,
        "posting_date": _parse_iso(raw.get("created_at") or raw.get("published_on")),
        "work_type": (
            WorkType.REMOTE if telecommuting else _infer_work_type(location_name)
        ),
        "source": "workable",
        "raw_payload": raw,
    }
