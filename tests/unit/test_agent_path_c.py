"""Unit tests for A-11 Path C (HTML heuristic with confidence gate)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import httpx
import pytest
import respx

from core.agents.extraction.path_c_html_heuristic import (
    CONFIDENCE_THRESHOLD,
    extract_from_html,
    extract_html_heuristic,
)
from core.agents.models import CompanyStatus
from core.agents.schemas import CompanyDTO


def _company(domain: str = "acme.com") -> CompanyDTO:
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


# Three matching headings → confidence 1.0.
_THREE_ROLES_HTML = """
<html><body>
<section>
  <h2><a href="/careers/senior-engineer">Senior Backend Engineer</a></h2>
  <span data-location="Remote">Remote</span>
</section>
<section>
  <h2><a href="/careers/data-analyst">Data Analyst</a></h2>
  <span class="location">New York, Hybrid</span>
</section>
<section>
  <h3><a href="/jobs/product-manager">Product Manager</a></h3>
  <span data-location="Berlin, Onsite">Berlin</span>
</section>
</body></html>
"""


# One role out of six headings → confidence ~0.16, below threshold.
_LOW_CONFIDENCE_HTML = """
<html><body>
<h1>Welcome</h1>
<h2>Our Mission</h2>
<h2>Our Team</h2>
<h2>Our Partners</h2>
<h2>FAQ</h2>
<h2><a href="/jobs/engineer">Senior Engineer</a></h2>
</body></html>
"""


def test_extract_from_html_three_roles_emits_three_dtos() -> None:
    """Three matching headings → three DTOs, channel ``html_heuristic``."""
    out = extract_from_html(
        _THREE_ROLES_HTML,
        company=_company(),
        base_url="https://acme.com/careers",
    )
    assert len(out) == 3
    titles = {dto.role_title for dto in out}
    assert "Senior Backend Engineer" in titles
    assert "Data Analyst" in titles
    assert "Product Manager" in titles
    assert all(dto.source_channel == "html_heuristic" for dto in out)
    # Absolute URLs resolved from the careers base.
    assert all(dto.apply_url.startswith("https://") for dto in out)


def test_extract_from_html_below_threshold_returns_empty() -> None:
    """Confidence < 0.7 → empty list even with a matching heading."""
    out = extract_from_html(
        _LOW_CONFIDENCE_HTML,
        company=_company(),
        base_url="https://acme.com/careers",
    )
    assert out == []


def test_extract_from_html_custom_threshold_admits_low_confidence() -> None:
    """Lowering the threshold lets the low-confidence page through."""
    out = extract_from_html(
        _LOW_CONFIDENCE_HTML,
        company=_company(),
        base_url="https://acme.com/careers",
        threshold=0.1,
    )
    assert len(out) == 1


def test_extract_from_html_no_headings_no_emit() -> None:
    """Page with no h1/h2/h3 → empty."""
    out = extract_from_html(
        "<html><body><p>Nothing here</p></body></html>",
        company=_company(),
        base_url="https://acme.com/careers",
    )
    assert out == []


def test_constants_pin_threshold_at_07() -> None:
    """Blueprint §5.3 pins the confidence gate at 0.7."""
    assert pytest.approx(0.7) == CONFIDENCE_THRESHOLD


@pytest.mark.asyncio
@respx.mock
async def test_extract_html_heuristic_follows_careers_url(
    client: httpx.AsyncClient,
) -> None:
    """The async entry point fetches ``careers_url`` and emits DTOs."""
    respx.get("https://acme.com/careers").mock(
        return_value=httpx.Response(200, text=_THREE_ROLES_HTML),
    )
    out = await extract_html_heuristic(_company(), client=client)
    assert len(out) == 3


@pytest.mark.asyncio
@respx.mock
async def test_extract_html_heuristic_falls_through_routes(
    client: httpx.AsyncClient,
) -> None:
    """Primary URL 404s → cascade probes discovery routes next."""
    respx.get("https://acme.com/careers").mock(
        return_value=httpx.Response(404),
    )
    respx.get("https://acme.com/jobs").mock(
        return_value=httpx.Response(200, text=_THREE_ROLES_HTML),
    )
    out = await extract_html_heuristic(_company(), client=client)
    assert len(out) == 3


# --------------------------------------------------------------------------- #
# Tavily /crawl fallback — Site 2.
# --------------------------------------------------------------------------- #


class _StubCrawlTool:
    """Minimal :class:`SupportsCrawl` stand-in for Path C tests."""

    name = "stub-tavily"
    enabled = True

    def __init__(self, pages: list[dict[str, Any]]) -> None:
        self._pages = pages
        self.calls: list[str] = []

    async def crawl(
        self,
        url: str,
        *,
        max_depth: int = 2,
        max_breadth: int = 20,
        limit: int = 50,
        extract_depth: str = "basic",
    ) -> list[dict[str, Any]]:
        del max_depth, max_breadth, limit, extract_depth
        self.calls.append(url)
        return list(self._pages)


@pytest.mark.asyncio
@respx.mock
async def test_extract_html_heuristic_no_tool_falls_through_to_empty(
    client: httpx.AsyncClient,
) -> None:
    """Zero heuristic hits and no tool → empty list (original behaviour)."""
    # Every route returns HTML that misses the heuristic.
    respx.get("https://acme.com/careers").mock(
        return_value=httpx.Response(200, text=_LOW_CONFIDENCE_HTML),
    )
    respx.get("https://acme.com/jobs").mock(
        return_value=httpx.Response(404),
    )
    respx.get("https://acme.com/careers/openings").mock(
        return_value=httpx.Response(404),
    )
    respx.get("https://acme.com/careers/jobs").mock(
        return_value=httpx.Response(404),
    )
    out = await extract_html_heuristic(_company(), client=client)
    assert out == []


@pytest.mark.asyncio
@respx.mock
async def test_extract_html_heuristic_crawl_rescues_miss(
    client: httpx.AsyncClient,
) -> None:
    """Every built-in route misses → Tavily crawl pages re-score, return DTOs."""
    respx.get("https://acme.com/careers").mock(
        return_value=httpx.Response(200, text=_LOW_CONFIDENCE_HTML),
    )
    respx.get("https://acme.com/jobs").mock(
        return_value=httpx.Response(404),
    )
    respx.get("https://acme.com/careers/openings").mock(
        return_value=httpx.Response(404),
    )
    respx.get("https://acme.com/careers/jobs").mock(
        return_value=httpx.Response(404),
    )
    tool = _StubCrawlTool(
        pages=[
            {
                "url": "https://acme.com/careers/team-a",
                "raw_content": _THREE_ROLES_HTML,
            },
        ],
    )
    out = await extract_html_heuristic(
        _company(),
        client=client,
        tool=tool,  # type: ignore[arg-type]
    )
    assert len(out) == 3
    assert tool.calls == ["https://acme.com/careers"]


@pytest.mark.asyncio
@respx.mock
async def test_extract_html_heuristic_crawl_empty_returns_empty(
    client: httpx.AsyncClient,
) -> None:
    """Tavily crawl returns zero pages → empty list; cascade escalates."""
    respx.get("https://acme.com/careers").mock(
        return_value=httpx.Response(200, text=_LOW_CONFIDENCE_HTML),
    )
    respx.get("https://acme.com/jobs").mock(
        return_value=httpx.Response(404),
    )
    respx.get("https://acme.com/careers/openings").mock(
        return_value=httpx.Response(404),
    )
    respx.get("https://acme.com/careers/jobs").mock(
        return_value=httpx.Response(404),
    )
    tool = _StubCrawlTool(pages=[])
    out = await extract_html_heuristic(
        _company(),
        client=client,
        tool=tool,  # type: ignore[arg-type]
    )
    assert out == []
    assert tool.calls == ["https://acme.com/careers"]


@pytest.mark.asyncio
@respx.mock
async def test_extract_html_heuristic_skips_crawl_when_routes_hit(
    client: httpx.AsyncClient,
) -> None:
    """A high-confidence primary hit means the crawl is never called."""
    respx.get("https://acme.com/careers").mock(
        return_value=httpx.Response(200, text=_THREE_ROLES_HTML),
    )
    tool = _StubCrawlTool(pages=[])
    out = await extract_html_heuristic(
        _company(),
        client=client,
        tool=tool,  # type: ignore[arg-type]
    )
    assert len(out) == 3
    # Crawler must stay quiet when the built-in heuristic already won.
    assert tool.calls == []
