"""Rippling public ATS board adapter.

Rippling exposes each employer's board through a public JSON API at
``api.rippling.com``. The board endpoint lists every posting (with one row per
work location), and each posting's detail resource carries the published
description and pay range. Rows are de-duplicated by posting UUID before the
detail read, and every request is counted by the run budget.

The list does not name a work mode, so no work mode is invented. Location is the
published ``workLocations`` list, and salary is taken only from the first
published ``payRangeDetails`` entry.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from datetime import datetime

from domain.sources.base import (
    _SLUG,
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
    require_ok,
    require_slug,
    text_field,
    web_url,
)

BASE = "https://api.rippling.com/platform/api/ats/v1/board"


class RipplingAdapter:
    source = "rippling"

    def __init__(self, runtime: SourceRuntime) -> None:
        self.runtime = runtime

    async def fetch(self, request: FetchRequest) -> AsyncIterator[RawPosting]:
        slug = require_slug(request, self.source, _SLUG, "board slug")
        if request.region is not None:
            raise ValueError("rippling does not accept a region")
        url = f"{BASE}/{slug}/jobs"
        if not await self.runtime.robots.allows(url, self.source):
            raise SourceRefused(self.source, "robots.txt disallows the requested path")
        response = await self.runtime.fetcher.get(url, self.source)
        require_ok(self.source, response)
        payload = load_json(self.source, response.body)
        if not isinstance(payload, list):
            raise SourceFailure(self.source, "returned an unexpected payload")
        collected_at = self.runtime.clock()
        seen: set[str] = set()
        for raw in payload:
            if not isinstance(raw, Mapping):
                continue
            uuid = identifier_field(raw.get("uuid"))
            if uuid is None or uuid in seen:
                continue
            seen.add(uuid)
            posting = await self._posting(raw, uuid, slug, collected_at)
            if posting is not None:
                yield posting

    async def _posting(
        self, raw: Mapping[str, object], uuid: str, slug: str, collected_at: datetime
    ) -> RawPosting | None:
        detail_url = f"{BASE}/{slug}/jobs/{uuid}"
        if not await self.runtime.robots.allows(detail_url, self.source):
            raise SourceRefused(self.source, "robots.txt disallows the requested path")
        response = await self.runtime.fetcher.get(detail_url, self.source)
        require_ok(self.source, response)
        detail = load_json(self.source, response.body)
        if not isinstance(detail, Mapping):
            raise SourceFailure(self.source, "returned an unexpected payload")
        title = text_field(detail.get("name")) or text_field(raw.get("name"))
        url = web_url(detail.get("url"))
        description = self._description(detail)
        if title is None or url is None or description is None:
            return None
        locations = detail.get("workLocations")
        location = None
        if isinstance(locations, list):
            parts = [text_field(item) for item in locations]
            joined = ", ".join(part for part in parts if part is not None)
            location = joined or None
        salary = NO_SALARY
        ranges = detail.get("payRangeDetails")
        if isinstance(ranges, list) and ranges and isinstance(ranges[0], Mapping):
            pay = ranges[0]
            salary = money_fields(
                pay.get("rangeStart"),
                pay.get("rangeEnd"),
                pay.get("currency"),
                pay.get("frequency"),
            )
        return RawPosting(
            source=self.source,
            source_job_id=uuid,
            url=url,
            title=title,
            company=slug,
            location=location,
            work_type=None,
            salary_min=salary[0],
            salary_max=salary[1],
            salary_currency=salary[2],
            salary_period=salary[3],
            keywords=(),
            description=description,
            attribution=f"Rippling board {slug}",
            posted_at=parse_source_datetime(detail.get("createdOn")),
            collected_at=collected_at,
        )

    def _description(self, detail: Mapping[str, object]) -> str | None:
        description = detail.get("description")
        if not isinstance(description, Mapping):
            return None
        parts: list[str] = []
        for value in description.values():
            text = text_field(value)
            if text is not None:
                parts.append(text)
        if not parts:
            return None
        return "\n".join(parts)
