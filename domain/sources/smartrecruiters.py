"""SmartRecruiters public postings adapter.

The board list is a documented public JSON endpoint addressed by the company
identifier an employer published in its careers URL. The list carries enough to
identify a posting but not its description, so each posting's public detail
resource is read once. Both the list pages and the details are counted by the
run budget and checked against robots.txt for the API host.

Nothing is inferred: the location is the published ``fullLocation``, the work
mode only comes from the explicit ``remote``/``hybrid`` flags, and no salary is
reported because the public postings resources do not publish one.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from datetime import datetime

from domain.jobs import WorkType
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
    parse_source_datetime,
    require_ok,
    require_slug,
    text_field,
    web_url,
)

BASE = "https://api.smartrecruiters.com/v1/companies"


class SmartRecruitersAdapter:
    source = "smartrecruiters"

    def __init__(self, runtime: SourceRuntime) -> None:
        self.runtime = runtime

    async def fetch(self, request: FetchRequest) -> AsyncIterator[RawPosting]:
        slug = require_slug(request, self.source, _SLUG, "company identifier")
        if request.region is not None:
            raise ValueError("smartrecruiters does not accept a region")
        page_size = self.runtime.page_size
        probe = f"{BASE}/{slug}/postings?limit={page_size}&offset=0"
        if not await self.runtime.robots.allows(probe, self.source):
            raise SourceRefused(self.source, "robots.txt disallows the requested path")
        collected_at = self.runtime.clock()
        for page in range(self.runtime.max_pages):
            offset = page * page_size
            url = f"{BASE}/{slug}/postings?limit={page_size}&offset={offset}"
            response = await self.runtime.fetcher.get(url, self.source)
            require_ok(self.source, response)
            rows, total = self._rows(load_json(self.source, response.body))
            for raw in rows:
                posting = await self._posting(raw, slug, collected_at)
                if posting is not None:
                    yield posting
            if len(rows) < page_size or offset + len(rows) >= total:
                return
            if page == self.runtime.max_pages - 1:
                raise SourceFailure(self.source, "pagination limit reached")

    def _rows(self, payload: object) -> tuple[list[object], int]:
        if not isinstance(payload, Mapping):
            raise SourceFailure(self.source, "returned an unexpected payload")
        rows = payload.get("content")
        total = payload.get("totalFound")
        if not isinstance(rows, list) or isinstance(total, bool) or not isinstance(total, int):
            raise SourceFailure(self.source, "returned an unexpected payload")
        return rows, total

    async def _posting(
        self, raw: object, slug: str, collected_at: datetime
    ) -> RawPosting | None:
        if not isinstance(raw, Mapping):
            return None
        job_id = identifier_field(raw.get("id"))
        title = text_field(raw.get("name"))
        if job_id is None or title is None:
            return None
        detail_url = f"{BASE}/{slug}/postings/{job_id}"
        if not await self.runtime.robots.allows(detail_url, self.source):
            raise SourceRefused(self.source, "robots.txt disallows the requested path")
        response = await self.runtime.fetcher.get(detail_url, self.source)
        require_ok(self.source, response)
        detail = load_json(self.source, response.body)
        if not isinstance(detail, Mapping):
            raise SourceFailure(self.source, "returned an unexpected payload")
        url = web_url(detail.get("postingUrl"))
        description = self._description(detail)
        if url is None or description is None:
            return None
        location = raw.get("location")
        location_text = None
        work_type: WorkType | None = None
        if isinstance(location, Mapping):
            location_text = text_field(location.get("fullLocation"))
            if location.get("hybrid") is True:
                work_type = "hybrid"
            elif location.get("remote") is True:
                work_type = "remote"
        return RawPosting(
            source=self.source,
            source_job_id=job_id,
            url=url,
            title=title,
            company=slug,
            location=location_text,
            work_type=work_type,
            salary_min=NO_SALARY[0],
            salary_max=NO_SALARY[1],
            salary_currency=NO_SALARY[2],
            salary_period=NO_SALARY[3],
            keywords=(),
            description=description,
            attribution=f"SmartRecruiters board {slug}",
            posted_at=parse_source_datetime(raw.get("releasedDate")),
            collected_at=collected_at,
        )

    def _description(self, detail: Mapping[str, object]) -> str | None:
        job_ad = detail.get("jobAd")
        if not isinstance(job_ad, Mapping):
            return None
        sections = job_ad.get("sections")
        if not isinstance(sections, Mapping):
            return None
        parts: list[str] = []
        for section in sections.values():
            if not isinstance(section, Mapping):
                continue
            text = section.get("text")
            if isinstance(text, str) and text.strip():
                parts.append(text.strip())
        if not parts:
            return None
        return "\n".join(parts)
