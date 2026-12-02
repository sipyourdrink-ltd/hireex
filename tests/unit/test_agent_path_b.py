"""Unit tests for A-11 Path B (schema.org JSON-LD + Microdata)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from uuid import uuid4

import httpx
import pytest
import respx

from core.agents.extraction.path_b_schema_org import (
    extract_from_html,
    extract_schema_org,
)
from core.agents.models import CompanyStatus, JobWorkType
from core.agents.schemas import CompanyDTO


def _company(domain: str = "acme.com") -> CompanyDTO:
    """Minimal DTO; careers_url drives Path B fetch."""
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


_SINGLE_JSONLD = """
<html><head>
  <script type="application/ld+json">
  {
    "@context": "https://schema.org/",
    "@type": "JobPosting",
    "title": "Backend Engineer",
    "description": "Build core services.",
    "datePosted": "2026-04-10T00:00:00Z",
    "url": "https://acme.com/jobs/backend",
    "identifier": "BKE-1",
    "jobLocation": {
      "@type": "Place",
      "address": {
        "@type": "PostalAddress",
        "addressLocality": "Remote"
      }
    },
    "jobLocationType": "TELECOMMUTE"
  }
  </script>
</head><body></body></html>
"""


_MULTIPLE_JSONLD_IN_GRAPH = """
<html><head>
  <script type="application/ld+json">
  {
    "@context": "https://schema.org/",
    "@graph": [
      {
        "@type": "JobPosting",
        "title": "Role 1",
        "url": "https://acme.com/r/1",
        "identifier": "R-1"
      },
      {
        "@type": "JobPosting",
        "title": "Role 2",
        "url": "https://acme.com/r/2",
        "identifier": "R-2"
      },
      {
        "@type": "Organization",
        "name": "Acme"
      }
    ]
  }
  </script>
</head><body></body></html>
"""


_MICRODATA_FALLBACK = """
<html><body>
<div itemtype="http://schema.org/JobPosting" itemscope>
  <h1 itemprop="title">Microdata Engineer</h1>
  <meta itemprop="identifier" content="MD-1">
  <a itemprop="url" href="https://acme.com/micro/1">Apply</a>
  <span itemprop="description">Markup-encoded role.</span>
</div>
</body></html>
"""


def test_extract_from_html_single_jobposting() -> None:
    """One ``JobPosting`` JSON-LD block → one DTO with schema.org channel."""
    out = extract_from_html(_SINGLE_JSONLD, company=_company())
    assert len(out) == 1
    dto = out[0]
    assert dto.source_channel == "schema_org"
    assert dto.role_title == "Backend Engineer"
    assert dto.external_id == "BKE-1"
    assert dto.work_type == JobWorkType.REMOTE
    assert dto.description_text == "Build core services."


def test_extract_from_html_graph_multiple_postings() -> None:
    """``@graph`` list with two JobPostings → two DTOs, Organization ignored."""
    out = extract_from_html(
        _MULTIPLE_JSONLD_IN_GRAPH,
        company=_company(),
    )
    assert len(out) == 2
    titles = {dto.role_title for dto in out}
    assert titles == {"Role 1", "Role 2"}


def test_extract_from_html_microdata_fallback() -> None:
    """No JSON-LD but microdata present → parsed as a fallback."""
    out = extract_from_html(_MICRODATA_FALLBACK, company=_company())
    assert len(out) == 1
    assert out[0].role_title == "Microdata Engineer"
    assert out[0].apply_url == "https://acme.com/micro/1"


def test_extract_from_html_empty_page() -> None:
    """No JSON-LD, no microdata → empty list."""
    out = extract_from_html(
        "<html><body><p>Hi</p></body></html>",
        company=_company(),
    )
    assert out == []


def test_extract_from_html_skips_malformed_json() -> None:
    """Invalid JSON in an ld+json block is silently skipped."""
    html = """
    <html><head>
      <script type="application/ld+json">{ not real json }</script>
      <script type="application/ld+json">
        {"@type": "JobPosting", "title": "Fallback",
         "url": "https://acme.com/j/f", "identifier": "F-1"}
      </script>
    </head></html>
    """
    out = extract_from_html(html, company=_company())
    assert len(out) == 1
    assert out[0].role_title == "Fallback"


@pytest.mark.asyncio
@respx.mock
async def test_extract_schema_org_http_fetch(
    client: httpx.AsyncClient,
) -> None:
    """End-to-end fetch of ``careers_url`` → parsed DTOs."""
    respx.get("https://acme.com/careers").mock(
        return_value=httpx.Response(200, text=_SINGLE_JSONLD),
    )
    out = await extract_schema_org(_company(), client=client)
    assert len(out) == 1
    assert out[0].source_channel == "schema_org"


@pytest.mark.asyncio
@respx.mock
async def test_extract_schema_org_404_returns_empty(
    client: httpx.AsyncClient,
) -> None:
    """Non-200 → empty list (no exception)."""
    respx.get("https://acme.com/careers").mock(
        return_value=httpx.Response(404),
    )
    out = await extract_schema_org(_company(), client=client)
    assert out == []


@pytest.mark.asyncio
async def test_extract_schema_org_missing_careers_url(
    client: httpx.AsyncClient,
) -> None:
    """``careers_url is None`` short-circuits to empty list."""
    company = _company().model_copy(update={"careers_url": None})
    out = await extract_schema_org(company, client=client)
    assert out == []
