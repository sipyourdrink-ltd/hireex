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
from typing import Any

from domain.remoteok import posting_url


def _to_utc_datetime(value: Any) -> Any:
    """Best-effort coerce a date-ish value to a tz-aware ``datetime``.

    RemoteOK emits ISO-8601 strings; RFC-822 is accepted as a fallback.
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
        # Fall back to RFC-822.
        try:
            dt = parsedate_to_datetime(s)
        except (TypeError, ValueError):
            return None
        if dt is None:
            return None
        return dt if dt.tzinfo else dt.replace(tzinfo=UTC)
    return None


def strip_html(html: str) -> str:
    """Return plain-text content of an HTML fragment.

    MT-544 lifted the canonical impl into ``core.utils.html.strip_html``
    so ATS-direct parsers can share it. This wrapper keeps the existing
    public symbol stable for any out-of-tree caller.
    """
    from core.utils.html import strip_html as _shared

    return _shared(html)


def parse_remoteok_item(row: dict[str, Any]) -> dict[str, Any] | None:
    """Map one RemoteOK JSON row to the canonical job dict.

    RemoteOK uses ``id``/``position``/``company``/``location``/``tags``/
    ``description``/``url``/``apply_url``/``date`` keys. ``description``
    is HTML and is stripped with ``strip_html``. Skip rows without a Remote OK
    posting link, even when the employer supplies an application URL.
    """
    url = posting_url(row.get("url"))
    if url is None:
        return None
    rid = row.get("id")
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
