"""Greenhouse, Lever and Ashby job-board adapters.

Each adapter performs one explicit board lookup scoped to a caller-supplied
slug. Pagination is bounded both by a page limit and by the run's request
budget; the final empty page is an ordinary counted request. Structured salary
fields are mapped only when the source actually provides them.
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator, Mapping
from datetime import datetime

from domain.jobs import WorkType
from domain.sources.base import (
    _ASHBY_SLUG,
    _GREENHOUSE_SLUG,
    _LEVER_SLUG,
    NO_SALARY,
    FetchRequest,
    RawPosting,
    SalaryFields,
    SourceFailure,
    SourceRefused,
    SourceRuntime,
    identifier_field,
    load_json,
    map_work_type,
    money_fields,
    parse_epoch_ms,
    parse_source_datetime,
    require_ok,
    require_slug,
    text_field,
    web_url,
)


def _components(row: Mapping[str, object], key: str) -> list[object]:
    value = row.get(key)
    return value if isinstance(value, list) else []


_LOCATION_SEPARATOR = re.compile(r"[;|/\n]|\bor\b", re.IGNORECASE)
_LOCATION_MODES: tuple[tuple[re.Pattern[str], WorkType], ...] = (
    (re.compile(r"\b(?:remote|home[ -]based)\b", re.IGNORECASE), "remote"),
    (re.compile(r"\bhybrid\b", re.IGNORECASE), "hybrid"),
    (re.compile(r"\b(?:office[ -]based|on-?site|in[ -]office)\b", re.IGNORECASE), "onsite"),
)
_LOCATION_HEDGE = re.compile(
    r"\b(?:no|non|not)[ -]+(?:fully[ -]+)?remote\b"
    r"|\bremote[ -]+(?:friendly|possible|optional|eligible|ok|okay|considered)\b",
    re.IGNORECASE,
)


def stated_location_mode(location: str | None) -> WorkType | None:
    """The work mode a board wrote in its own location field, or ``None``.

    Greenhouse boards publish no separate mode, but many write it in the
    location: "Canada (Remote)", "Home based - EMEA; Office Based - London".
    Every listed place must state the same single mode. A place without one,
    mixed modes and hedged wording stay unknown.
    """

    if location is None or _LOCATION_HEDGE.search(location):
        return None
    found: set[WorkType | None] = set()
    for place in _LOCATION_SEPARATOR.split(location):
        if place.strip():
            modes = [mode for pattern, mode in _LOCATION_MODES if pattern.search(place)]
            found.add(modes[0] if len(modes) == 1 else None)
    return found.pop() if len(found) == 1 else None


class GreenhouseAdapter:
    source = "greenhouse"

    def __init__(self, runtime: SourceRuntime) -> None:
        self.runtime = runtime

    async def fetch(self, request: FetchRequest) -> AsyncIterator[RawPosting]:
        slug = require_slug(request, self.source, _GREENHOUSE_SLUG, "board token")
        if request.region is not None:
            raise ValueError("greenhouse does not accept a region")
        url = f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true&pay_transparency=true"
        if not await self.runtime.robots.allows(url, self.source):
            raise SourceRefused(self.source, "robots.txt disallows the requested path")
        response = await self.runtime.fetcher.get(url, self.source)
        require_ok(self.source, response)
        payload = load_json(self.source, response.body)
        if not isinstance(payload, dict):
            raise SourceFailure(self.source, "returned an unexpected payload")
        jobs = payload.get("jobs")
        if not isinstance(jobs, list):
            raise SourceFailure(self.source, "returned an unexpected payload")
        collected_at = self.runtime.clock()
        for raw in jobs:
            posting = self._posting(raw, slug, collected_at)
            if posting is not None:
                yield posting

    def _posting(self, raw: object, slug: str, collected_at: datetime) -> RawPosting | None:
        if not isinstance(raw, Mapping):
            return None
        job_id = identifier_field(raw.get("id"))
        title = text_field(raw.get("title"))
        url = web_url(raw.get("absolute_url"))
        content = raw.get("content")
        if job_id is None or title is None or url is None:
            return None
        if not isinstance(content, str) or not content.strip():
            return None
        location_raw = raw.get("location")
        location = (
            text_field(location_raw.get("name")) if isinstance(location_raw, Mapping) else None
        )
        salary = NO_SALARY
        ranges = _components(raw, "pay_input_ranges")
        if ranges and isinstance(ranges[0], Mapping):
            pay = ranges[0]
            salary = money_fields(
                pay.get("min_cents"),
                pay.get("max_cents"),
                pay.get("currency_type"),
                pay.get("interval"),
                cents=True,
            )
        return RawPosting(
            source=self.source,
            source_job_id=job_id,
            url=url,
            title=title,
            company=slug,
            location=location,
            work_type=map_work_type(raw.get("workplace_type"))
            or stated_location_mode(location),
            salary_min=salary[0],
            salary_max=salary[1],
            salary_currency=salary[2],
            salary_period=salary[3],
            keywords=(),
            description=content,
            attribution=f"Greenhouse board {slug}",
            posted_at=(
                parse_source_datetime(raw.get("first_published"))
                or parse_source_datetime(raw.get("updated_at"))
            ),
            collected_at=collected_at,
        )


class LeverAdapter:
    source = "lever"

    def __init__(self, runtime: SourceRuntime) -> None:
        self.runtime = runtime

    async def fetch(self, request: FetchRequest) -> AsyncIterator[RawPosting]:
        slug = require_slug(request, self.source, _LEVER_SLUG, "site")
        region = request.region
        if region not in {None, "global", "eu"}:
            raise ValueError("lever region must be global or eu")
        base = "https://api.eu.lever.co" if region == "eu" else "https://api.lever.co"
        page_size = self.runtime.page_size
        probe = f"{base}/v0/postings/{slug}?mode=json&skip=0&limit={page_size}"
        if not await self.runtime.robots.allows(probe, self.source):
            raise SourceRefused(self.source, "robots.txt disallows the requested path")
        collected_at = self.runtime.clock()
        for page in range(self.runtime.max_pages):
            skip = page * page_size
            url = f"{base}/v0/postings/{slug}?mode=json&skip={skip}&limit={page_size}"
            response = await self.runtime.fetcher.get(url, self.source)
            require_ok(self.source, response)
            rows = self._rows(load_json(self.source, response.body))
            for raw in rows:
                posting = self._posting(raw, slug, collected_at)
                if posting is not None:
                    yield posting
            if len(rows) < page_size:
                return
            if page == self.runtime.max_pages - 1:
                raise SourceFailure(self.source, "pagination limit reached")

    def _rows(self, payload: object) -> list[object]:
        if isinstance(payload, list):
            return payload
        if isinstance(payload, Mapping):
            rows = payload.get("postings")
            if isinstance(rows, list):
                return rows
        raise SourceFailure(self.source, "returned an unexpected payload")

    def _posting(self, raw: object, slug: str, collected_at: datetime) -> RawPosting | None:
        if not isinstance(raw, Mapping):
            return None
        job_id = identifier_field(raw.get("id"))
        title = text_field(raw.get("text"))
        url = web_url(raw.get("hostedUrl"))
        description = text_field(raw.get("descriptionPlain")) or text_field(raw.get("description"))
        if job_id is None or title is None or url is None or description is None:
            return None
        categories = raw.get("categories")
        location = (
            text_field(categories.get("location")) if isinstance(categories, Mapping) else None
        )
        salary = NO_SALARY
        salary_range = raw.get("salaryRange")
        if isinstance(salary_range, Mapping):
            salary = money_fields(
                salary_range.get("min"),
                salary_range.get("max"),
                salary_range.get("currency"),
                salary_range.get("interval"),
            )
        return RawPosting(
            source=self.source,
            source_job_id=job_id,
            url=url,
            title=title,
            company=slug,
            location=location,
            work_type=map_work_type(raw.get("workplaceType")),
            salary_min=salary[0],
            salary_max=salary[1],
            salary_currency=salary[2],
            salary_period=salary[3],
            keywords=(),
            description=description,
            attribution=f"Lever board {slug}",
            posted_at=parse_epoch_ms(raw.get("createdAt")),
            collected_at=collected_at,
        )


class AshbyAdapter:
    source = "ashby"

    def __init__(self, runtime: SourceRuntime) -> None:
        self.runtime = runtime

    async def fetch(self, request: FetchRequest) -> AsyncIterator[RawPosting]:
        slug = require_slug(request, self.source, _ASHBY_SLUG, "board name")
        if request.region is not None:
            raise ValueError("ashby does not accept a region")
        url = f"https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true"
        if not await self.runtime.robots.allows(url, self.source):
            raise SourceRefused(self.source, "robots.txt disallows the requested path")
        response = await self.runtime.fetcher.get(url, self.source)
        require_ok(self.source, response)
        payload = load_json(self.source, response.body)
        if not isinstance(payload, Mapping):
            raise SourceFailure(self.source, "returned an unexpected payload")
        jobs = payload.get("jobs")
        if not isinstance(jobs, list):
            raise SourceFailure(self.source, "returned an unexpected payload")
        collected_at = self.runtime.clock()
        for raw in jobs:
            posting = self._posting(raw, slug, collected_at)
            if posting is not None:
                yield posting

    def _salary(self, raw: Mapping[str, object]) -> SalaryFields:
        compensation = raw.get("compensation")
        if not isinstance(compensation, Mapping):
            return NO_SALARY
        components = compensation.get("summaryComponents")
        if not isinstance(components, list):
            return NO_SALARY
        for component in components:
            if not isinstance(component, Mapping):
                continue
            if text_field(component.get("compensationType")) is None:
                continue
            if str(component.get("compensationType")).casefold() != "salary":
                continue
            return money_fields(
                component.get("minValue"),
                component.get("maxValue"),
                component.get("currencyCode"),
                component.get("interval"),
            )
        return NO_SALARY

    def _posting(self, raw: object, slug: str, collected_at: datetime) -> RawPosting | None:
        # Ashby reserves unlisted postings for direct links. Require explicit listing.
        if not isinstance(raw, Mapping) or raw.get("isListed") is not True:
            return None
        title = text_field(raw.get("title"))
        url = web_url(raw.get("jobUrl"))
        description = text_field(raw.get("descriptionPlain"))
        if title is None or url is None or description is None:
            return None
        salary = self._salary(raw)
        return RawPosting(
            source=self.source,
            source_job_id=identifier_field(raw.get("id")),
            url=url,
            title=title,
            company=slug,
            location=text_field(raw.get("location")),
            work_type=map_work_type(raw.get("workplaceType")),
            salary_min=salary[0],
            salary_max=salary[1],
            salary_currency=salary[2],
            salary_period=salary[3],
            keywords=(),
            description=description,
            attribution=f"Ashby board {slug}",
            posted_at=parse_source_datetime(raw.get("publishedAt")),
            collected_at=collected_at,
        )

