"""Synthetic public Jobicy contract; no socket, credentials or job feed calls."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal

import httpx
import pytest

from domain.sources import FetchRequest, build_registry
from domain.sources.jobicy import CANONICAL_FEED, STATUS_ENDPOINT
from domain.sources.registry import get_adapter
from test_sources import FakeClock, FakeWeb

NOW = datetime(2026, 12, 9, 12, 1, tzinfo=UTC)
FIRST_PAGE = f"{CANONICAL_FEED}?count=2"


@dataclass
class MemoryPolicy:
    deadlines: dict[str, datetime] = field(default_factory=dict)
    claims: list[str] = field(default_factory=list)
    ids: list[int] = field(default_factory=list)
    statuses: dict[int, str] = field(default_factory=dict)

    async def jobicy_ids(self, now: datetime) -> list[int]:
        return self.ids

    async def record_jobicy_statuses(self, statuses: Mapping[int, str], now: datetime) -> None:
        self.statuses.update(statuses)

    async def claim(self, source: str, interval_seconds: int, now: datetime) -> datetime | None:
        self.claims.append(source)
        current = self.deadlines.get(source)
        if current is not None and current > now:
            return current
        self.deadlines[source] = now + timedelta(seconds=interval_seconds)
        return None

    async def rest(self, source: str, until: datetime) -> None:
        return None

    async def resting_until(self, source: str) -> datetime | None:
        return None

    async def defer(self, source: str, until: datetime) -> None:
        self.deadlines[source] = max(self.deadlines.get(source, until), until)


def row(identifier: int = 1) -> dict[str, object]:
    return {
        "id": identifier,
        "url": f"https://jobicy.com/jobs/{identifier}-synthetic-role",
        "jobTitle": "Synthetic Platform Engineer",
        "companyName": "Example Lab",
        "jobDescription": "<p>Build synthetic services.</p><script>never render</script>",
        "pubDate": "2026-12-08T10:00:00Z",
        "jobIndustry": ["Engineering", "engineering", 4],
    }


def page(*rows: object, cursor: str | None = None) -> dict[str, object]:
    return {
        "success": True,
        "jobs": list(rows),
        "hasMore": cursor is not None,
        "nextCursor": cursor,
    }


def add_page(web: FakeWeb, body: object, *, url: str = FIRST_PAGE, status: int = 200) -> None:
    web.route(url, body, status=status, headers={"Content-Type": "application/json"})


async def collect(
    web: FakeWeb, policy: MemoryPolicy | None, *, now: datetime = NOW, max_pages: int = 3
):
    clock = FakeClock()
    async with build_registry(
        "ops@hireex.example",
        transport=httpx.MockTransport(web),
        clock=lambda: now,
        monotonic=clock.monotonic,
        sleep=clock.sleep,
        page_size=2,
        max_pages=max_pages,
        sync_policy=policy,
    ) as registry:
        return await registry.collect([FetchRequest(source="jobicy")])


async def test_jobicy_public_pagination_attribution_and_no_credentials(monkeypatch) -> None:
    monkeypatch.setenv("JOBICY_API_KEY", "must-not-be-used")
    monkeypatch.setenv("OPENAI_API_KEY", "must-not-be-used-either")
    web = FakeWeb()
    paid = row(1) | {
        "jobGeo": "Worldwide",
        "salaryMin": 90_000,
        "salaryMax": 120_000,
        "salaryCurrency": "USD",
        "salaryPeriod": "yearly",
    }
    add_page(web, page(paid, row(2), cursor="opaque+/cursor="))
    add_page(
        web,
        page(row(2), row(3)),
        url=f"{CANONICAL_FEED}?count=2&cursor=opaque%2B%2Fcursor%3D",
    )
    policy = MemoryPolicy()
    report = await collect(web, policy)
    assert report.failures == ()
    assert [item.source_job_id for item in report.postings] == ["1", "2", "3"]
    first, second, _ = report.postings
    assert (first.source, first.attribution, first.url) == (
        "jobicy",
        "Jobicy",
        "https://jobicy.com/jobs/1-synthetic-role",
    )
    assert first.salary_min == Decimal("90000.00")
    assert first.salary_period == "year"
    assert first.work_type == "remote"
    assert first.keywords == ("Engineering",)
    assert first.posted_at == datetime(2026, 12, 8, 10, tzinfo=UTC)
    assert (second.location, second.salary_min, second.salary_currency) == (None, None, None)
    assert policy.claims == ["jobicy"]
    assert report.requests_made == 3  # robots and both bounded pages
    assert all("authorization" not in request.headers for request in web.requests)
    assert all("cookie" not in request.headers for request in web.requests)
    assert all(request.url.host == "jobicy.com" for request in web.requests)
    entry = get_adapter("jobicy")
    assert entry is not None and entry.available and not entry.enabled_by_default
    assert entry.board_kind == "none"


async def test_jobicy_status_batch_precedes_feed_and_never_sends_credentials() -> None:
    policy = MemoryPolicy(ids=[7, 9, 11])
    web = FakeWeb()
    add_page(web, page(), url=FIRST_PAGE)
    add_page(
        web,
        {
            "success": True,
            "jobs": [
                {"id": 11, "status": "unknown"},
                {"id": 9, "status": "closed"},
                {"id": 7, "status": "active"},
            ],
        },
        url=f"{STATUS_ENDPOINT}?ids=7,9,11",
    )
    report = await collect(web, policy)
    assert not report.failures and not report.postings
    assert policy.statuses == {7: "active", 9: "closed", 11: "unknown"}
    assert web.urls == [
        "https://jobicy.com/robots.txt",
        f"{STATUS_ENDPOINT}?ids=7,9,11",
        FIRST_PAGE,
    ]
    assert all("authorization" not in request.headers for request in web.requests)
    assert all("cookie" not in request.headers for request in web.requests)
    assert (await collect(web, policy)).requests_made == 0


@pytest.mark.parametrize(
    "other",
    [
        None,
        {"id": 1, "status": "active"},
        {"id": 3, "status": "closed"},
        {"id": 2, "status": "open"},
        {"id": True, "status": "active"},
    ],
)
async def test_jobicy_invalid_status_batch_never_commits_partial_closures(other: object) -> None:
    policy = MemoryPolicy(ids=[1, 2])
    web = FakeWeb()
    rows = [{"id": 1, "status": "closed"}]
    add_page(
        web,
        {"success": True, "jobs": rows + ([other] if other else [])},
        url=f"{STATUS_ENDPOINT}?ids=1,2",
    )
    report = await collect(web, policy)
    assert report.failures and not policy.statuses
    assert FIRST_PAGE not in web.urls


@pytest.mark.parametrize("status", [429, 503])
async def test_jobicy_status_retry_after_stops_the_whole_pass(status: int) -> None:
    policy = MemoryPolicy(ids=[1])
    web = FakeWeb()
    web.route(f"{STATUS_ENDPOINT}?ids=1", status=status, headers={"Retry-After": "7200"})
    report = await collect(web, policy)
    assert report.failures and not policy.statuses
    assert policy.deadlines["jobicy"] == NOW + timedelta(hours=2)
    assert FIRST_PAGE not in web.urls


async def test_jobicy_status_obeys_robots_independently_of_feed() -> None:
    web = FakeWeb()
    web.route("https://jobicy.com/robots.txt", "User-agent: *\nDisallow: /api/jobs/status\n")
    report = await collect(web, MemoryPolicy(ids=[1]))
    assert report.failures[0].refused
    assert web.urls == ["https://jobicy.com/robots.txt"]


async def test_jobicy_repeated_runs_defer_before_network_and_resume_after_hour() -> None:
    web = FakeWeb()
    add_page(web, page(row()))
    policy = MemoryPolicy()
    assert len((await collect(web, policy)).postings) == 1
    count = len(web.requests)
    deferred = await collect(web, policy, now=NOW + timedelta(minutes=59))
    assert not deferred.postings and deferred.requests_made == 0
    assert "deferred until" in deferred.failures[0].reason
    assert len(web.requests) == count
    assert len((await collect(web, policy, now=NOW + timedelta(hours=1))).postings) == 1


@pytest.mark.parametrize(
    "now",
    [
        NOW.replace(minute=0),
        NOW - timedelta(microseconds=1),
        NOW.replace(minute=0).astimezone(timezone(timedelta(hours=5, minutes=30))),
    ],
)
async def test_jobicy_skips_minute_zero_utc_without_consuming_a_claim(now: datetime) -> None:
    web = FakeWeb()
    add_page(web, page(row()))
    policy = MemoryPolicy()
    deferred = await collect(web, policy, now=now)
    assert not deferred.postings and deferred.requests_made == 0
    assert f"refresh deferred until {NOW.isoformat()}" in deferred.failures[0].reason
    assert not policy.claims and not policy.deadlines and not web.requests
    assert len((await collect(web, policy, now=NOW)).postings) == 1
    assert policy.deadlines["jobicy"] == NOW + timedelta(hours=1)


async def test_jobicy_preserves_later_deadlines_and_skips_unusable_retry_times() -> None:
    web = FakeWeb()
    add_page(web, page(row()))
    deadline = NOW + timedelta(hours=2) - timedelta(seconds=20)
    policy = MemoryPolicy(deadlines={"jobicy": deadline})
    retry = NOW + timedelta(hours=2)
    for moment in (NOW, NOW + timedelta(hours=1) - timedelta(seconds=30), deadline):
        deferred = await collect(web, policy, now=moment)
        assert not deferred.postings and deferred.requests_made == 0
        assert policy.deadlines["jobicy"] == deadline
    assert f"refresh deferred until {retry.isoformat()}" in deferred.failures[0].reason
    assert not web.requests
    assert len((await collect(web, policy, now=retry)).postings) == 1


async def test_jobicy_requires_durable_policy_before_network() -> None:
    web = FakeWeb()
    report = await collect(web, None)
    assert "sync policy is not configured" in report.failures[0].reason
    assert not web.requests


@pytest.mark.parametrize("status", [401, 403, 429])
async def test_jobicy_honors_refusal_and_does_not_retry(status: int) -> None:
    web = FakeWeb()
    add_page(web, b"PRIVATE ERROR BODY", status=status)
    policy = MemoryPolicy()
    report = await collect(web, policy)
    assert not report.postings and report.failures[0].refused
    assert "PRIVATE" not in report.failures[0].reason
    count = len(web.requests)
    await collect(web, policy)
    assert len(web.requests) == count


async def test_jobicy_retry_after_extends_durable_deferral() -> None:
    web = FakeWeb()
    web.route(FIRST_PAGE, status=429, headers={"Retry-After": "7200"})
    policy = MemoryPolicy()
    report = await collect(web, policy)
    assert report.failures[0].refused
    assert policy.deadlines["jobicy"] == NOW + timedelta(hours=2)
    count = len(web.requests)
    assert (
        "deferred" in (await collect(web, policy, now=NOW + timedelta(hours=1))).failures[0].reason
    )
    assert len(web.requests) == count


@pytest.mark.parametrize("status", [429, 503])
async def test_jobicy_rounds_retry_after_in_minute_zero_up_to_first_eligible_start(
    status: int,
) -> None:
    web = FakeWeb()
    web.route(FIRST_PAGE, status=status, headers={"Retry-After": "7160"})
    policy = MemoryPolicy()
    report = await collect(web, policy)
    assert report.failures[0].refused is (status == 429)
    retry = NOW + timedelta(hours=2)
    assert policy.deadlines["jobicy"] == retry
    deferred = await collect(web, policy, now=NOW + timedelta(hours=1))
    assert deferred.failures[0].reason == f"refresh deferred until {retry.isoformat()}"
    assert deferred.requests_made == 0


@pytest.mark.parametrize("status", [429, 503])
async def test_jobicy_retry_after_uses_response_time_after_slow_pagination(status: int) -> None:
    web = FakeWeb()
    add_page(web, page(row(), cursor="late"))
    now = NOW

    def delayed_response(_request: httpx.Request) -> httpx.Response:
        nonlocal now
        now = NOW + timedelta(minutes=20)
        return httpx.Response(status, headers={"Retry-After": "7200"})

    web.handler(f"{CANONICAL_FEED}?count=2&cursor=late", delayed_response)
    policy = MemoryPolicy()
    clock = FakeClock()
    async with build_registry(
        "ops@hireex.example",
        transport=httpx.MockTransport(web),
        clock=lambda: now,
        monotonic=clock.monotonic,
        sleep=clock.sleep,
        page_size=2,
        sync_policy=policy,
    ) as registry:
        report = await registry.collect([FetchRequest(source="jobicy")])

    assert len(report.postings) == 1
    assert report.postings[0].collected_at == NOW
    assert report.failures[0].refused is (status == 429)
    assert policy.deadlines["jobicy"] == NOW + timedelta(minutes=20, hours=2)
    count = len(web.requests)
    deferred = await collect(web, policy, now=NOW + timedelta(hours=2))
    assert "deferred" in deferred.failures[0].reason
    assert deferred.requests_made == 0 and len(web.requests) == count


async def test_jobicy_honors_robots_without_fetching_feed() -> None:
    web = FakeWeb()
    web.route("https://jobicy.com/robots.txt", "User-agent: *\nDisallow: /api/\n")
    report = await collect(web, MemoryPolicy())
    assert report.failures[0].refused
    assert web.urls == ["https://jobicy.com/robots.txt"]


async def test_jobicy_empty_success_and_partial_malformed_results_are_distinct() -> None:
    empty_web = FakeWeb()
    add_page(empty_web, page())
    empty = await collect(empty_web, MemoryPolicy())
    assert not empty.postings and not empty.failures
    partial_web = FakeWeb()
    add_page(partial_web, page(row(), {"id": 2}))
    partial = await collect(partial_web, MemoryPolicy())
    assert len(partial.postings) == 1
    assert "malformed listings" in partial.failures[0].reason


@pytest.mark.parametrize("body", [b"invalid-json", {"jobs": []}, {"success": False, "jobs": []}])
async def test_jobicy_malformed_payload_is_not_empty_success(body: object) -> None:
    web = FakeWeb()
    add_page(web, body)
    report = await collect(web, MemoryPolicy())
    assert not report.postings and len(report.failures) == 1
    assert not report.failures[0].refused


async def test_jobicy_repeated_cursor_and_page_limit_preserve_partial_results() -> None:
    repeated = FakeWeb()
    add_page(repeated, page(row(1), cursor="next"))
    add_page(repeated, page(row(2), cursor="next"), url=f"{CANONICAL_FEED}?count=2&cursor=next")
    report = await collect(repeated, MemoryPolicy())
    assert len(report.postings) == 2
    assert "repeated cursor" in report.failures[0].reason
    bounded = FakeWeb()
    add_page(bounded, page(row(), cursor="next"))
    report = await collect(bounded, MemoryPolicy(), max_pages=1)
    assert len(report.postings) == 1
    assert "pagination limit" in report.failures[0].reason


@pytest.mark.parametrize(
    "fetch_request",
    [
        FetchRequest(source="jobicy", slug="acme"),
        FetchRequest(source="jobicy", region="us"),
        FetchRequest(source="jobicy", feed="https://example.test/feed"),
    ],
)
async def test_jobicy_rejects_noncanonical_requests_without_network(
    fetch_request: FetchRequest,
) -> None:
    web = FakeWeb()
    async with build_registry("ops@hireex.example", transport=httpx.MockTransport(web)) as registry:
        with pytest.raises(ValueError):
            await registry.collect([fetch_request])
    assert not web.requests
