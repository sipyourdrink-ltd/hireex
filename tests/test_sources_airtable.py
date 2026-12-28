"""Airtable shared-view adapter: live import requires a key.

Every HTTP interaction is a fake transport with synthetic rows. The Airtable
REST API itself is not contacted; only the request shape and record mapping
are exercised, because a live call requires the owner's real API key.
Anonymous live import is not shipped: ``airtable.com/robots.txt`` disallows
the ``/app*/shr*`` shared-view page and the signed ``readSharedViewData``
endpoint answers 302/401 without the page-issued policy, so no compliant
anonymous path exists.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime

import httpx
import pytest

from domain.sources import FetchRequest, RequestBudget, SourceFailure, build_registry
from domain.sources.airtable import (
    API_KEY_ENV,
    parse_shared_view_url,
)
from domain.sources.base import release_version

pytestmark = pytest.mark.usefixtures("reopened_sources")

CONTACT = "ops@hireex.example"
SYNTHETIC_VIEW = (
    "https://airtable.com/app00000000000001/shr00000000000002/tbl00000000000003"
    "?layout=grid&viewControls=on"
)
IMAGE_VIEW = "https://airtable.com/app00000000000001/shr00000000000000/tbl00000000000000"
JOBS_URL = (
    "https://api.airtable.com/v0/app00000000000001/tbl00000000000003"
    "?view=shr00000000000002&pageSize=2"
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


def make_registry(web: FakeWeb, clock: FakeClock) -> object:
    return build_registry(
        CONTACT,
        transport=httpx.MockTransport(web),
        clock=clock.wall,
        monotonic=clock.monotonic,
        sleep=clock.sleep,
        budget=RequestBudget(max_requests=10),
        page_size=2,
        max_pages=5,
    )


def record(record_id: str, **fields: object) -> dict[str, object]:
    return {"id": record_id, "createdTime": "2026-12-01T00:00:00.000Z", "fields": fields}


@pytest.fixture(autouse=True)
def _no_ambient_airtable_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(API_KEY_ENV, raising=False)
    monkeypatch.delenv("AIRTABLE_SHARED_VIEW_URL", raising=False)


def test_shared_view_url_derives_base_view_and_table() -> None:
    assert parse_shared_view_url(SYNTHETIC_VIEW) == (
        "app00000000000001",
        "shr00000000000002",
        "tbl00000000000003",
    )
    for bad in (
        "",
        "http://airtable.com/app00000000000001/shr00000000000002/tbl00000000000003",
        "https://evil.example/app00000000000001/shr00000000000002/tbl00000000000003",
        "https://airtable.com/app00000000000001/tbl00000000000003",
        "https://airtable.com/app00000000000001/shr00000000000002",
    ):
        with pytest.raises(ValueError, match="airtable"):
            parse_shared_view_url(bad)


async def test_fetch_without_api_key_fails_offline_with_zero_network_calls() -> None:
    web = FakeWeb()
    registry = make_registry(web, FakeClock())

    with pytest.raises(SourceFailure) as caught:
        async for _ in registry.stream(FetchRequest(source="airtable")):
            pass

    message = str(caught.value)
    assert caught.value.source == "airtable"
    assert "API key" in message
    assert "AIRTABLE_API_KEY" in message
    assert "https://airtable.com/create/tokens" in message
    assert web.requests == []


@pytest.mark.parametrize("feed", [None, "", "   "])
async def test_missing_view_never_contacts_airtable(
    monkeypatch: pytest.MonkeyPatch, feed: str | None,
) -> None:
    monkeypatch.setenv(API_KEY_ENV, "pat_test_key")
    if feed is not None:
        monkeypatch.setenv("AIRTABLE_SHARED_VIEW_URL", SYNTHETIC_VIEW)
    web = FakeWeb()
    registry = make_registry(web, FakeClock())

    with pytest.raises(SourceFailure, match="shared view URL"):
        async for _ in registry.stream(FetchRequest(source="airtable", feed=feed)):
            pass

    assert web.requests == []


async def test_malformed_feed_url_maps_to_source_failure_not_500(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(API_KEY_ENV, "pat_test_key")
    web = FakeWeb()
    registry = make_registry(web, FakeClock())

    with pytest.raises(SourceFailure) as caught:
        async for _ in registry.stream(
            FetchRequest(source="airtable", feed="https://evil.example/not-a-view")
        ):
            pass

    assert caught.value.source == "airtable"
    assert "invalid" in str(caught.value).casefold()
    assert web.requests == []


async def test_malformed_env_url_maps_to_source_failure_not_500(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(API_KEY_ENV, "pat_test_key")
    monkeypatch.setenv("AIRTABLE_SHARED_VIEW_URL", "https://evil.example/not-a-view")
    web = FakeWeb()
    registry = make_registry(web, FakeClock())

    with pytest.raises(SourceFailure) as caught:
        async for _ in registry.stream(FetchRequest(source="airtable")):
            pass

    assert "invalid" in str(caught.value).casefold()
    assert web.requests == []


async def test_api_records_normalize_to_raw_postings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(API_KEY_ENV, "pat_test_key")
    web = FakeWeb()
    web.route(
        JOBS_URL,
        {
            "records": [
                record(
                    "rec-good",
                    **{
                        "Date": "5/12/2026",
                        "Engineering": "Outbound",
                        "job title": "Platform Engineer",
                        "company name": "Example Robotics",
                        "tags/industries": ["automation", "Tools", "Platform"],
                        "posting URL": (
                            "https://robotics.example/jobs/"
                            "platform/"
                        ),
                    },
                ),
                record("rec-no-title", **{"posting URL": "https://example.com/job"}),
                record(
                    "rec-no-url",
                    **{"job title": "Unlinked role", "company name": "Acme"},
                ),
                record(
                    "rec-bad-url",
                    **{
                        "job title": "Unsafe",
                        "company name": "Acme",
                        "posting URL": "javascript:alert(1)",
                    },
                ),
                "not-a-record",
            ]
        },
    )
    clock = FakeClock()
    registry = make_registry(web, clock)

    report = await registry.collect([FetchRequest(source="airtable", feed=SYNTHETIC_VIEW)])

    assert report.failures == ()
    assert len(report.postings) == 1
    posting = report.postings[0]
    assert posting.source == "airtable"
    assert posting.source_job_id == "rec-good"
    assert posting.title == "Platform Engineer"
    assert posting.company == "Example Robotics"
    assert posting.url == (
        "https://robotics.example/jobs/platform/"
    )
    assert posting.location is None
    assert posting.work_type is None
    assert posting.salary_min is None
    assert posting.keywords == ("automation", "Tools", "Platform")
    assert "Platform Engineer" in posting.description
    assert "automation, Tools, Platform" in posting.description
    assert posting.posted_at == datetime(2026, 12, 5, tzinfo=UTC)
    assert posting.collected_at == clock.wall()
    assert posting.attribution == "Airtable shared view"

    request = next(
        item for item in web.requests if "tbl00000000000003" in str(item.url)
    )
    assert request.headers["authorization"] == "Bearer pat_test_key"
    assert request.headers["user-agent"] == f"Hireex/{release_version()} (+{CONTACT})"


async def test_explicit_feed_takes_priority_over_operator_view(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(API_KEY_ENV, "pat_test_key")
    monkeypatch.setenv("AIRTABLE_SHARED_VIEW_URL", SYNTHETIC_VIEW)
    url = (
        "https://api.airtable.com/v0/app00000000000001/tbl00000000000000"
        "?view=shr00000000000000&pageSize=2"
    )
    web = FakeWeb()
    web.route(url, {"records": []})
    registry = make_registry(web, FakeClock())

    report = await registry.collect(
        [FetchRequest(source="airtable", feed=IMAGE_VIEW)]
    )

    assert report.failures == ()
    assert report.postings == ()
    assert url in web.urls


async def test_registry_rejects_unknown_sources() -> None:
    web = FakeWeb()
    registry = make_registry(web, FakeClock())

    assert "airtable" in registry.sources
    with pytest.raises(ValueError, match="unknown source"):
        await registry.collect([FetchRequest(source="monster", slug="x")])
    assert web.requests == []


async def test_api_records_with_lone_surrogates_are_skipped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(API_KEY_ENV, "pat_test_key")
    monkeypatch.setenv("AIRTABLE_SHARED_VIEW_URL", SYNTHETIC_VIEW)
    web = FakeWeb()
    surrogate = "\ud800"
    web.route(
        JOBS_URL,
        {
            "records": [
                record(
                    "rec-bad-title",
                    **{
                        "job title": f"Bad{surrogate}Title",
                        "company name": "Acme",
                        "posting URL": "https://acme.example/1",
                    },
                ),
                record(
                    "rec-bad-company",
                    **{
                        "job title": "Good Role",
                        "company name": f"Bad{surrogate}Co",
                        "posting URL": "https://acme.example/2",
                    },
                ),
                record(
                    "rec-bad-tag",
                    **{
                        "job title": "Clean Role",
                        "company name": "Acme",
                        "tags/industries": [f"bad{surrogate}tag"],
                        "posting URL": "https://acme.example/3",
                    },
                ),
                record(
                    "rec-bad-url",
                    **{
                        "job title": "Link Role",
                        "company name": "Acme",
                        "posting URL": f"https://acme.example/{surrogate}",
                    },
                ),
                record(
                    "rec-good",
                    **{
                        "job title": "Kept Role",
                        "company name": "Acme",
                        "tags/industries": ["internet"],
                        "posting URL": "https://acme.example/4",
                    },
                ),
            ]
        },
    )
    registry = make_registry(web, FakeClock())

    report = await registry.collect([FetchRequest(source="airtable")])

    assert report.failures == ()
    assert [posting.title for posting in report.postings] == ["Kept Role"]
    posting = report.postings[0]
    for value in (
        posting.title,
        posting.company,
        posting.url,
        posting.description,
        *posting.keywords,
    ):
        value.encode("utf-8")


async def test_keyed_records_preserve_ipv6_brackets_in_posting_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(API_KEY_ENV, "pat_test_key")
    web = FakeWeb()
    web.route(
        JOBS_URL,
        {
            "records": [
                record(
                    "rec-ipv6",
                    **{
                        "job title": "IPv6 Role",
                        "company name": "Acme",
                        "posting URL": "https://[::1]:8080/job",
                    },
                )
            ]
        },
    )
    registry = make_registry(web, FakeClock())

    report = await registry.collect([FetchRequest(source="airtable", feed=SYNTHETIC_VIEW)])

    assert report.failures == ()
    assert len(report.postings) == 1
    assert report.postings[0].url == "https://[::1]:8080/job"
