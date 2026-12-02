"""Unit tests for A-11 Path A (ATS API fetch + parse).

One test per provider + an error path and an empty-board happy path.
All HTTP traffic is mocked via ``respx``.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from uuid import uuid4

import httpx
import pytest
import respx

from core.agents.extraction.fingerprint import ATSFingerprint
from core.agents.extraction.path_a_ats import (
    ATSAPIError,
    fetch_ats_postings,
)
from core.agents.models import CompanyStatus, JobWorkType
from core.agents.schemas import CompanyDTO


def _company(domain: str = "acme.com") -> CompanyDTO:
    """Return a minimal CompanyDTO usable as ``JobPostingDTO.company``."""
    return CompanyDTO(
        uuid=uuid4(),
        name_canonical="Acme Corp",
        domain=domain,
        aliases=[],
        ats={},
        careers_url=f"https://{domain}/careers",
        discovered_via="unit_test",
        hiring_probability=0.5,
        status=CompanyStatus.TRACKED,
        first_seen_ts=datetime.now(UTC),
    )


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient() as c:
        yield c


@pytest.mark.asyncio
@respx.mock
async def test_greenhouse_happy_path(client: httpx.AsyncClient) -> None:
    """GET boards-api Greenhouse → one DTO with ``source_channel=ats_greenhouse``."""
    payload = {
        "jobs": [
            {
                "id": 101,
                "title": "Senior Backend Engineer",
                "absolute_url": "https://boards.greenhouse.io/acme/jobs/101",
                "content": "<p>Build things.</p>",
                "updated_at": "2026-04-20T10:00:00Z",
                "location": {"name": "Remote"},
            },
        ],
    }
    respx.get(
        "https://boards-api.greenhouse.io/v1/boards/acme/jobs",
    ).mock(return_value=httpx.Response(200, json=payload))

    fp = ATSFingerprint(provider="greenhouse", slug="acme")
    out = await fetch_ats_postings(_company(), fp, client=client)

    assert len(out) == 1
    dto = out[0]
    assert dto.external_id == "101"
    assert dto.source_channel == "ats_greenhouse"
    assert dto.role_title == "Senior Backend Engineer"
    assert dto.work_type == JobWorkType.REMOTE


@pytest.mark.asyncio
@respx.mock
async def test_lever_happy_path(client: httpx.AsyncClient) -> None:
    """GET api.lever.co → one DTO with ``source_channel=ats_lever``."""
    payload = [
        {
            "id": "abc-123",
            "text": "ML Engineer",
            "hostedUrl": "https://jobs.lever.co/example/abc-123",
            "descriptionPlain": "Plain description.",
            "categories": {
                "location": "San Francisco, Hybrid",
                "team": "AI",
                "commitment": "Full-time",
            },
            "createdAt": 1_714_000_000_000,
        },
    ]
    respx.get("https://api.lever.co/v0/postings/example").mock(
        return_value=httpx.Response(200, json=payload),
    )
    fp = ATSFingerprint(provider="lever", slug="example")
    out = await fetch_ats_postings(_company(), fp, client=client)

    assert len(out) == 1
    assert out[0].source_channel == "ats_lever"
    assert out[0].role_title == "ML Engineer"
    assert out[0].work_type == JobWorkType.HYBRID


@pytest.mark.asyncio
@respx.mock
async def test_ashby_happy_path(client: httpx.AsyncClient) -> None:
    """Ashby JSON → one DTO with ``source_channel=ats_ashby``."""
    payload = {
        "jobs": [
            {
                "id": "ashby-7",
                "title": "Data Scientist",
                "locationName": "New York, US",
                "employmentType": "FullTime",
                "descriptionHtml": "<p>Work.</p>",
                "jobUrl": "https://jobs.ashbyhq.com/acme/ashby-7",
                "publishedAt": "2026-04-18T12:00:00Z",
            },
        ],
    }
    respx.get(
        "https://api.ashbyhq.com/posting-api/job-board/acme",
    ).mock(return_value=httpx.Response(200, json=payload))

    fp = ATSFingerprint(provider="ashby", slug="acme")
    out = await fetch_ats_postings(_company(), fp, client=client)

    assert len(out) == 1
    assert out[0].source_channel == "ats_ashby"
    assert out[0].role_title == "Data Scientist"
    assert out[0].work_type == JobWorkType.ONSITE


@pytest.mark.asyncio
@respx.mock
async def test_workable_happy_path(client: httpx.AsyncClient) -> None:
    """Workable SPI V3 → one DTO with ``source_channel=ats_workable``."""
    payload = {
        "results": [
            {
                "id": "wk-1",
                "shortcode": "ABC123",
                "title": "Product Manager",
                "description": "Lead the team.",
                "location": {
                    "city": "Berlin",
                    "region": "",
                    "country": "Germany",
                },
                "telecommuting": False,
                "created_at": "2026-04-10T08:00:00Z",
                "application_url": ("https://apply.workable.com/acme/j/ABC123/"),
            },
        ],
    }
    respx.get("https://acme.workable.com/spi/v3/jobs").mock(
        return_value=httpx.Response(200, json=payload),
    )

    fp = ATSFingerprint(provider="workable", slug="acme")
    out = await fetch_ats_postings(_company(), fp, client=client)

    assert len(out) == 1
    assert out[0].source_channel == "ats_workable"
    assert out[0].role_title == "Product Manager"
    assert out[0].work_type == JobWorkType.ONSITE


@pytest.mark.asyncio
@respx.mock
async def test_smartrecruiters_happy_path(
    client: httpx.AsyncClient,
) -> None:
    """SmartRecruiters → one DTO with ``source_channel=ats_smartrecruiters``."""
    payload = {
        "content": [
            {
                "id": "sr-9",
                "name": "Senior Software Engineer",
                "location": {
                    "city": "Paris",
                    "country": "France",
                    "remote": True,
                },
                "releasedDate": "2026-04-15T09:00:00Z",
                "ref": "https://careers.smartrecruiters.com/Foo/sr-9",
            },
        ],
    }
    respx.get(
        "https://api.smartrecruiters.com/v1/companies/Foo/postings",
    ).mock(return_value=httpx.Response(200, json=payload))

    fp = ATSFingerprint(provider="smartrecruiters", slug="Foo")
    out = await fetch_ats_postings(_company(), fp, client=client)

    assert len(out) == 1
    assert out[0].source_channel == "ats_smartrecruiters"
    assert out[0].work_type == JobWorkType.REMOTE


@pytest.mark.asyncio
@respx.mock
async def test_404_raises_ats_api_error(
    client: httpx.AsyncClient,
) -> None:
    """A 404 bubbles up as ``ATSAPIError`` so the cascade falls through."""
    respx.get(
        "https://boards-api.greenhouse.io/v1/boards/gone/jobs",
    ).mock(return_value=httpx.Response(404))

    fp = ATSFingerprint(provider="greenhouse", slug="gone")
    with pytest.raises(ATSAPIError):
        await fetch_ats_postings(_company(), fp, client=client)


@pytest.mark.asyncio
@respx.mock
async def test_empty_board_returns_empty_list(
    client: httpx.AsyncClient,
) -> None:
    """A 200 with an empty ``jobs`` array returns ``[]``, not an error."""
    respx.get(
        "https://boards-api.greenhouse.io/v1/boards/acme/jobs",
    ).mock(return_value=httpx.Response(200, json={"jobs": []}))

    fp = ATSFingerprint(provider="greenhouse", slug="acme")
    out = await fetch_ats_postings(_company(), fp, client=client)
    assert out == []


@pytest.mark.asyncio
@respx.mock
async def test_network_error_raises_ats_api_error(
    client: httpx.AsyncClient,
) -> None:
    """A raw connection error surfaces as ``ATSAPIError``."""
    respx.get(
        "https://boards-api.greenhouse.io/v1/boards/boom/jobs",
    ).mock(side_effect=httpx.ConnectError("refused"))

    fp = ATSFingerprint(provider="greenhouse", slug="boom")
    with pytest.raises(ATSAPIError):
        await fetch_ats_postings(_company(), fp, client=client)
