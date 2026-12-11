"""The Airtable shared-view adapter for owner-curated job lists.

Reading a public Airtable shared view through the REST API requires a
personal access token (``AIRTABLE_API_KEY``). The adapter derives the base,
view and table identifiers from the shared-view URL the owner supplied and
lists records through ``api.airtable.com/v0``. Anonymous live import is not
shipped: Airtable's ``robots.txt`` disallows the ``/app*/shr*`` shared-view
page, and the signed ``readSharedViewData`` endpoint answers 302/401 without
the page-issued policy, so no compliant anonymous path exists. Without a key
the adapter refuses with user-safe setup instructions instead of guessing.

The owner can also click "Download CSV" on the shared view page and paste
that export back here. ``AirtableAdapter.from_csv`` parses such text without
any key; the export has no header row, so the documented columns are read by
position. Parsing is strict: malformed CSV raises ``csv.Error`` instead of
being silently accepted. Field names from the API come from the owner's
table, so those columns are matched case-insensitively and only the
documented job-list columns are read.
"""

from __future__ import annotations

import csv
import hashlib
import os
import re
from collections.abc import AsyncIterator, Mapping
from datetime import UTC, datetime
from io import StringIO
from urllib.parse import quote, urlsplit, urlunsplit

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
_URL_FIELDS = ("posting url", "position link", "job url", "url", "link", "apply url")
_TAG_FIELDS = (
    "tags/industries",
    "company industry",
    "tags",
    "industries",
    "industry",
    "categories",
    "category",
)
_DATE_FIELDS = ("discovered", "date", "posted", "posted at", "posted date", "date posted")

_DATE_FORMATS = (
    "%Y-%m-%dT%H:%M:%S.%fZ",
    "%Y-%m-%dT%H:%M:%SZ",
    "%Y-%m-%dT%H:%M:%S%z",
    "%Y-%m-%d",
    "%d/%m/%Y",
    "%m/%d/%Y",
    "%d/%m/%y",
    "%m/%d/%y",
)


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


_CSV_TAG_SPLIT = re.compile(r"\s*[,;]\s*")

CSV_FIELD_SIZE_LIMIT = 5_000_000


def _csv_cell(row: list[str], index: int) -> str:
    if index < 0:
        index += len(row)
    if index < 0 or index >= len(row):
        return ""
    return row[index].strip()


def _has_control(text: str) -> bool:
    return any(ord(character) < 32 or ord(character) == 127 for character in text)


def _encodable(text: str) -> bool:
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _canonical_url(url: str) -> str | None:
    """Lowercase scheme/host for dedup identity; None if unencodable."""

    if not _encodable(url):
        return None
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
        if ":" in host:
            host = f"[{host}]"
        port = parts.port
        if (parts.scheme.lower(), port) in (("https", 443), ("http", 80)):
            port = None
        netloc = host
        if port is not None:
            netloc = f"{host}:{port}"
        if parts.username is not None:
            netloc = f"{parts.username}@{netloc}"
        return urlunsplit(
            (parts.scheme.lower(), netloc, parts.path, parts.query, parts.fragment)
        )
    except ValueError:
        return url


class AirtableAdapter:
    source = "airtable"

    @staticmethod
    def from_csv(
        text: str,
        *,
        source: str = "airtable",
        attribution: str = "Airtable shared view CSV",
    ) -> list[RawPosting]:
        """Parse a CSV downloaded from an Airtable shared view.

        The export has no header row, so columns are read by position:
        ``0`` date, ``1`` category, ``2`` job title, ``3`` company,
        ``4..n-2`` tags/industries and the last column the posting URL. Rows
        without a title or a public http(s) URL are skipped. Parsing is
        strict: malformed CSV raises ``csv.Error``. The date is parsed
        day-first, so ``8/12/2026`` is 8 December 2026.
        """

        if not isinstance(text, str):
            raise TypeError("csv text must be a string")
        cleaned = text.lstrip("\ufeff")
        try:
            previous_limit = csv.field_size_limit()
            if previous_limit < CSV_FIELD_SIZE_LIMIT:
                csv.field_size_limit(CSV_FIELD_SIZE_LIMIT)
            reader = csv.reader(StringIO(cleaned), strict=True)
            rows = list(reader)
        finally:
            if previous_limit < CSV_FIELD_SIZE_LIMIT:
                csv.field_size_limit(previous_limit)
        collected_at = datetime.now(UTC)
        postings: list[RawPosting] = []
        seen_urls: set[str] = set()
        for row in rows:
            if not any(cell.strip() for cell in row):
                continue
            if len(row) < 4:
                continue
            title = _csv_cell(row, 2)
            # The headerless export puts the posting URL at index 5 when
            # present; otherwise fall back to the last column. Extra trailing
            # columns (large descriptions) are ignored for URL purposes.
            raw_url = _csv_cell(row, 5) if len(row) > 5 else _csv_cell(row, -1)
            if web_url(raw_url) is None:
                raw_url = _csv_cell(row, -1)
            url = web_url(raw_url)
            if not title or url is None:
                continue
            if title.casefold() == raw_url.strip().casefold():
                continue
            canonical = _canonical_url(url)
            if canonical is None:
                continue
            company = _csv_cell(row, 3) or "Airtable"
            if _has_control(title) or _has_control(company) or _has_control(url):
                continue
            if not _encodable(title) or not _encodable(company) or not _encodable(url):
                continue
            tags: list[str] = []
            bad_tag = False
            for index in range(4, max(4, len(row) - 1)):
                for tag in _CSV_TAG_SPLIT.split(row[index]):
                    if tag.strip():
                        if _has_control(tag) or not _encodable(tag):
                            bad_tag = True
                            break
                        tags.append(tag.strip())
                if bad_tag:
                    break
            if bad_tag:
                continue
            if canonical in seen_urls:
                continue
            seen_urls.add(canonical)
            url = canonical
            keywords = tuple(dict.fromkeys(tags))
            description = (
                f"{title}\n\nTags: {', '.join(keywords)}" if keywords else title
            )
            postings.append(
                RawPosting(
                    source=source,
                    source_job_id=hashlib.sha256(url.encode("utf-8")).hexdigest()[:16],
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
                    attribution=attribution,
                    posted_at=parse_posted_date(_csv_cell(row, 0)),
                    collected_at=collected_at,
                )
            )
        return postings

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
        view_url = request.feed if request.feed is not None else self._shared_view_url
        if not view_url or not view_url.strip():
            raise SourceFailure(
                self.source, "airtable shared view URL is required. Supply your own view."
            )
        try:
            base_id, view_id, table_id = parse_shared_view_url(view_url)
        except ValueError:
            raise SourceFailure(self.source, "airtable shared view URL is invalid") from None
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
                posting = self._posting(record, collected_at)
                if posting is not None:
                    yield posting
            offset = text_field(payload.get("offset"))
            if offset is None:
                return
            if page == self.runtime.max_pages - 1:
                raise SourceFailure(self.source, "pagination limit reached")

    def _posting(
        self, record: object, collected_at: datetime
    ) -> RawPosting | None:
        if not isinstance(record, Mapping):
            return None
        fields = record.get("fields")
        if not isinstance(fields, Mapping):
            return None
        title = _joined_text(_field(fields, _TITLE_FIELDS))
        raw_url = _url_value(_field(fields, _URL_FIELDS))
        url = web_url(raw_url)
        if title is None or url is None:
            return None
        company = _joined_text(_field(fields, _COMPANY_FIELDS)) or "Airtable"
        tags = _text_values(_field(fields, _TAG_FIELDS))
        if (
            _has_control(title)
            or _has_control(company)
            or _has_control(url)
            or not _encodable(title)
            or not _encodable(company)
            or not _encodable(url)
        ):
            return None
        if any(_has_control(tag) or not _encodable(tag) for tag in tags):
            return None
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
            attribution="Airtable shared view",
            posted_at=parse_posted_date(_field(fields, _DATE_FIELDS)),
            collected_at=collected_at,
        )
