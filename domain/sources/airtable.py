"""The Airtable shared-view adapter for owner-curated job lists.

A public Airtable shared view has no anonymous CSV or JSON endpoint: reading it
requires the REST API and an API key. The adapter derives the base, view and
table identifiers from the shared-view URL the owner supplied and lists records
through ``api.airtable.com/v0``; it never scrapes the HTML page and never invents
a CSV endpoint. Without a key it refuses with a user-safe instruction instead of
guessing. Field names come from the owner's table, so the columns are matched
case-insensitively and only the documented job-list columns are read.
"""

from __future__ import annotations

import os
import re
from collections.abc import AsyncIterator, Mapping
from datetime import UTC, datetime
from urllib.parse import quote, urlsplit

from domain.sources.base import (
    NO_SALARY,
    FetchRequest,
    RawPosting,
    SourceFailure,
    SourceRefused,
    SourceRuntime,
    identifier_field,
    load_json,
    require_ok,
    text_field,
    web_url,
)

DEFAULT_SHARED_VIEW_URL = (
    "https://airtable.com/appwewqLk7iUY4azc/shrQBuWjXd0YgPqV6/tblnk93ouV3B2ce9b"
)
API_KEY_ENV = "AIRTABLE_API_KEY"
SHARED_VIEW_URL_ENV = "AIRTABLE_SHARED_VIEW_URL"
API_BASE = "https://api.airtable.com/v0"
MAX_PAGE_SIZE = 100
TOKEN_URL = "https://airtable.com/create/tokens"

_SHARED_VIEW = re.compile(
    r"/(app[A-Za-z0-9]{10,24})/(shr[A-Za-z0-9]{10,24})/(tbl[A-Za-z0-9]{10,24})/?$"
)

_TITLE_FIELDS = ("job title", "title", "position", "role")
_COMPANY_FIELDS = ("company name", "company", "employer", "organization")
_URL_FIELDS = ("posting url", "job url", "url", "link", "apply url")
_TAG_FIELDS = ("tags/industries", "tags", "industries", "industry", "categories", "category")
_DATE_FIELDS = ("date", "posted", "posted at", "posted date", "date posted")

_DATE_FORMATS = ("%Y-%m-%d", "%d/%m/%Y", "%m/%d/%Y", "%d/%m/%y", "%m/%d/%y")


def parse_shared_view_url(value: object) -> tuple[str, str, str]:
    """Return ``(base_id, view_id, table_id)`` from an Airtable shared-view URL."""

    if not isinstance(value, str) or not value.strip():
        raise ValueError("airtable shared view URL is required")
    text = value.strip()
    parts = urlsplit(text)
    try:
        port = parts.port
    except ValueError:
        port = -1
    if (
        parts.scheme.casefold() != "https"
        or (parts.hostname or "").casefold() != "airtable.com"
        or port is not None
        or parts.username is not None
        or parts.password is not None
    ):
        raise ValueError("airtable shared view URL is invalid")
    match = _SHARED_VIEW.fullmatch(parts.path)
    if match is None:
        raise ValueError("airtable shared view URL is invalid")
    return match.group(1), match.group(2), match.group(3)


def is_shared_view_url(value: object) -> bool:
    try:
        parse_shared_view_url(value)
    except ValueError:
        return False
    return True


def _text_values(value: object) -> list[str]:
    if isinstance(value, Mapping):
        return []
    if isinstance(value, list):
        collected: list[str] = []
        for entry in value:
            collected.extend(_text_values(entry))
        return collected
    text = text_field(value)
    return [text] if text is not None else []


def _joined_text(value: object) -> str | None:
    values = _text_values(value)
    return ", ".join(values) if values else None


def _url_value(value: object) -> str | None:
    if isinstance(value, Mapping):
        return _url_value(value.get("url"))
    if isinstance(value, list):
        for entry in value:
            found = _url_value(entry)
            if found is not None:
                return found
        return None
    return text_field(value)


def _field(fields: Mapping[str, object], names: tuple[str, ...]) -> object:
    folded = {str(key).strip().casefold(): value for key, value in fields.items()}
    for name in names:
        if name in fields:
            return fields[name]
        if name in folded:
            return folded[name]
    return None


def parse_posted_date(value: object) -> datetime | None:
    """Parse a date column as UTC midnight.

    Airtable date fields are ISO through the API. When the column is text, the
    owner's list uses day-first slash dates; month-first is only used when the
    day-first reading is impossible, so ``8/12/2026`` means 8 December 2026.
    """

    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return None
    if isinstance(value, (int, float)):
        try:
            return datetime.fromtimestamp(float(value), UTC)
        except (OverflowError, OSError, ValueError):
            return None
    text = value.strip()
    if not text:
        return None
    for date_format in _DATE_FORMATS:
        try:
            parsed = datetime.strptime(text, date_format)
        except ValueError:
            continue
        return parsed.replace(tzinfo=UTC)
    return None


class AirtableAdapter:
    source = "airtable"

    def __init__(
        self,
        runtime: SourceRuntime,
        *,
        api_key: str | None = None,
        shared_view_url: str | None = None,
    ) -> None:
        self.runtime = runtime
        key = api_key if api_key is not None else os.environ.get(API_KEY_ENV)
        self._api_key = key.strip() if isinstance(key, str) and key.strip() else None
        url = shared_view_url if shared_view_url is not None else os.environ.get(
            SHARED_VIEW_URL_ENV
        )
        self._shared_view_url = url if isinstance(url, str) and url.strip() else None

    async def fetch(self, request: FetchRequest) -> AsyncIterator[RawPosting]:
        if request.slug is not None:
            raise ValueError("airtable does not accept a board slug")
        if request.region is not None:
            raise ValueError("airtable does not accept a region")
        if self._api_key is None:
            raise SourceFailure(
                self.source,
                "Airtable shared views require an API key; set AIRTABLE_API_KEY to a "
                "personal access token with the data.records:read scope "
                f"(create one at {TOKEN_URL})",
            )
        view_url = request.feed or self._shared_view_url or DEFAULT_SHARED_VIEW_URL
        base_id, view_id, table_id = parse_shared_view_url(view_url)
        page_size = min(self.runtime.page_size, MAX_PAGE_SIZE)
        probe = (
            f"{API_BASE}/{base_id}/{table_id}?view={quote(view_id)}&pageSize={page_size}"
        )
        if not await self.runtime.robots.allows(probe, self.source):
            raise SourceRefused(self.source, "robots.txt disallows the requested path")
        collected_at = self.runtime.clock()
        offset: str | None = None
        for page in range(self.runtime.max_pages):
            url = probe
            if offset:
                url = f"{probe}&offset={quote(offset)}"
            response = await self.runtime.fetcher.get(
                url,
                self.source,
                headers={"Authorization": f"Bearer {self._api_key}"},
            )
            require_ok(self.source, response)
            payload = load_json(self.source, response.body)
            if not isinstance(payload, Mapping):
                raise SourceFailure(self.source, "returned an unexpected payload")
            records = payload.get("records")
            if not isinstance(records, list):
                raise SourceFailure(self.source, "returned an unexpected payload")
            for record in records:
                posting = self._posting(record, view_id, collected_at)
                if posting is not None:
                    yield posting
            offset = text_field(payload.get("offset"))
            if offset is None:
                return
            if page == self.runtime.max_pages - 1:
                raise SourceFailure(self.source, "pagination limit reached")

    def _posting(
        self, record: object, view_id: str, collected_at: datetime
    ) -> RawPosting | None:
        if not isinstance(record, Mapping):
            return None
        fields = record.get("fields")
        if not isinstance(fields, Mapping):
            return None
        title = _joined_text(_field(fields, _TITLE_FIELDS))
        url = web_url(_url_value(_field(fields, _URL_FIELDS)))
        if title is None or url is None:
            return None
        company = _joined_text(_field(fields, _COMPANY_FIELDS)) or "Airtable"
        tags = _text_values(_field(fields, _TAG_FIELDS))
        keywords = tuple(dict.fromkeys(tags))
        description = (
            f"{title}\n\nTags: {', '.join(keywords)}" if keywords else title
        )
        return RawPosting(
            source=self.source,
            source_job_id=identifier_field(record.get("id")),
            url=url,
            title=title,
            company=company,
            location=None,
            work_type=None,
            salary_min=NO_SALARY[0],
            salary_max=NO_SALARY[1],
            salary_currency=NO_SALARY[2],
            salary_period=NO_SALARY[3],
            keywords=keywords,
            description=description,
            attribution=f"Airtable shared view {view_id}",
            posted_at=parse_posted_date(_field(fields, _DATE_FIELDS)),
            collected_at=collected_at,
        )
