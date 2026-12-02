"""Per-source item parsers for the remote-RSS adapter package.

Each ``parse_*`` callable maps one provider row / feed entry to the
canonical job dict consumed by the ingest pipeline. No network, no
I/O — pure transformation, safe to call from threads.

Canonical keys produced:
    external_id, role_title, company_title, role_location,
    role_description, job_posting_url, posting_date, work_type,
    source, raw_payload.
"""

from __future__ import annotations

from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
import hashlib
import re
from typing import Any


def _to_utc_datetime(value: Any) -> Any:
    """Best-effort coerce a date-ish value to a tz-aware ``datetime``.

    RemoteOK emits ISO-8601 strings; WWR (via feedparser) emits RFC-822.
    The ``JobListing.ensure_timezone_aware`` validator drops anything
    that isn't already ``datetime`` (bug hunt A #3), so parse here.
    """
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if isinstance(value, (int, float)) and value > 0:
        # RemoteOK occasionally ships a unix epoch.
        try:
            return datetime.fromtimestamp(float(value), tz=UTC)
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(value, str):
        s = value.strip()
        if not s:
            return None
        # Try ISO-8601 first (RemoteOK).
        try:
            dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
            return dt if dt.tzinfo else dt.replace(tzinfo=UTC)
        except ValueError:
            pass
        # Fall back to RFC-822 (WWR RSS).
        try:
            dt = parsedate_to_datetime(s)
        except (TypeError, ValueError):
            return None
        if dt is None:
            return None
        return dt if dt.tzinfo else dt.replace(tzinfo=UTC)
    return None


# WWR sometimes formats titles as "Company Name: Senior Engineer".
# First ':' followed by whitespace is the split boundary; colons inside
# the role title ("Engineer: AI/ML") are preserved because we only split
# once.
_WWR_TITLE_SPLIT = re.compile(r":\s+")


def strip_html(html: str) -> str:
    """Return plain-text content of an HTML fragment.

    MT-544 lifted the canonical impl into ``core.utils.html.strip_html``
    so ATS-direct parsers can share it. This wrapper keeps the existing
    public symbol stable for any out-of-tree caller.
    """
    from core.utils.html import strip_html as _shared

    return _shared(html)


def parse_remoteok_item(row: dict[str, Any]) -> dict[str, Any]:
    """Map one RemoteOK JSON row to the canonical job dict.

    RemoteOK uses ``id``/``position``/``company``/``location``/``tags``/
    ``description``/``url``/``apply_url``/``date`` keys. ``description``
    is HTML and is stripped with ``strip_html``. ``job_posting_url``
    prefers ``url`` (the job's own remoteok.com page) over ``apply_url``
    so each listing links back to Remote OK, as its API terms require.
    """
    rid = row.get("id")
    url = row.get("url") or row.get("apply_url") or ""
    posting_date = _to_utc_datetime(row.get("date") or row.get("epoch"))
    return {
        "external_id": f"remoteok:{rid}",
        "role_title": row.get("position") or "",
        "company_title": row.get("company") or "",
        "role_location": row.get("location") or "Remote",
        "role_description": strip_html(row.get("description") or ""),
        "job_posting_url": url,
        "posting_date": posting_date,
        "work_type": "remote",
        "source": "remoteok",
        "raw_payload": row,
    }


def _sanitize_feedparser_payload(raw: dict[str, Any]) -> dict[str, Any]:
    """Drop / stringify feedparser fields that aren't JSONB-safe.

    feedparser attaches parsed date tuples (``published_parsed``,
    ``updated_parsed``) as ``time.struct_time``. asyncpg currently
    serializes them as JSON arrays, but the struct leaks parser
    internals into the audit row and trips up downstream consumers that
    expect native types. Coerce to an ISO-8601 string when possible and
    drop anything still non-serializable.
    """
    import time

    out: dict[str, Any] = {}
    for k, v in raw.items():
        if isinstance(v, time.struct_time):
            try:
                out[k] = time.strftime("%Y-%m-%dT%H:%M:%SZ", v)
            except (TypeError, ValueError):
                continue
            continue
        # Cheap JSON-serializability probe: primitives + common containers
        # round-trip; anything else gets stringified so the row still saves.
        if isinstance(v, (str, int, float, bool)) or v is None:
            out[k] = v
        elif isinstance(v, (list, tuple)):
            out[k] = list(v)
        elif isinstance(v, dict):
            out[k] = v
        else:
            out[k] = str(v)
    return out


def parse_wwr_item(entry: Any) -> dict[str, Any]:
    """Map one WWR RSS ``feedparser`` entry to the canonical job dict.

    WWR has no stable id — we synthesise ``external_id`` from a
    truncated SHA-1 of the canonical link. Titles occasionally arrive
    as ``"Company: Role"``; when that prefix is detectable we split it
    into ``company_title`` and ``role_title``, otherwise the whole
    string stays as the title.
    """
    link = entry.get("link") or ""
    title = (entry.get("title") or "").strip()
    company = ""
    role_title = title
    if title:
        parts = _WWR_TITLE_SPLIT.split(title, 1)
        if len(parts) == 2 and parts[0].strip() and parts[1].strip():
            company, role_title = parts[0].strip(), parts[1].strip()
    summary_html = entry.get("summary") or entry.get("description") or ""
    # Derive a stable external_id. Prefer link; when link is missing, fall
    # back to title+published hash. Previously an empty link hashed every
    # row to the *same* digest, collapsing entire batches to 1 row post-
    # in-batch-dedup. Guid is also honoured when present.
    guid = entry.get("id") or entry.get("guid") or ""
    id_source = link or guid or f"{title}|{entry.get('published') or ''}"
    external_id = f"wwr:{hashlib.sha1(id_source.encode('utf-8')).hexdigest()[:16]}"
    # feedparser entries are FeedParserDict objects; cast to plain dict
    # for JSONB persistence. Falls back to the source mapping if the
    # dict() cast fails (e.g. entries without __dict__-like semantics).
    try:
        raw_payload: dict[str, Any] = _sanitize_feedparser_payload(dict(entry))
    except Exception:
        raw_payload = {
            k: entry.get(k) for k in ("title", "link", "summary", "published")
        }
    return {
        "external_id": external_id,
        "role_title": role_title,
        "company_title": company,
        "role_location": "Remote",
        "role_description": strip_html(summary_html),
        "job_posting_url": link,
        "posting_date": _to_utc_datetime(entry.get("published")),
        "work_type": "remote",
        "source": "wwr",
        "raw_payload": raw_payload,
    }
