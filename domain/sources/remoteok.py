"""The RemoteOK public feed adapter.

RemoteOK publishes one explicit feed; callers may name that canonical URL but
may not point the adapter at another host. The board lists only remote roles, so
its source-level work mode is remote; no other work mode is inferred. The first
entry is often legal metadata rather than a posting, so rows are validated
individually and malformed entries are skipped. Attribution stays "Remote OK";
logos are never fetched.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from datetime import datetime

from domain.remoteok import posting_url
from domain.sources.base import (
    NO_SALARY,
    FetchRequest,
    RawPosting,
    SourceFailure,
    SourceRefused,
    SourceRuntime,
    identifier_field,
    load_json,
    money_fields,
    parse_source_datetime,
    require_feed_allowed,
    require_ok,
    text_field,
    web_url,
)

CANONICAL_FEED = "https://remoteok.com/api"


class RemoteOkAdapter:
    source = "remoteok"

    def __init__(self, runtime: SourceRuntime) -> None:
        self.runtime = runtime

    async def fetch(self, request: FetchRequest) -> AsyncIterator[RawPosting]:
        require_feed_allowed(self.source)
        if request.slug is not None:
            raise ValueError("remoteok does not accept a board slug")
        if request.region is not None:
            raise ValueError("remoteok does not accept a region")
        feed = request.feed if request.feed is not None else CANONICAL_FEED
        if feed != CANONICAL_FEED:
            raise ValueError(f"remoteok feed must be {CANONICAL_FEED}")
        if not await self.runtime.robots.allows(feed, self.source):
            raise SourceRefused(self.source, "robots.txt disallows the requested path")
        response = await self.runtime.fetcher.get(feed, self.source)
        require_ok(self.source, response)
        payload = load_json(self.source, response.body)
        if not isinstance(payload, list):
            raise SourceFailure(self.source, "returned an unexpected payload")
        collected_at = self.runtime.clock()
        for raw in payload:
            posting = self._posting(raw, collected_at)
            if posting is not None:
                yield posting

    def _posting(self, raw: object, collected_at: datetime) -> RawPosting | None:
        if not isinstance(raw, Mapping):
            return None
        job_id = identifier_field(raw.get("id"))
        title = text_field(raw.get("position"))
        url = posting_url(raw.get("url"))
        company = text_field(raw.get("company"))
        description = text_field(raw.get("description"))
        if job_id is None or title is None or url is None or company is None:
            return None
        if description is None:
            return None
        tags = raw.get("tags")
        keywords: list[str] = []
        seen: set[str] = set()
        if isinstance(tags, list):
            for tag in tags:
                text = text_field(tag)
                if text is not None and text.casefold() not in seen:
                    seen.add(text.casefold())
                    keywords.append(text)
        salary = NO_SALARY
        if text_field(raw.get("salary_currency")) is not None:
            salary = money_fields(
                raw.get("salary_min"),
                raw.get("salary_max"),
                raw.get("salary_currency"),
                raw.get("salary_interval"),
            )
        return RawPosting(
            source=self.source,
            source_job_id=job_id,
            url=url,
            title=title,
            company=company,
            location=text_field(raw.get("location")),
            work_type="remote",
            salary_min=salary[0],
            salary_max=salary[1],
            salary_currency=salary[2],
            salary_period=salary[3],
            keywords=tuple(keywords),
            description=description,
            attribution="Remote OK",
            posted_at=parse_source_datetime(raw.get("date")),
            collected_at=collected_at,
            original_url=web_url(raw.get("apply_url")),
        )
