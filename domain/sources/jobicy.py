"""Jobicy's explicitly selected, public remote-jobs feed.

The public contract permits apps to reuse listings with Jobicy attribution and
the returned Jobicy URL. A new sync pass starts at most hourly, including after
a crash or service restart, and avoids minute 00 UTC. Cursor pages belong to
that one admitted pass.
There is no credential discovery, profile-based query, or Commercial API call.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from datetime import UTC, date, datetime, time, timedelta
from email.utils import parsedate_to_datetime
from urllib.parse import urlencode, urlsplit

from domain.sources.base import (
    FetchRequest,
    HttpBody,
    RawPosting,
    SourceFailure,
    SourceRefused,
    SourceRuntime,
    SourceSyncPolicy,
    load_json,
    money_fields,
    parse_source_datetime,
    require_feed_allowed,
    require_ok,
    text_field,
    web_url,
)
from domain.sources.registry import AdapterEntry

CANONICAL_FEED = "https://jobicy.com/api/jobs"
STATUS_ENDPOINT = f"{CANONICAL_FEED}/status"
SYNC_INTERVAL_SECONDS = 3600
MAX_CURSOR_LENGTH = 2048
MAX_JOB_ID = 9_007_199_254_740_991


def _eligible_start(moment: datetime) -> datetime:
    """Move a start or retry in minute 00 to the first allowed UTC instant."""
    utc = moment.astimezone(UTC)
    if utc.minute == 0:
        return utc.replace(minute=1, second=0, microsecond=0)
    return utc


def _retry_at(response: HttpBody, now: datetime) -> datetime | None:
    value = response.headers.get("retry-after", "").strip()
    if not value or len(value) > 128:
        return None
    try:
        if value.isascii() and value.isdigit():
            result = now + timedelta(seconds=int(value))
        else:
            result = parsedate_to_datetime(value)
            if result.utcoffset() is None:
                return None
            result = result.astimezone(UTC)
    except (OverflowError, TypeError, ValueError):
        return None
    return result if result > now else None


def _expiry(value: object) -> datetime | None:
    """``expiryDate`` as an instant. A bare day lasts until that day ends, UTC."""

    if not isinstance(value, str) or len(value) > 64:
        return None
    text = value.strip()
    try:
        if len(text) == 10:
            return datetime.combine(date.fromisoformat(text), time.min, UTC) + timedelta(days=1)
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return parsed.astimezone(UTC) if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    except (OverflowError, ValueError):
        return None


class JobicyAdapter:
    source = "jobicy"

    def __init__(self, runtime: SourceRuntime) -> None:
        self.runtime = runtime

    async def fetch(self, request: FetchRequest) -> AsyncIterator[RawPosting]:
        require_feed_allowed(self.source)
        if request.slug is not None or request.region is not None:
            raise ValueError("jobicy does not accept a board slug or region")
        if request.feed not in (None, CANONICAL_FEED):
            raise ValueError(f"jobicy feed must be {CANONICAL_FEED}")
        policy = self.runtime.sync_policy
        if policy is None:
            raise SourceFailure(self.source, "durable source sync policy is not configured")
        collected_at = self.runtime.clock()
        if collected_at.utcoffset() is None:
            raise SourceFailure(self.source, "source sync requires a timezone-aware clock")
        # A skipped start must not consume the durable hourly claim.
        earliest = _eligible_start(collected_at)
        if earliest > collected_at:
            raise SourceFailure(
                self.source,
                f"refresh deferred until {earliest.isoformat()}; "
                "any later sync deadline still applies",
            )
        try:
            retry_at = await policy.claim(self.source, SYNC_INTERVAL_SECONDS, collected_at)
        except Exception:
            raise SourceFailure(self.source, "source sync policy is unavailable") from None
        if retry_at is not None:
            raise SourceFailure(
                self.source, f"refresh deferred until {_eligible_start(retry_at).isoformat()}"
            )

        # Check stored IDs first, even if the feed is empty or the consumer
        # stops reading it early. Both endpoints share this single claim.
        await self._recheck(policy, collected_at)
        cursor: str | None = None
        seen_cursors: set[str] = set()
        seen_ids: set[str] = set()
        invalid = 0
        for _ in range(self.runtime.max_pages):
            parameters = {"count": str(min(self.runtime.page_size, 100))}
            if cursor is not None:
                parameters["cursor"] = cursor
            url = f"{CANONICAL_FEED}?{urlencode(parameters)}"
            payload = await self._get_json(url, policy)
            rows = payload.get("jobs")
            if not isinstance(rows, list) or not isinstance(payload.get("hasMore"), bool):
                raise SourceFailure(self.source, "returned an unexpected payload")
            if len(rows) > 100:
                raise SourceFailure(self.source, "returned too many listings in one page")
            for row in rows:
                posting = self._posting(row, collected_at)
                if posting is None:
                    invalid += 1
                    continue
                assert posting.source_job_id is not None
                if posting.source_job_id not in seen_ids:
                    seen_ids.add(posting.source_job_id)
                    yield posting
            next_cursor = payload.get("nextCursor")
            if payload["hasMore"] is False:
                if next_cursor is not None:
                    raise SourceFailure(self.source, "returned inconsistent pagination")
                if invalid:
                    raise SourceFailure(self.source, f"skipped {invalid} malformed listings")
                return
            if (
                not isinstance(next_cursor, str)
                or not next_cursor
                or len(next_cursor) > MAX_CURSOR_LENGTH
                or next_cursor in seen_cursors
            ):
                raise SourceFailure(self.source, "returned an invalid or repeated cursor")
            seen_cursors.add(next_cursor)
            cursor = next_cursor
        raise SourceFailure(self.source, "pagination limit reached")

    async def _get_json(self, url: str, policy: SourceSyncPolicy) -> Mapping[str, object]:
        if not await self.runtime.robots.allows(url, self.source):
            raise SourceRefused(self.source, "robots.txt disallows the requested path")
        response = await self.runtime.fetcher.get(url, self.source)
        if response.status_code in {429, 503}:
            retry_at = _retry_at(response, self.runtime.clock())
            if retry_at is not None:
                try:
                    await policy.defer(self.source, _eligible_start(retry_at))
                except Exception:
                    raise SourceFailure(self.source, "source sync policy is unavailable") from None
        require_ok(self.source, response)
        content_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if content_type != "application/json" and not content_type.endswith("+json"):
            raise SourceFailure(self.source, "returned an unexpected content type")
        payload = load_json(self.source, response.body)
        if not isinstance(payload, Mapping) or payload.get("success") is not True:
            raise SourceFailure(self.source, "returned an unexpected payload")
        return payload

    async def _recheck(self, policy: SourceSyncPolicy, now: datetime) -> None:
        try:
            ids = await policy.jobicy_ids(now)
        except Exception:
            raise SourceFailure(self.source, "stored Jobicy IDs unavailable") from None
        if not ids:
            return
        if len(ids) > 100 or any(type(key) is not int or not 1 <= key <= MAX_JOB_ID for key in ids):
            raise SourceFailure(self.source, "invalid stored Jobicy IDs")
        requested = set(ids)
        url = f"{STATUS_ENDPOINT}?ids={','.join(map(str, dict.fromkeys(ids)))}"
        payload = await self._get_json(url, policy)
        rows = payload.get("jobs")
        if not isinstance(rows, list) or len(rows) != len(requested):
            raise SourceFailure(self.source, "incomplete Jobicy status batch")
        statuses: dict[int, str] = {}
        for row in rows:
            key = row.get("id") if isinstance(row, Mapping) else None
            if type(key) is not int or key not in requested or key in statuses:
                raise SourceFailure(self.source, "invalid Jobicy status ID")
            status = row.get("status")
            if status not in ("active", "closed", "unknown"):
                raise SourceFailure(self.source, "invalid Jobicy status")
            statuses[key] = status
        try:
            await policy.record_jobicy_statuses(statuses, now)
        except Exception:
            raise SourceFailure(self.source, "Jobicy status storage unavailable") from None

    def _posting(self, raw: object, collected_at: datetime) -> RawPosting | None:
        if not isinstance(raw, Mapping):
            return None
        job_id = raw.get("id")
        if isinstance(job_id, bool) or not isinstance(job_id, int) or not 1 <= job_id <= MAX_JOB_ID:
            return None
        title = text_field(raw.get("jobTitle"))
        company = text_field(raw.get("companyName"))
        description = text_field(raw.get("jobDescription"))
        url = web_url(raw.get("url"))
        if title is None or company is None or description is None or url is None:
            return None
        parts = urlsplit(url)
        if (
            parts.scheme != "https"
            or parts.hostname != "jobicy.com"
            or not parts.path.startswith("/jobs/")
        ):
            return None
        keywords: list[str] = []
        industries = raw.get("jobIndustry")
        if isinstance(industries, list):
            for industry in industries:
                name = text_field(industry)
                if name is not None and name.casefold() not in {
                    item.casefold() for item in keywords
                }:
                    keywords.append(name)
        salary = money_fields(
            raw.get("salaryMin"),
            raw.get("salaryMax"),
            raw.get("salaryCurrency"),
            raw.get("salaryPeriod"),
        )
        return RawPosting(
            source=self.source,
            source_job_id=str(job_id),
            url=url,
            title=title,
            company=company,
            location=text_field(raw.get("jobGeo")),
            work_type="remote",
            salary_min=salary[0],
            salary_max=salary[1],
            salary_currency=salary[2],
            salary_period=salary[3],
            keywords=tuple(keywords),
            description=description,
            attribution="Jobicy",
            posted_at=parse_source_datetime(raw.get("pubDate")),
            collected_at=collected_at,
            closes_at=_expiry(raw.get("expiryDate")),
        )


SOURCES = (
    AdapterEntry(
        name="jobicy",
        label="Jobicy",
        description="Public remote jobs from Jobicy. Refreshes at most hourly; no API key needed.",
        base_url=CANONICAL_FEED,
        enabled_by_default=False,
        factory=JobicyAdapter,
    ),
)
