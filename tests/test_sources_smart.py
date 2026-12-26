"""SmartRecruiters, Workable and Rippling adapters over a fake HTTP boundary.

Every request is answered by a deterministic transport with synthetic rows. No
socket is opened, no board is enumerated, and the live services are never
contacted from this suite.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal

import httpx
import pytest

from domain.sources import (
    FetchRequest,
    RequestBudget,
    build_registry,
)

pytestmark = pytest.mark.usefixtures("reopened_sources")

CONTACT = "ops@hireex.example"

SR_BASE = "https://api.smartrecruiters.com/v1/companies/Acme/postings"
WK_URL = "https://apply.workable.com/api/v1/widget/accounts/acme?details=true"
RP_BASE = "https://api.rippling.com/platform/api/ats/v1/board/acme/jobs"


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


class FakeWeb:
    def __init__(self) -> None:
        self.routes: dict[str, tuple[int, bytes]] = {}
        self.requests: list[httpx.Request] = []

    def route(self, url: str, body: object, *, status: int = 200) -> None:
        if isinstance(body, bytes):
            payload = body
        elif isinstance(body, str):
            payload = body.encode()
        else:
            payload = json.dumps(body).encode()
        self.routes[url] = (status, payload)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        status, body = self.routes.get(str(request.url), (404, b""))
        return httpx.Response(status, content=body)

    @property
    def urls(self) -> list[str]:
        return [str(request.url) for request in self.requests]


def make_registry(
    web: FakeWeb, clock: FakeClock, *, budget: RequestBudget | None = None
) -> object:
    return build_registry(
        CONTACT,
        transport=httpx.MockTransport(web),
        clock=clock.wall,
        monotonic=clock.monotonic,
        sleep=clock.sleep,
        budget=budget or RequestBudget(max_requests=20),
        page_size=2,
        max_pages=3,
    )


def sr_row(job_id: str, *, remote: bool = False, hybrid: bool = False) -> dict[str, object]:
    return {
        "id": job_id,
        "name": f"Synthetic Role {job_id}",
        "releasedDate": "2026-12-02T13:23:09.172Z",
        "location": {
            "city": "Synthetic City",
            "region": "Remote",
            "country": "XX",
            "remote": remote,
            "hybrid": hybrid,
            "fullLocation": "Synthetic City, Remote",
        },
    }


def sr_detail(job_id: str) -> dict[str, object]:
    return {
        "id": job_id,
        "postingUrl": f"https://jobs.smartrecruiters.com/Acme/{job_id}-synthetic-role",
        "language": {"code": "en", "label": "English"},
        "jobAd": {
            "sections": {
                "companyDescription": {"title": "Company", "text": "<p>Fictional company.</p>"},
                "jobDescription": {"title": "Role", "text": "<p>Build synthetic systems.</p>"},
            }
        },
    }


async def test_smartrecruiters_maps_pages_and_detail_fields() -> None:
    web = FakeWeb()
    web.route(
        f"{SR_BASE}?limit=2&offset=0",
        {"offset": 0, "limit": 2, "totalFound": 3, "content": [sr_row("sr-1"), sr_row("sr-2")]},
    )
    web.route(
        f"{SR_BASE}?limit=2&offset=2",
        {"offset": 2, "limit": 2, "totalFound": 3, "content": [sr_row("sr-3", hybrid=True)]},
    )
    for job_id in ("sr-1", "sr-2", "sr-3"):
        web.route(f"{SR_BASE}/{job_id}", sr_detail(job_id))
    clock = FakeClock()

    report = await make_registry(web, clock).collect(
        [FetchRequest(source="smartrecruiters", slug="Acme")]
    )

    assert report.failures == ()
    assert [posting.source_job_id for posting in report.postings] == ["sr-1", "sr-2", "sr-3"]
    first = report.postings[0]
    assert first.title == "Synthetic Role sr-1"
    assert first.company == "Acme"
    assert first.location == "Synthetic City, Remote"
    assert first.work_type is None
    assert report.postings[2].work_type == "hybrid"
    assert first.url == "https://jobs.smartrecruiters.com/Acme/sr-1-synthetic-role"
    assert first.description == "<p>Fictional company.</p>\n<p>Build synthetic systems.</p>"
    assert first.attribution == "SmartRecruiters board Acme"
    assert first.posted_at == datetime(2026, 12, 2, 13, 23, 9, 172000, tzinfo=UTC)
    assert first.salary_min is None and first.salary_currency is None
    assert all(
        "authorization" not in request.headers and "cookie" not in request.headers
        for request in web.requests
    )


async def test_smartrecruiters_refusal_is_terminal() -> None:
    web = FakeWeb()
    web.route(f"{SR_BASE}?limit=2&offset=0", b"denied SECRET", status=403)
    registry = make_registry(web, FakeClock())

    first = await registry.collect([FetchRequest(source="smartrecruiters", slug="Acme")])
    assert first.failures[0].refused is True
    assert "403" in first.failures[0].reason
    assert "SECRET" not in first.failures[0].reason

    seen = len(web.requests)
    second = await registry.collect([FetchRequest(source="smartrecruiters", slug="Acme")])
    assert second.failures[0].refused is True
    assert len(web.requests) == seen


async def test_smartrecruiters_robots_disallow_stops_before_the_feed() -> None:
    web = FakeWeb()
    web.route(
        "https://api.smartrecruiters.com/robots.txt",
        "User-agent: *\nDisallow: /v1/companies\n",
    )
    registry = make_registry(web, FakeClock())

    report = await registry.collect([FetchRequest(source="smartrecruiters", slug="Acme")])

    assert report.failures[0].refused is True
    assert "robots" in report.failures[0].reason
    assert f"{SR_BASE}?limit=2&offset=0" not in web.urls


async def test_smartrecruiters_rejects_injected_slugs() -> None:
    web = FakeWeb()
    registry = make_registry(web, FakeClock())

    for bad in ("", "../Acme", "Acme/Labs", "Acme?x=1", "Acme Labs", "-Acme"):
        with pytest.raises(ValueError, match="smartrecruiters"):
            await registry.collect([FetchRequest(source="smartrecruiters", slug=bad)])
    assert web.requests == []


def workable_row(shortcode: str, *, telecommuting: bool) -> dict[str, object]:
    return {
        "title": f"Synthetic Role {shortcode}",
        "shortcode": shortcode,
        "employment_type": "Full-time",
        "telecommuting": telecommuting,
        "department": "Engineering",
        "url": f"https://apply.workable.com/j/{shortcode}",
        "published_on": "2026-12-01",
        "created_at": "2026-10-14",
        "country": "United States",
        "city": "Durham",
        "state": "North Carolina",
        "description": "<p>Maintain synthetic services.</p>",
    }


async def test_workable_maps_published_widget_fields() -> None:
    web = FakeWeb()
    web.route(
        WK_URL,
        {
            "name": "Acme",
            "description": "<p>Fictional.</p>",
            "jobs": [
                workable_row("WK-1", telecommuting=True),
                workable_row("WK-2", telecommuting=False),
            ],
        },
    )
    clock = FakeClock()

    report = await make_registry(web, clock).collect(
        [FetchRequest(source="workable", slug="acme")]
    )

    assert report.failures == ()
    assert [posting.source_job_id for posting in report.postings] == ["WK-1", "WK-2"]
    first = report.postings[0]
    assert first.title == "Synthetic Role WK-1"
    assert first.company == "acme"
    assert first.location == "Durham, North Carolina, United States"
    assert first.work_type == "remote"
    assert report.postings[1].work_type is None
    assert first.url == "https://apply.workable.com/j/WK-1"
    assert first.description == "<p>Maintain synthetic services.</p>"
    assert first.attribution == "Workable board acme"
    assert first.posted_at == datetime(2026, 12, 1, tzinfo=UTC)
    assert first.salary_min is None


async def test_workable_refusal_and_robots_disallow_stop() -> None:
    web = FakeWeb()
    web.route(WK_URL, b"denied", status=429)
    registry = make_registry(web, FakeClock())

    report = await registry.collect([FetchRequest(source="workable", slug="acme")])
    assert report.failures[0].refused is True
    assert "429" in report.failures[0].reason

    other = FakeWeb()
    other.route(
        "https://apply.workable.com/robots.txt",
        "User-agent: *\nDisallow: /api/v1/widget\n",
    )
    blocked = await make_registry(other, FakeClock()).collect(
        [FetchRequest(source="workable", slug="acme")]
    )
    assert blocked.failures[0].refused is True
    assert WK_URL not in other.urls


async def test_workable_rejects_bad_accounts() -> None:
    web = FakeWeb()
    registry = make_registry(web, FakeClock())

    for bad in ("", "Acme Corp", "Acme/Other", "../acme"):
        with pytest.raises(ValueError, match="workable"):
            await registry.collect([FetchRequest(source="workable", slug=bad)])
    assert web.requests == []


def rippling_row(uuid: str) -> dict[str, object]:
    return {
        "uuid": uuid,
        "name": f"Synthetic Role {uuid}",
        "department": {"id": "Engineering", "label": "Engineering"},
        "url": f"https://ats.rippling.com/acme/jobs/{uuid}",
        "workLocation": {"label": "XX", "id": "XX"},
    }


def rippling_detail(uuid: str) -> dict[str, object]:
    return {
        "uuid": uuid,
        "name": f"Synthetic Role {uuid}",
        "companyName": "Acme",
        "url": f"https://ats.rippling.com/acme/jobs/{uuid}",
        "createdOn": "2026-08-12T12:08:39.818000-07:00",
        "workLocations": ["New York, NY", "Remote"],
        "description": {
            "company": "<p>Fictional company.</p>",
            "role": "<p>Build synthetic systems.</p>",
        },
        "payRangeDetails": [
            {
                "location": "SF, NY",
                "currency": "USD",
                "frequency": "YEAR",
                "rangeStart": 195000.0,
                "rangeEnd": 215000.0,
                "isRemote": False,
                "isRemoteJob": True,
            }
        ],
    }


async def test_rippling_deduplicates_rows_and_maps_detail_fields() -> None:
    web = FakeWeb()
    web.route(
        RP_BASE,
        [
            rippling_row("rp-1"),
            rippling_row("rp-1"),
            rippling_row("rp-2"),
        ],
    )
    for uuid in ("rp-1", "rp-2"):
        web.route(f"{RP_BASE}/{uuid}", rippling_detail(uuid))
    clock = FakeClock()

    report = await make_registry(web, clock).collect(
        [FetchRequest(source="rippling", slug="acme")]
    )

    assert report.failures == ()
    assert [posting.source_job_id for posting in report.postings] == ["rp-1", "rp-2"]
    first = report.postings[0]
    assert first.title == "Synthetic Role rp-1"
    assert first.company == "acme"
    assert first.location == "New York, NY, Remote"
    assert first.work_type is None
    assert first.salary_min == Decimal("195000.00")
    assert first.salary_max == Decimal("215000.00")
    assert first.salary_currency == "USD"
    assert first.salary_period == "year"
    assert first.description == "<p>Fictional company.</p>\n<p>Build synthetic systems.</p>"
    assert first.attribution == "Rippling board acme"
    assert first.posted_at == datetime(2026, 8, 12, 19, 8, 39, 818000, tzinfo=UTC)
    detail_requests = [url for url in web.urls if url.endswith("rp-1")]
    assert detail_requests == [f"{RP_BASE}/rp-1"]


async def test_rippling_refusal_robots_and_bad_slugs() -> None:
    web = FakeWeb()
    web.route(RP_BASE, b"denied", status=401)
    report = await make_registry(web, FakeClock()).collect(
        [FetchRequest(source="rippling", slug="acme")]
    )
    assert report.failures[0].refused is True
    assert "401" in report.failures[0].reason

    other = FakeWeb()
    other.route(
        "https://api.rippling.com/robots.txt",
        "User-agent: *\nDisallow: /platform/api/ats\n",
    )
    blocked = await make_registry(other, FakeClock()).collect(
        [FetchRequest(source="rippling", slug="acme")]
    )
    assert blocked.failures[0].refused is True
    assert RP_BASE not in other.urls

    invalid = FakeWeb()
    registry = make_registry(invalid, FakeClock())
    for bad in ("", "Acme Labs", "Acme/Other", "../acme"):
        with pytest.raises(ValueError, match="rippling"):
            await registry.collect([FetchRequest(source="rippling", slug=bad)])
    assert invalid.requests == []


async def test_budget_exhaustion_mid_rippling_is_reported_not_hidden() -> None:
    web = FakeWeb()
    web.route(RP_BASE, [rippling_row("rp-1")])
    web.route(f"{RP_BASE}/rp-1", rippling_detail("rp-1"))
    registry = make_registry(web, FakeClock(), budget=RequestBudget(max_requests=2))

    report = await registry.collect([FetchRequest(source="rippling", slug="acme")])

    assert report.postings == ()
    assert report.failures[0].refused is False
    assert "budget" in report.failures[0].reason


async def test_smartrecruiters_detail_pages_pass_robots_like_the_list() -> None:
    web = FakeWeb()
    web.route(
        "https://api.smartrecruiters.com/robots.txt",
        "User-agent: *\nDisallow: /v1/companies/Acme/postings/\n",
    )
    page = {"offset": 0, "limit": 2, "totalFound": 1, "content": [sr_row("sr-1")]}
    web.route(f"{SR_BASE}?limit=2&offset=0", page)

    report = await make_registry(web, FakeClock()).collect(
        [FetchRequest(source="smartrecruiters", slug="Acme")]
    )

    assert report.postings == ()
    assert report.failures[0].refused is True and "robots" in report.failures[0].reason
    assert f"{SR_BASE}/sr-1" not in web.urls


async def test_rippling_detail_pages_pass_robots_like_the_list() -> None:
    web = FakeWeb()
    web.route(
        "https://api.rippling.com/robots.txt",
        "User-agent: *\nDisallow: /platform/api/ats/v1/board/acme/jobs/\n",
    )
    web.route(RP_BASE, [{"uuid": "rp-1", "name": "Synthetic Role"}])

    report = await make_registry(web, FakeClock()).collect(
        [FetchRequest(source="rippling", slug="acme")]
    )

    assert report.postings == ()
    assert report.failures[0].refused is True and "robots" in report.failures[0].reason
    assert f"{RP_BASE}/rp-1" not in web.urls
