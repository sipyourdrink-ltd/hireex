"""Public source adapters: honesty, attribution, pagination and refusal handling.

Every HTTP interaction here is a fake transport backed by synthetic rows. No
socket is opened, no board is enumerated, and no real job data is present.
"""

from __future__ import annotations

import asyncio
import json
import socket
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import httpx
import pytest

from domain.sources import (
    DEFAULT_PAGE_SIZE,
    FetchRequest,
    RawPosting,
    RequestBudget,
    SourceFailure,
    SourceRefused,
    SourceRegistry,
    build_registry,
    parse_robots,
    user_agent_for,
)
from domain.sources import base as source_base
from domain.sources.base import (
    MAX_RESPONSE_BYTES,
    NO_SALARY,
    HttpFetcher,
    PoliteLimiter,
    amount_value,
    release_version,
)

pytestmark = pytest.mark.usefixtures("reopened_sources")

CONTACT = "ops@hireex.example"
UA = f"Hireex/{release_version()} (+{CONTACT})"
GREENHOUSE_JOBS_URL = (
    "https://boards-api.greenhouse.io/v1/boards/Acme-Labs/jobs"
    "?content=true&pay_transparency=true"
)


@dataclass
class FakeClock:
    now: float = 1_000.0
    sleeps: list[float] = field(default_factory=list)

    def monotonic(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds

    def wall(self) -> datetime:
        return datetime(2026, 12, 8, 9, 30, tzinfo=UTC)


@dataclass
class Route:
    status: int = 200
    body: bytes = b""
    headers: dict[str, str] = field(default_factory=dict)
    handler: Callable[[httpx.Request], httpx.Response] | None = None


class FakeWeb:
    """A deterministic HTTP boundary that records every request."""

    def __init__(self) -> None:
        self.routes: dict[str, Route] = {}
        self.requests: list[httpx.Request] = []

    def route(self, url: str, body: object = b"", *, status: int = 200, **kwargs: Any) -> None:
        if isinstance(body, bytes):
            payload = body
        elif isinstance(body, str):
            payload = body.encode()
        else:
            payload = json.dumps(body).encode()
        self.routes[url] = Route(status=status, body=payload, **kwargs)

    def handler(self, url: str, handler: Callable[[httpx.Request], httpx.Response]) -> None:
        self.routes[url] = Route(handler=handler)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        route = self.routes.get(str(request.url))
        if route is None:
            return httpx.Response(404, content=b"")
        if route.handler is not None:
            return route.handler(request)
        return httpx.Response(route.status, content=route.body, headers=route.headers)

    @property
    def urls(self) -> list[str]:
        return [str(request.url) for request in self.requests]


def make_registry(
    web: FakeWeb,
    clock: FakeClock,
    *,
    budget: RequestBudget | None = None,
    page_size: int = 2,
    max_pages: int = 5,
    max_response_bytes: int = MAX_RESPONSE_BYTES,
) -> SourceRegistry:
    return build_registry(
        CONTACT,
        transport=httpx.MockTransport(web),
        clock=clock.wall,
        monotonic=clock.monotonic,
        sleep=clock.sleep,
        budget=budget,
        page_size=page_size,
        max_pages=max_pages,
        max_response_bytes=max_response_bytes,
    )


def lever_url(site: str, skip: int, limit: int = 2) -> str:
    return f"https://api.lever.co/v0/postings/{site}?mode=json&skip={skip}&limit={limit}"


def lever_row(row_id: str, text: str = "Synthetic Platform Engineer") -> dict[str, object]:
    return {
        "id": row_id,
        "text": text,
        "hostedUrl": f"https://jobs.lever.co/Contoso-Labs/{row_id}",
        "categories": {"location": "Synthetic City", "team": "Platform"},
        "descriptionPlain": "Maintain synthetic data pipelines for a fictional product.",
        "createdAt": 1_762_000_000_000,
        "workplaceType": "hybrid",
        "salaryRange": {"min": 100_000, "max": 120_000, "currency": "eur", "interval": "yearly"},
    }


def greenhouse_row(row_id: int = 1001) -> dict[str, object]:
    return {
        "id": row_id,
        "title": "Synthetic Backend Engineer",
        "location": {"name": "Synthetic City"},
        "absolute_url": f"https://boards.greenhouse.io/Acme-Labs/jobs/{row_id}",
        "content": "<p>Design and operate synthetic backend services.</p>",
        "updated_at": "2026-11-20T09:00:00Z",
        "pay_input_ranges": [
            {
                "min_cents": 12_000_000,
                "max_cents": 16_000_000,
                "currency_type": "USD",
                "interval": "year",
            }
        ],
    }


async def test_sources_validate_attribute_and_stop_on_refusal() -> None:
    web = FakeWeb()
    web.route(
        GREENHOUSE_JOBS_URL,
        b'{"error":"forbidden SECRET-BODY"}',
        status=403,
    )
    web.route(lever_url("Contoso-Labs", 0), {"postings": [lever_row("lev-1")]})
    clock = FakeClock()
    registry = make_registry(web, clock)

    report = await registry.collect(
        [
            FetchRequest(source="greenhouse", slug="Acme-Labs"),
            FetchRequest(source="lever", slug="Contoso-Labs"),
        ]
    )

    assert [failure.source for failure in report.failures] == ["greenhouse"]
    failure = report.failures[0]
    assert failure.refused is True
    assert "403" in failure.reason
    assert "SECRET-BODY" not in failure.reason
    assert [posting.source for posting in report.postings] == ["lever"]
    lever = report.postings[0]
    assert lever.company == "Contoso-Labs"
    assert lever.url == "https://jobs.lever.co/Contoso-Labs/lev-1"
    assert lever.attribution == "Lever board Contoso-Labs"
    assert lever.source_job_id == "lev-1"

    for request in web.requests:
        assert request.headers["user-agent"] == UA
        assert "authorization" not in request.headers
        assert "cookie" not in request.headers
        assert "proxy-authorization" not in request.headers

    used = len(web.requests)
    again = await registry.collect([FetchRequest(source="greenhouse", slug="Acme-Labs")])
    assert again.postings == ()
    assert again.failures[0].refused is True
    assert again.requests_made == 0
    assert len(web.requests) == used


@pytest.mark.parametrize("status", [401, 403, 429])
async def test_every_refusal_status_is_terminal_for_the_run(status: int) -> None:
    web = FakeWeb()
    web.route(
        GREENHOUSE_JOBS_URL,
        b"denied",
        status=status,
    )
    clock = FakeClock()
    registry = make_registry(web, clock)

    first = await registry.collect([FetchRequest(source="greenhouse", slug="Acme-Labs")])
    assert first.failures[0].refused is True
    assert str(status) in first.failures[0].reason

    seen = len(web.requests)
    second = await registry.collect([FetchRequest(source="greenhouse", slug="Acme-Labs")])
    assert second.failures[0].refused is True
    assert len(web.requests) == seen


async def test_robots_disallow_is_terminal_and_other_sources_continue() -> None:
    web = FakeWeb()
    web.route(
        "https://boards-api.greenhouse.io/robots.txt",
        "User-agent: *\nDisallow: /v1/boards\n",
    )
    web.route(
        "https://api.ashbyhq.com/posting-api/job-board/Acme?includeCompensation=true",
        {
            "jobs": [
                {
                    "title": "Synthetic Analyst",
                    "isListed": True,
                    "location": "Synthetic City",
                    "workplaceType": "hybrid",
                    "descriptionPlain": "Analyze synthetic data for a fictional product.",
                    "publishedAt": "2026-11-01T10:00:00.000Z",
                    "jobUrl": "https://jobs.ashbyhq.com/Acme/analyst",
                }
            ]
        },
    )
    clock = FakeClock()
    registry = make_registry(web, clock)

    report = await registry.collect(
        [
            FetchRequest(source="greenhouse", slug="Acme-Labs"),
            FetchRequest(source="ashby", slug="Acme"),
        ]
    )

    assert [failure.source for failure in report.failures] == ["greenhouse"]
    assert report.failures[0].refused is True
    assert "robots" in report.failures[0].reason
    assert GREENHOUSE_JOBS_URL not in web.urls
    assert [posting.source for posting in report.postings] == ["ashby"]

    seen = len(web.requests)
    again = await registry.collect([FetchRequest(source="greenhouse", slug="Acme-Labs")])
    assert again.failures[0].refused is True
    assert len(web.requests) == seen


async def test_robots_bom_still_honors_first_directive() -> None:
    web = FakeWeb()
    web.route(
        "https://boards-api.greenhouse.io/robots.txt",
        b"\xef\xbb\xbfUser-agent: *\nDisallow: /v1/boards\n",
    )
    registry = make_registry(web, FakeClock())

    report = await registry.collect([FetchRequest(source="greenhouse", slug="Acme-Labs")])

    assert [failure.source for failure in report.failures] == ["greenhouse"]
    assert report.failures[0].refused is True
    assert "robots" in report.failures[0].reason
    assert GREENHOUSE_JOBS_URL not in web.urls


async def test_robots_failure_is_honest_and_not_treated_as_allow() -> None:
    web = FakeWeb()
    web.route(
        "https://boards-api.greenhouse.io/robots.txt",
        b"upstream SECRET-MARKER",
        status=500,
    )
    web.route(lever_url("Contoso-Labs", 0), {"postings": [lever_row("lev-1")]})
    clock = FakeClock()
    registry = make_registry(web, clock)

    report = await registry.collect(
        [
            FetchRequest(source="greenhouse", slug="Acme-Labs"),
            FetchRequest(source="lever", slug="Contoso-Labs"),
        ]
    )

    assert [failure.source for failure in report.failures] == ["greenhouse"]
    assert report.failures[0].refused is False
    assert "robots" in report.failures[0].reason
    assert "SECRET-MARKER" not in report.failures[0].reason
    assert GREENHOUSE_JOBS_URL not in web.urls
    assert [posting.source for posting in report.postings] == ["lever"]


def test_robots_rules_honor_disallow_allow_and_specific_agents() -> None:
    rules = parse_robots("User-agent: *\nDisallow: /v1\nAllow: /v1/public\n")
    assert rules.allows("/v1/boards") is False
    assert rules.allows("/v1/public/jobs") is True
    assert rules.allows("/health") is True

    wildcard = parse_robots("User-agent: *\nDisallow: /*/private$\n")
    assert wildcard.allows("/v1/private") is False
    assert wildcard.allows("/v1/private/extra") is True

    specific = parse_robots(
        "User-agent: *\nDisallow: /\n\nUser-agent: Hireex\nDisallow: /v1/private\n"
    )
    assert specific.allows("/v1/boards", agent="hireex") is True
    assert specific.allows("/v1/private/jobs", agent="hireex") is False

    assert parse_robots("").allows("/anything") is True


def test_robots_comments_do_not_end_rule_groups() -> None:
    between_agent_and_rule = parse_robots(
        "User-agent: *\n# explanation between agent and directive\nDisallow: /v1/boards\n"
    )
    assert between_agent_and_rule.allows("/v1/boards/Acme/jobs") is False
    assert between_agent_and_rule.allows("/public/jobs") is True

    between_rules = parse_robots(
        "User-agent: *\nDisallow: /private\n# explanation between rules\n"
        "Disallow: /v1/boards\n"
    )
    assert between_rules.allows("/private/jobs") is False
    assert between_rules.allows("/v1/boards/Acme/jobs") is False
    assert between_rules.allows("/public/jobs") is True


def test_empty_specific_agent_group_means_allow_all() -> None:
    rules = parse_robots(
        "User-agent: *\nDisallow: /\n\nUser-agent: Hireex\n"
    )
    assert rules.allows("/v1/boards/Acme/jobs", agent="hireex") is True
    assert rules.allows("/v1/boards/Acme/jobs", agent="other") is False


def test_user_agent_requires_an_honest_explicit_contact() -> None:
    assert user_agent_for(CONTACT) == UA
    assert "Hireex" in user_agent_for("https://hireex.example/contact")
    for bad in ("", "   ", "noreply", "ops@hireex.example\r\nX-Evil: 1", "a" * 400):
        with pytest.raises(ValueError, match="contact"):
            user_agent_for(bad)


async def test_slug_validation_preserves_case_and_rejects_injection() -> None:
    web = FakeWeb()
    web.route(
        GREENHOUSE_JOBS_URL,
        {"jobs": [greenhouse_row()]},
    )
    clock = FakeClock()
    registry = make_registry(web, clock)

    report = await registry.collect([FetchRequest(source="greenhouse", slug="Acme-Labs")])
    assert [posting.company for posting in report.postings] == ["Acme-Labs"]
    assert (
        GREENHOUSE_JOBS_URL in web.urls
    )

    for bad in ("", " ../Acme", "Acme/Labs", "Acme?x=1", "Acme@evil", "Acme Labs", "-Acme"):
        with pytest.raises(ValueError, match="greenhouse"):
            await registry.collect([FetchRequest(source="greenhouse", slug=bad)])

    with pytest.raises(ValueError, match="greenhouse"):
        await registry.collect([FetchRequest(source="greenhouse")])

    with pytest.raises(ValueError, match="lever"):
        await registry.collect([FetchRequest(source="lever", slug="Contoso Labs")])

    with pytest.raises(ValueError, match="lever"):
        await registry.collect([FetchRequest(source="lever", slug="Contoso-Labs", region="us")])

    with pytest.raises(ValueError, match="remoteok"):
        await registry.collect([FetchRequest(source="remoteok", slug="anything")])

    for bad_feed in (
        "https://evil.example/api",
        "http://remoteok.com/api",
        "https://remoteok.com/api?x=1",
        "https://remoteok.com.evil.example/api",
    ):
        with pytest.raises(ValueError, match="remoteok"):
            await registry.collect([FetchRequest(source="remoteok", feed=bad_feed)])

    with pytest.raises(ValueError, match="unknown source"):
        await registry.collect([FetchRequest(source="monster", slug="x")])


async def test_dotted_ashby_slug_is_length_capped() -> None:
    slug = "a" + ".a" * 70
    assert len(slug) > 128
    web = FakeWeb()
    registry = make_registry(web, FakeClock())

    with pytest.raises(ValueError, match="ashby"):
        await registry.collect([FetchRequest(source="ashby", slug=slug)])

    assert web.requests == []


@pytest.mark.parametrize(
    ("location", "mode"),
    [
        ("Canada (Remote)", "remote"),
        ("Remote - US", "remote"),
        ("Home based - Worldwide", "remote"),
        ("Home Based - Americas; Home based - EMEA", "remote"),
        ("Office Based - London, UK", "onsite"),
        ("London (Hybrid)", "hybrid"),
        # A place without a stated mode, or two different modes, is a question.
        ("Home based - EMEA; Office Based - London, UK", None),
        ("London or Remote", None),
        ("Remote-Friendly (Travel-Required) | San Francisco, CA", None),
        ("San Francisco, CA (remote possible)", None),
        ("Berlin, non-remote", None),
        ("Hybrid remote, Dublin", None),
        ("Remoteville", None),
        ("London", None),
        ("", None),
        (None, None),
    ],
)
def test_a_mode_is_read_only_from_the_boards_own_location_wording(
    location: str | None, mode: str | None
) -> None:
    from domain.sources.ats import stated_location_mode

    assert stated_location_mode(location) == mode


async def test_greenhouse_keeps_the_mode_its_location_states() -> None:
    web = FakeWeb()
    rows = [greenhouse_row(1001), greenhouse_row(1002)]
    rows[0]["location"] = {"name": "Home based - EMEA"}
    rows[1].update(location={"name": "Remote - US"}, workplace_type="hybrid")
    web.route(GREENHOUSE_JOBS_URL, {"jobs": rows})
    registry = make_registry(web, FakeClock())

    report = await registry.collect([FetchRequest(source="greenhouse", slug="Acme-Labs")])

    # An explicit field from the board wins over the location wording.
    assert [posting.work_type for posting in report.postings] == ["remote", "hybrid"]


async def test_greenhouse_maps_original_fields_and_skips_bad_rows() -> None:
    web = FakeWeb()
    jobs_url = GREENHOUSE_JOBS_URL
    web.route(
        jobs_url,
        {
            "jobs": [
                greenhouse_row(),
                {
                    "id": 1002,
                    "title": "Bad URL",
                    "absolute_url": "javascript:alert(1)",
                    "content": "Synthetic description text.",
                },
                {"title": "Missing id", "absolute_url": "https://boards.greenhouse.io/x"},
                {
                    "id": 1003,
                    "title": "No salary",
                    "absolute_url": "https://boards.greenhouse.io/Acme-Labs/jobs/1003",
                    "content": "Synthetic description text.",
                    "pay_input_ranges": [{"min_cents": "not-a-number", "currency_type": "USD"}],
                },
            ]
        },
    )
    clock = FakeClock()
    registry = make_registry(web, clock)

    report = await registry.collect([FetchRequest(source="greenhouse", slug="Acme-Labs")])

    assert report.failures == ()
    assert [posting.source_job_id for posting in report.postings] == ["1001", "1003"]
    first = report.postings[0]
    assert first.source == "greenhouse"
    assert first.title == "Synthetic Backend Engineer"
    assert first.company == "Acme-Labs"
    assert first.location == "Synthetic City"
    assert first.url == "https://boards.greenhouse.io/Acme-Labs/jobs/1001"
    assert first.attribution == "Greenhouse board Acme-Labs"
    assert first.work_type is None
    assert first.description == "<p>Design and operate synthetic backend services.</p>"
    assert first.salary_min == Decimal("120000")
    assert first.salary_max == Decimal("160000")
    assert first.salary_currency == "USD"
    assert first.salary_period == "year"
    assert first.posted_at == datetime(2026, 11, 20, 9, 0, tzinfo=UTC)
    assert first.collected_at == clock.wall()
    assert report.postings[1].salary_min is None
    assert report.postings[1].salary_currency is None


async def test_lever_eu_base_only_when_explicitly_selected() -> None:
    web = FakeWeb()
    web.route(
        "https://api.eu.lever.co/v0/postings/Contoso-Labs?mode=json&skip=0&limit=2",
        {"postings": [lever_row("lev-eu")]},
    )
    clock = FakeClock()
    registry = make_registry(web, clock)

    report = await registry.collect(
        [FetchRequest(source="lever", slug="Contoso-Labs", region="eu")]
    )

    assert report.failures == ()
    assert report.postings[0].source_job_id == "lev-eu"
    assert all("api.eu.lever.co" in url for url in web.urls)
    assert not any("api.lever.co" in url and "api.eu." not in url for url in web.urls)


async def test_greenhouse_prefers_first_published_then_updated_at() -> None:
    first = greenhouse_row(1001)
    first["first_published"] = "2026-10-01T00:00:00Z"
    first["updated_at"] = "2026-11-20T09:00:00Z"
    second = greenhouse_row(1002)
    second.pop("first_published", None)
    web = FakeWeb()
    web.route(GREENHOUSE_JOBS_URL, {"jobs": [first, second]})
    registry = make_registry(web, FakeClock())

    report = await registry.collect([FetchRequest(source="greenhouse", slug="Acme-Labs")])

    assert report.failures == ()
    assert report.postings[0].posted_at == datetime(2026, 10, 1, tzinfo=UTC)
    assert report.postings[1].posted_at == datetime(2026, 11, 20, 9, 0, tzinfo=UTC)


@pytest.mark.parametrize("bad_salary", [1e30, 10**40, "9" * 10_000])
async def test_unrepresentable_salary_is_contained_and_later_sources_continue(
    bad_salary: object,
) -> None:
    row = greenhouse_row()
    row["pay_input_ranges"] = [
        {
            "min_cents": bad_salary,
            "max_cents": bad_salary,
            "currency_type": "USD",
            "interval": "year",
        }
    ]
    web = FakeWeb()
    web.route(GREENHOUSE_JOBS_URL, {"jobs": [row]})
    web.route(lever_url("Contoso-Labs", 0), {"postings": [lever_row("lev-1")]})
    registry = make_registry(web, FakeClock())

    report = await registry.collect(
        [
            FetchRequest(source="greenhouse", slug="Acme-Labs"),
            FetchRequest(source="lever", slug="Contoso-Labs"),
        ]
    )

    assert amount_value(bad_salary) is None
    assert report.failures == ()
    assert [posting.source for posting in report.postings] == ["greenhouse", "lever"]
    greenhouse = report.postings[0]
    assert (
        greenhouse.salary_min,
        greenhouse.salary_max,
        greenhouse.salary_currency,
        greenhouse.salary_period,
    ) == NO_SALARY
    assert report.postings[1].salary_min == Decimal("100000.00")


async def test_ashby_only_returns_explicitly_listed_jobs() -> None:
    def job(key: str, **fields: object) -> dict[str, object]:
        return {
            "title": f"Synthetic {key}",
            "jobUrl": f"https://jobs.ashbyhq.com/Acme/{key}",
            "descriptionPlain": "Fictional role for board visibility tests.",
            **fields,
        }

    web = FakeWeb()
    web.route(
        "https://api.ashbyhq.com/posting-api/job-board/Acme?includeCompensation=true",
        {
            "jobs": [
                job("first", isListed=True),
                job("link-only", isListed=False),
                job("missing"),
                job("null", isListed=None),
                job("string", isListed="true"),
                job("number", isListed=1),
                job("last", isListed=True),
            ]
        },
    )
    async with make_registry(web, FakeClock()) as registry:
        report = await registry.collect([FetchRequest(source="ashby", slug="Acme")])

    assert report.failures == ()
    assert [posting.title for posting in report.postings] == ["Synthetic first", "Synthetic last"]


async def test_ashby_maps_structured_compensation_only() -> None:
    web = FakeWeb()
    web.route(
        "https://api.ashbyhq.com/posting-api/job-board/Acme?includeCompensation=true",
        {
            "jobs": [
                {
                    "title": "Synthetic Data Steward",
                    "isListed": True,
                    "location": "Synthetic City",
                    "workplaceType": "Hybrid",
                    "descriptionPlain": "Curate synthetic datasets for a fictional product.",
                    "publishedAt": "2026-11-01T10:00:00.000Z",
                    "jobUrl": "https://jobs.ashbyhq.com/Acme/steward",
                    "compensation": {
                        "summaryComponents": [
                            {
                                "compensationType": "Salary",
                                "interval": "yearly",
                                "minValue": 90_000,
                                "maxValue": 110_000,
                                "currencyCode": "EUR",
                            },
                            {
                                "compensationType": "Equity",
                                "interval": "yearly",
                                "minValue": 10_000,
                                "maxValue": 20_000,
                                "currencyCode": "EUR",
                            },
                        ]
                    },
                },
                {
                    "title": "Unstructured Pay",
                    "isListed": True,
                    "location": "Synthetic City",
                    "workplaceType": "flexible",
                    "descriptionPlain": "Prose salary ranges must not be parsed.",
                    "publishedAt": "2026-11-02T10:00:00Z",
                    "jobUrl": "https://jobs.ashbyhq.com/Acme/unstructured",
                    "compensation": {"summaryComponents": [{"compensationType": "Salary"}]},
                },
            ]
        },
    )
    clock = FakeClock()
    registry = make_registry(web, clock)

    report = await registry.collect([FetchRequest(source="ashby", slug="Acme")])

    assert report.failures == ()
    assert [posting.source for posting in report.postings] == ["ashby", "ashby"]
    first, second = report.postings
    assert first.company == "Acme"
    assert first.attribution == "Ashby board Acme"
    assert first.work_type == "hybrid"
    assert first.url == "https://jobs.ashbyhq.com/Acme/steward"
    assert first.salary_min == Decimal("90000")
    assert first.salary_max == Decimal("110000")
    assert first.salary_currency == "EUR"
    assert first.salary_period == "year"
    assert first.posted_at == datetime(2026, 11, 1, 10, 0, tzinfo=UTC)
    assert second.work_type is None
    assert second.salary_min is None
    assert second.salary_currency is None


async def test_ashby_accepts_official_interval_tokens() -> None:
    tokens = {
        "1 YEAR": "year",
        "1 MONTH": "month",
        "1 DAY": "day",
        "1 HOUR": "hour",
    }
    jobs = []
    for index, token in enumerate(tokens):
        jobs.append(
            {
                "title": f"Synthetic Role {index}",
                "isListed": True,
                "location": "Synthetic City",
                "workplaceType": "remote",
                "descriptionPlain": "Synthetic role used to verify interval parsing.",
                "jobUrl": f"https://jobs.ashbyhq.com/Acme/role-{index}",
                "compensation": {
                    "summaryComponents": [
                        {
                            "compensationType": "Salary",
                            "interval": token,
                            "minValue": 100,
                            "maxValue": 200,
                            "currencyCode": "USD",
                        }
                    ]
                },
            }
        )
    web = FakeWeb()
    web.route(
        "https://api.ashbyhq.com/posting-api/job-board/Acme?includeCompensation=true",
        {"jobs": jobs},
    )
    registry = make_registry(web, FakeClock())

    report = await registry.collect([FetchRequest(source="ashby", slug="Acme")])

    assert report.failures == ()
    assert [(posting.salary_min, posting.salary_period) for posting in report.postings] == [
        (Decimal("100.00"), period) for period in tokens.values()
    ]


@pytest.mark.parametrize("url", [
    None,
    123,
    "https://example.org/apply",
    "https://remoteok.com.example.org/remote-jobs/1",
    "https://remoteok.com@other.example/remote-jobs/1",
    "https://remoteok.com:4430/remote-jobs/1",
    "https://remoteok.com/api",
    "https://remoteok.com/remote-jobs/",
    "https://remoteok.com/jobs/../api",
    "https://remoteok.com/remote-jobs/%2e%2e",
    "https://remoteok.com/remote-jobs/1\\other",
])
async def test_remoteok_drops_invalid_backlinks_before_the_limit(url: object) -> None:
    from core.sources.remote_rss import adapter as legacy

    from domain.sources.remoteok import CANONICAL_FEED

    row = {
        "id": "1", "position": "Engineer", "company": "Synthetic",
        "description": "Synthetic description.", "apply_url": "https://example.org/apply",
    }
    if url is not None:
        row["url"] = url
    valid = "https://remoteOK.com/remote-jobs/remote-synthetic-engineer-2?ref=api"
    items = [row, {**row, "id": "2", "url": valid}]
    web = FakeWeb()
    web.route(CANONICAL_FEED, items)
    report = await make_registry(web, FakeClock()).collect([FetchRequest(source="remoteok")])
    assert [posting.url for posting in report.postings] == [valid]
    old = legacy.RemoteOKAdapter()
    async with httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, json=items)
    )) as client:
        old._client = client
        result = await old.search_jobs("Engineer", limit=1)
    assert [posting["job_posting_url"] for posting in result] == [valid]


async def test_remoteok_skips_metadata_and_keeps_attribution() -> None:
    web = FakeWeb()
    web.route(
        "https://remoteok.com/api",
        [
            {"legal": "See https://remoteok.com/legal for attribution."},
            {
                "id": "123",
                "slug": "acme-synthetic-engineer",
                "position": "Synthetic Engineer",
                "company": "Remote Synthetic",
                "description": "<p>Build synthetic services from anywhere.</p>",
                "date": "2026-11-02T12:00:00+00:00",
                "url": "https://remoteok.com/remote-jobs/acme-synthetic-engineer",
                "tags": ["python", "data"],
                "salary_min": 100_000,
                "salary_max": 130_000,
            },
            {"id": 5, "position": "No URL"},
            {
                "id": "9",
                "position": "Unsafe URL",
                "url": "javascript:alert(1)",
                "description": "Synthetic description text.",
            },
            "not-a-row",
        ],
    )
    clock = FakeClock()
    registry = make_registry(web, clock)

    report = await registry.collect([FetchRequest(source="remoteok")])

    assert report.failures == ()
    assert len(report.postings) == 1
    posting = report.postings[0]
    assert posting.source == "remoteok"
    assert posting.source_job_id == "123"
    assert posting.title == "Synthetic Engineer"
    assert posting.company == "Remote Synthetic"
    assert posting.url == "https://remoteok.com/remote-jobs/acme-synthetic-engineer"
    assert posting.attribution == "Remote OK"
    assert posting.work_type == "remote"
    assert posting.keywords == ("python", "data")
    assert posting.description == "<p>Build synthetic services from anywhere.</p>"
    assert posting.posted_at == datetime(2026, 11, 2, 12, 0, tzinfo=UTC)
    assert posting.salary_min is None
    assert posting.salary_currency is None


async def test_lever_pagination_counts_every_page_and_stays_bounded() -> None:
    pages = {
        0: [lever_row("lev-1"), lever_row("lev-2")],
        2: [lever_row("lev-3"), lever_row("lev-4")],
        4: [],
    }

    def page(request: httpx.Request) -> httpx.Response:
        skip = int(request.url.params.get("skip", "0"))
        return httpx.Response(200, content=json.dumps({"postings": pages[skip]}).encode())

    web = FakeWeb()
    for skip in pages:
        web.handler(lever_url("Contoso-Labs", skip), page)
    clock = FakeClock()
    budget = RequestBudget(max_requests=4)
    registry = make_registry(web, clock, budget=budget, page_size=2, max_pages=5)

    report = await registry.collect([FetchRequest(source="lever", slug="Contoso-Labs")])

    assert report.failures == ()
    assert len(report.postings) == 4
    assert report.requests_made == 4
    assert budget.used == 4
    assert [url.split("skip=")[1].split("&")[0] for url in web.urls if "postings" in url] == [
        "0",
        "2",
        "4",
    ]
    assert len(clock.sleeps) == 3
    assert all(abs(seconds - 1.0) < 1e-9 for seconds in clock.sleeps)

    posting = report.postings[0]
    assert posting.work_type == "hybrid"
    assert posting.salary_currency == "EUR"
    assert posting.salary_period == "year"
    assert posting.posted_at == datetime(2025, 11, 1, 12, 26, 40, tzinfo=UTC)


async def test_lever_maps_official_salary_interval_aliases() -> None:
    aliases = {
        "per-year-salary": "year",
        "per-month-salary": "month",
        "per-hour-wage": "hour",
    }
    rows = []
    for index, token in enumerate(aliases):
        row = lever_row(f"lev-{index}")
        row["salaryRange"] = {
            "min": 100,
            "max": 200,
            "currency": "USD",
            "interval": token,
        }
        rows.append(row)
    web = FakeWeb()
    web.route(lever_url("Contoso-Labs", 0, limit=5), {"postings": rows})
    registry = make_registry(web, FakeClock(), page_size=5)

    report = await registry.collect([FetchRequest(source="lever", slug="Contoso-Labs")])

    assert report.failures == ()
    assert [posting.salary_period for posting in report.postings] == list(aliases.values())


async def test_lever_budget_and_page_limit_stop_before_unbounded_crawling() -> None:
    def page(request: httpx.Request) -> httpx.Response:
        skip = int(request.url.params.get("skip", "0"))
        return httpx.Response(
            200,
            content=json.dumps(
                {"postings": [lever_row(f"lev-{skip + 1}"), lever_row(f"lev-{skip + 2}")]}
            ).encode(),
        )

    web = FakeWeb()
    for skip in (0, 2, 4, 6):
        web.handler(lever_url("Contoso-Labs", skip), page)
    clock = FakeClock()
    budget = RequestBudget(max_requests=3)
    registry = make_registry(web, clock, budget=budget, page_size=2, max_pages=5)

    report = await registry.collect([FetchRequest(source="lever", slug="Contoso-Labs")])

    assert len(report.postings) == 4
    assert report.failures[0].refused is False
    assert "budget" in report.failures[0].reason
    assert budget.used == 3

    web2 = FakeWeb()
    for skip in (0, 2, 4):
        web2.handler(lever_url("Contoso-Labs", skip), page)
    clock2 = FakeClock()
    registry2 = make_registry(
        web2,
        clock2,
        budget=RequestBudget(max_requests=10),
        page_size=2,
        max_pages=3,
    )
    bounded = await registry2.collect([FetchRequest(source="lever", slug="Contoso-Labs")])
    assert len(bounded.postings) == 6
    assert bounded.failures[0].refused is False
    assert "pagination" in bounded.failures[0].reason
    assert len([url for url in web2.urls if "postings" in url]) == 3


async def test_redirects_and_oversized_or_malformed_bodies_are_contained() -> None:
    web = FakeWeb()
    web.route(
        GREENHOUSE_JOBS_URL,
        b"",
        status=302,
        headers={"location": "https://evil.example/collect"},
    )
    clock = FakeClock()
    registry = make_registry(web, clock)

    redirect = await registry.collect([FetchRequest(source="greenhouse", slug="Acme-Labs")])
    assert redirect.failures[0].refused is False
    assert "redirect" in redirect.failures[0].reason
    assert "evil.example" not in " ".join(web.urls)

    web2 = FakeWeb()
    web2.route(
        GREENHOUSE_JOBS_URL,
        b"{not-json SECRET-MARKER",
    )
    malformed = await make_registry(web2, FakeClock()).collect(
        [FetchRequest(source="greenhouse", slug="Acme-Labs")]
    )
    assert malformed.failures[0].refused is False
    assert "malformed JSON" in malformed.failures[0].reason
    assert "SECRET-MARKER" not in malformed.failures[0].reason

    web3 = FakeWeb()
    web3.route(
        GREENHOUSE_JOBS_URL,
        b'{"jobs": []} SECRET-MARKER-PADDING',
    )
    oversized = await make_registry(web3, FakeClock(), max_response_bytes=16).collect(
        [FetchRequest(source="greenhouse", slug="Acme-Labs")]
    )
    assert oversized.failures[0].refused is False
    assert "size" in oversized.failures[0].reason
    assert "SECRET-MARKER" not in oversized.failures[0].reason


async def test_default_cap_accepts_multi_megabyte_valid_board() -> None:
    padding = "x" * (2 * 1024 * 1024 + 1024)
    row = greenhouse_row()
    row["content"] = f"<p>{padding}</p>"
    web = FakeWeb()
    web.route(
        GREENHOUSE_JOBS_URL,
        {"jobs": [row]},
    )
    registry = make_registry(web, FakeClock())

    report = await registry.collect([FetchRequest(source="greenhouse", slug="Acme-Labs")])

    assert report.failures == ()
    assert len(report.postings) == 1
    assert len(report.postings[0].description) > 2 * 1024 * 1024
    assert MAX_RESPONSE_BYTES >= 32 * 1024 * 1024


async def test_startup_builds_no_outbound_sockets(monkeypatch: pytest.MonkeyPatch) -> None:
    violations: list[object] = []

    def refuse_connect(sock: socket.socket, address: object) -> None:
        violations.append(address)
        raise PermissionError("outbound connection refused")

    monkeypatch.setattr(socket.socket, "connect", refuse_connect)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse_connect)
    web = FakeWeb()
    registry = make_registry(web, FakeClock())

    assert isinstance(registry, SourceRegistry)
    assert registry.sources == (
        "greenhouse",
        "lever",
        "ashby",
        "remoteok",
        "smartrecruiters",
        "workable",
        "rippling",
        "airtable",
        "jobicy",
    )
    assert violations == []
    assert web.requests == []


async def test_fetcher_wall_clock_timeout_is_sanitized() -> None:
    class HangingResponse:
        status_code = 200

        async def aiter_bytes(self):
            await asyncio.Event().wait()
            yield b""

    class HangingStream:
        async def __aenter__(self) -> HangingResponse:
            return HangingResponse()

        async def __aexit__(self, *arguments: object) -> bool:
            return False

    class HangingClient:
        def stream(self, *arguments: object, **keywords: object) -> HangingStream:
            return HangingStream()

    clock = FakeClock()
    fetcher = HttpFetcher(
        client=HangingClient(),  # type: ignore[arg-type]
        user_agent=UA,
        budget=RequestBudget(),
        limiter=PoliteLimiter(
            monotonic=clock.monotonic,
            sleep=clock.sleep,
            min_interval=1.0,
        ),
        request_timeout=0.01,
    )

    with pytest.raises(SourceFailure, match="timed out") as caught:
        await fetcher.get("https://boards-api.greenhouse.io/v1/boards/Acme/jobs", "greenhouse")

    assert "SECRET" not in str(caught.value)
    assert source_base.DEFAULT_REQUEST_TIMEOUT == 45.0


async def test_registry_async_context_manager_closes_the_client() -> None:
    registry = make_registry(FakeWeb(), FakeClock())
    calls: list[bool] = []
    original = registry.aclose

    async def tracked_close() -> None:
        calls.append(True)
        await original()

    registry.aclose = tracked_close  # type: ignore[method-assign]

    async with registry as entered:
        assert entered is registry
        assert calls == []

    assert calls == [True]


async def test_stream_reports_unknown_source_and_closes_cleanly() -> None:
    registry = make_registry(FakeWeb(), FakeClock())
    with pytest.raises(ValueError, match="unknown source"):
        await registry.collect([FetchRequest(source="indeed", slug="x")])
    with pytest.raises(SourceFailure):
        async for _ in registry.stream(FetchRequest(source="greenhouse", slug="Acme-Labs")):
            pass


def test_request_timeout_default_is_publicly_exported() -> None:
    from domain.sources import DEFAULT_REQUEST_TIMEOUT

    assert DEFAULT_REQUEST_TIMEOUT == 45.0
    assert source_base.DEFAULT_REQUEST_TIMEOUT == DEFAULT_REQUEST_TIMEOUT


async def test_failed_adapter_factory_is_a_source_failure_and_other_sources_continue() -> None:
    from domain.sources.registry import AdapterEntry, register_adapter, unregister_adapter

    def broken(_runtime: object) -> object:
        raise RuntimeError("PRIVATE FACTORY ERROR")

    entry = AdapterEntry(name="zz_broken", label="Broken test source", factory=broken)
    register_adapter(entry)
    web = FakeWeb()
    web.route("https://remoteok.com/api", [])
    try:
        async with make_registry(web, FakeClock()) as registry:
            report = await registry.collect([
                FetchRequest(source="zz_broken"), FetchRequest(source="remoteok")
            ])
        assert len(report.failures) == 1 and report.failures[0].source == "zz_broken"
        assert report.failures[0].reason == "source adapter could not be initialized"
        assert "https://remoteok.com/api" in web.urls
    finally:
        unregister_adapter(entry.name)


def test_source_names_are_the_registry_builtins() -> None:
    from domain.sources import SOURCE_NAMES
    from domain.sources.registry import (
        AdapterEntry,
        list_adapters,
        register_adapter,
        unregister_adapter,
    )

    builtins = (
        "greenhouse",
        "lever",
        "ashby",
        "remoteok",
        "smartrecruiters",
        "workable",
        "rippling",
        "airtable",
    )
    assert builtins == SOURCE_NAMES
    assert tuple(entry.name for entry in list_adapters()[:8]) == SOURCE_NAMES

    entry = AdapterEntry(
        name="zz_probe_built",
        label="Probe Built",
        description="A test-only board.",
        slug_pattern="[A-Za-z0-9][A-Za-z0-9_-]{0,63}",
        factory=lambda runtime: runtime,
    )
    register_adapter(entry)
    try:
        assert builtins == SOURCE_NAMES
    finally:
        unregister_adapter("zz_probe_built")


async def test_plugin_adapter_is_built_and_collects() -> None:
    from collections.abc import AsyncIterator
    from datetime import UTC, datetime

    from domain.sources.registry import (
        AdapterEntry,
        register_adapter,
        unregister_adapter,
    )

    collected = datetime(2026, 12, 8, 9, tzinfo=UTC)

    class ProbeAdapter:
        source = "zz_probe_built"

        def __init__(self, runtime: object) -> None:
            self.runtime = runtime

        async def fetch(self, request: FetchRequest) -> AsyncIterator[RawPosting]:
            if request.slug != "acme":
                raise ValueError("zz_probe_built board token is invalid")
            yield RawPosting(
                source=self.source,
                source_job_id="probe-1",
                url="https://boards.example.test/probe/acme/1",
                title="Probe Engineer",
                company="Acme",
                location="Remote",
                work_type="remote",
                salary_min=None,
                salary_max=None,
                salary_currency=None,
                salary_period=None,
                keywords=("python",),
                description="Probe posting.",
                attribution="Probe board acme",
                posted_at=collected,
                collected_at=collected,
            )

    register_adapter(
        AdapterEntry(
            name="zz_probe_built",
            label="Probe Built",
            description="A test-only board.",
            slug_pattern="[A-Za-z0-9][A-Za-z0-9_-]{0,63}",
            factory=ProbeAdapter,
        )
    )
    try:
        async with make_registry(FakeWeb(), FakeClock()) as registry:
            assert "zz_probe_built" in registry.sources
            report = await registry.collect(
                [FetchRequest(source="zz_probe_built", slug="acme")]
            )
            assert report.failures == ()
            assert [posting.source for posting in report.postings] == ["zz_probe_built"]
    finally:
        unregister_adapter("zz_probe_built")


def test_defaults_are_explicit_and_build_requires_a_contact() -> None:
    assert DEFAULT_PAGE_SIZE == 100
    request = FetchRequest(source="greenhouse", slug="Acme-Labs")
    assert request.feed is None
    assert request.region is None
    assert SourceRefused.__mro__[1] is SourceFailure
    with pytest.raises(TypeError):
        build_registry()  # type: ignore[call-arg]
    assert RawPosting is not None
