"""Workable public widget adapter.

Workable serves the jobs shown on an embedded careers widget from a public GET
endpoint scoped to the account subdomain. The response already includes every
published description, so one counted request returns the board; there is no
server-side pagination to follow. The account must be named explicitly by the
caller; nothing enumerates Workable accounts.

The widget does not publish salary or an explicit workplace type. A posting is
mapped as remote only when the published ``telecommuting`` flag is true, and no
salary is reported. Location is assembled from the published city, state and
country fields.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from datetime import UTC, datetime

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
    require_ok,
    require_slug,
    text_field,
    web_url,
)

BASE = "https://apply.workable.com/api/v1/widget/accounts"


def _published_date(value: object) -> datetime | None:
    text = text_field(value)
    if text is None:
        return None
    try:
        parsed = datetime.strptime(text, "%Y-%m-%d")
    except ValueError:
        return None
    return parsed.replace(tzinfo=UTC)


def _location(job: Mapping[str, object]) -> str | None:
    parts = [
        text_field(job.get("city")),
        text_field(job.get("state")),
        text_field(job.get("country")),
    ]
    joined = ", ".join(part for part in parts if part is not None)
    return joined or None


class WorkableAdapter:
    source = "workable"

    def __init__(self, runtime: SourceRuntime) -> None:
        self.runtime = runtime

    async def fetch(self, request: FetchRequest) -> AsyncIterator[RawPosting]:
        account = require_slug(request, self.source, _SLUG, "account")
        if request.region is not None:
            raise ValueError("workable does not accept a region")
        url = f"{BASE}/{account}?details=true"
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
            posting = self._posting(raw, account, collected_at)
            if posting is not None:
                yield posting

    def _posting(self, raw: object, account: str, collected_at: datetime) -> RawPosting | None:
        if not isinstance(raw, Mapping):
            return None
        job_id = identifier_field(raw.get("shortcode"))
        title = text_field(raw.get("title"))
        url = web_url(raw.get("url"))
        description = text_field(raw.get("description"))
        if job_id is None or title is None or url is None or description is None:
            return None
        remote = raw.get("telecommuting") is True
        return RawPosting(
            source=self.source,
            source_job_id=job_id,
            url=url,
            title=title,
            company=account,
            location=_location(raw),
            work_type="remote" if remote else None,
            salary_min=NO_SALARY[0],
            salary_max=NO_SALARY[1],
            salary_currency=NO_SALARY[2],
            salary_period=NO_SALARY[3],
            keywords=(),
            description=description,
            attribution=f"Workable board {account}",
            posted_at=(
                _published_date(raw.get("published_on"))
                or _published_date(raw.get("created_at"))
            ),
            collected_at=collected_at,
        )
