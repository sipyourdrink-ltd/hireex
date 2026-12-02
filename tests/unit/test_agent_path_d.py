"""Unit tests for A-11 Path D (LLM probe wrapper).

Uses a stub probe so the tests stay free of OpenRouter / DB setup —
the real probe is already covered in ``test_agent_probe_extract.py``.
Path D's job is: fetch + normalize + hand off to the probe + turn the
probe output into ``JobPostingDTO``.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import httpx
import pytest
import respx

from core.agents.extraction.path_d_llm import extract_via_llm
from core.agents.models import CompanyStatus, JobWorkType
from core.agents.probes.schemas import ExtractHtmlInput, ExtractHtmlOutput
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


class _StubProbe:
    """Minimal probe stand-in.

    Captures the last ``ExtractHtmlInput`` and returns a pre-baked
    ``ExtractHtmlOutput`` so we can assert both what Path D sent and
    what it converted back.
    """

    kind = "extract_custom_html"

    def __init__(self, output: ExtractHtmlOutput) -> None:
        self.output = output
        self.last_inputs: ExtractHtmlInput | None = None
        self.call_count = 0

    async def __call__(
        self,
        *,
        inputs: ExtractHtmlInput,
        backend: Any,
        session: Any,
        audit: Any = None,
    ) -> ExtractHtmlOutput:
        self.last_inputs = inputs
        self.call_count += 1
        return self.output


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient() as c:
        yield c


@pytest.mark.asyncio
@respx.mock
async def test_extract_via_llm_three_postings(
    client: httpx.AsyncClient,
) -> None:
    """Probe returns three postings → three DTOs with LLM channel."""
    html_body = (
        "<html><body><script>tracker();</script>"
        "<h1>Join Acme</h1>"
        "<p>We're hiring engineers, designers, and analysts.</p>"
        "</body></html>"
    )
    respx.get("https://acme.com/careers").mock(
        return_value=httpx.Response(200, text=html_body),
    )

    probe = _StubProbe(
        ExtractHtmlOutput(
            postings=[
                {  # type: ignore[list-item]
                    "role_title": "Software Engineer",
                    "location": "Remote",
                    "work_type": "remote",
                    "description": "Build stuff.",
                    "apply_url": "https://acme.com/apply/swe",
                },
                {  # type: ignore[list-item]
                    "role_title": "Product Designer",
                    "location": "NYC",
                    "work_type": "hybrid",
                    "description": None,
                    "apply_url": "https://acme.com/apply/pd",
                },
                {  # type: ignore[list-item]
                    "role_title": "Data Analyst",
                    "location": None,
                    "work_type": "unknown",
                    "description": None,
                    "apply_url": "https://acme.com/apply/da",
                },
            ],
        ),
    )
    out = await extract_via_llm(
        _company(),
        probe=probe,  # type: ignore[arg-type]
        backend=object(),  # type: ignore[arg-type]
        session=object(),  # type: ignore[arg-type]
        client=client,
    )
    assert len(out) == 3
    assert probe.call_count == 1
    assert probe.last_inputs is not None
    # Normalized HTML must have stripped the <script> tag before the
    # probe receives it.
    assert "tracker()" not in probe.last_inputs.html
    assert all(dto.source_channel == "html_llm_extract" for dto in out)
    # work_type mapping.
    by_title = {dto.role_title: dto for dto in out}
    assert by_title["Software Engineer"].work_type == JobWorkType.REMOTE
    assert by_title["Product Designer"].work_type == JobWorkType.HYBRID
    assert by_title["Data Analyst"].work_type == JobWorkType.UNKNOWN


@pytest.mark.asyncio
@respx.mock
async def test_extract_via_llm_empty_probe_empty_dto_list(
    client: httpx.AsyncClient,
) -> None:
    """Probe returns zero postings → empty DTO list."""
    respx.get("https://acme.com/careers").mock(
        return_value=httpx.Response(200, text="<html><body>Hi</body></html>"),
    )
    probe = _StubProbe(ExtractHtmlOutput(postings=[]))
    out = await extract_via_llm(
        _company(),
        probe=probe,  # type: ignore[arg-type]
        backend=object(),  # type: ignore[arg-type]
        session=object(),  # type: ignore[arg-type]
        client=client,
    )
    assert out == []


@pytest.mark.asyncio
@respx.mock
async def test_extract_via_llm_fetch_404_skips_probe(
    client: httpx.AsyncClient,
) -> None:
    """A 404 on the careers URL → probe never invoked, empty result."""
    respx.get("https://acme.com/careers").mock(
        return_value=httpx.Response(404),
    )
    probe = _StubProbe(ExtractHtmlOutput(postings=[]))
    out = await extract_via_llm(
        _company(),
        probe=probe,  # type: ignore[arg-type]
        backend=object(),  # type: ignore[arg-type]
        session=object(),  # type: ignore[arg-type]
        client=client,
    )
    assert out == []
    assert probe.call_count == 0


@pytest.mark.asyncio
async def test_extract_via_llm_missing_careers_url(
    client: httpx.AsyncClient,
) -> None:
    """``careers_url is None`` short-circuits before any HTTP call."""
    probe = _StubProbe(ExtractHtmlOutput(postings=[]))
    company = _company().model_copy(update={"careers_url": None})
    out = await extract_via_llm(
        company,
        probe=probe,  # type: ignore[arg-type]
        backend=object(),  # type: ignore[arg-type]
        session=object(),  # type: ignore[arg-type]
        client=client,
    )
    assert out == []
    assert probe.call_count == 0


# --------------------------------------------------------------------------- #
# Tavily /extract enrichment — Site 1.
# --------------------------------------------------------------------------- #


class _StubExtractTool:
    """Minimal :class:`SupportsExtract` stand-in for Path D tests.

    Only implements ``.extract`` — the tool is injected straight into
    :func:`extract_via_llm`; a ``.search`` surface is unused in that
    path so we intentionally leave it off.
    """

    name = "stub-tavily"
    enabled = True

    def __init__(self, payload: dict[str, Any] | None) -> None:
        self._payload = payload
        self.calls: list[str] = []

    async def extract(
        self,
        url: str,
        *,
        extract_depth: str = "advanced",
        fmt: str = "markdown",
    ) -> dict[str, Any] | None:
        del extract_depth, fmt
        self.calls.append(url)
        return self._payload


@pytest.mark.asyncio
@respx.mock
async def test_extract_via_llm_without_tool_falls_back_to_raw_html(
    client: httpx.AsyncClient,
) -> None:
    """No Tavily tool → original GET + normalize path is used verbatim."""
    html_body = "<html><body><h1>Acme Jobs</h1><p>We hire.</p></body></html>"
    route = respx.get("https://acme.com/careers").mock(
        return_value=httpx.Response(200, text=html_body),
    )
    probe = _StubProbe(ExtractHtmlOutput(postings=[]))
    out = await extract_via_llm(
        _company(),
        probe=probe,  # type: ignore[arg-type]
        backend=object(),  # type: ignore[arg-type]
        session=object(),  # type: ignore[arg-type]
        client=client,
    )
    assert out == []
    # Raw-HTML path must have been taken exactly once.
    assert route.called is True
    assert probe.call_count == 1


@pytest.mark.asyncio
@respx.mock
async def test_extract_via_llm_with_tavily_markdown_skips_http_get(
    client: httpx.AsyncClient,
) -> None:
    """Tavily markdown present → HTTP GET is skipped, markdown feeds probe."""
    route = respx.get("https://acme.com/careers").mock(
        return_value=httpx.Response(200, text="<html>unused</html>"),
    )
    tool = _StubExtractTool(
        payload={
            "title": "Careers",
            "markdown": "# Acme Careers\n- Software Engineer\n- Data Analyst",
            "raw_content": "unused",
            "url": "https://acme.com/careers",
        },
    )
    probe = _StubProbe(
        ExtractHtmlOutput(
            postings=[
                {  # type: ignore[list-item]
                    "role_title": "Software Engineer",
                    "location": None,
                    "work_type": "unknown",
                    "description": None,
                    "apply_url": "https://acme.com/apply/swe",
                },
            ],
        ),
    )
    out = await extract_via_llm(
        _company(),
        probe=probe,  # type: ignore[arg-type]
        backend=object(),  # type: ignore[arg-type]
        session=object(),  # type: ignore[arg-type]
        client=client,
        tool=tool,  # type: ignore[arg-type]
    )
    assert len(out) == 1
    # Tavily's /extract was called; HTTP GET was NOT.
    assert tool.calls == ["https://acme.com/careers"]
    assert route.called is False
    # The probe saw Tavily's markdown verbatim — not the HTTP body.
    assert probe.last_inputs is not None
    assert "# Acme Careers" in probe.last_inputs.html


@pytest.mark.asyncio
@respx.mock
async def test_extract_via_llm_tavily_none_falls_back_to_http(
    client: httpx.AsyncClient,
) -> None:
    """Tavily returns ``None`` → path cleanly falls back to raw HTML."""
    html_body = "<html><body><h1>Hello</h1><p>hire</p></body></html>"
    route = respx.get("https://acme.com/careers").mock(
        return_value=httpx.Response(200, text=html_body),
    )
    tool = _StubExtractTool(payload=None)
    probe = _StubProbe(ExtractHtmlOutput(postings=[]))
    out = await extract_via_llm(
        _company(),
        probe=probe,  # type: ignore[arg-type]
        backend=object(),  # type: ignore[arg-type]
        session=object(),  # type: ignore[arg-type]
        client=client,
        tool=tool,  # type: ignore[arg-type]
    )
    assert out == []
    assert tool.calls == ["https://acme.com/careers"]
    assert route.called is True
    assert probe.call_count == 1


@pytest.mark.asyncio
@respx.mock
async def test_extract_via_llm_tavily_raises_falls_back_to_http(
    client: httpx.AsyncClient,
) -> None:
    """Any Tavily exception is swallowed; HTTP path still runs."""

    class _Raising(_StubExtractTool):
        async def extract(
            self,
            url: str,
            *,
            extract_depth: str = "advanced",
            fmt: str = "markdown",
        ) -> dict[str, Any] | None:
            del url, extract_depth, fmt
            raise RuntimeError("tavily outage")

    respx.get("https://acme.com/careers").mock(
        return_value=httpx.Response(200, text="<html><h1>Jobs</h1></html>"),
    )
    probe = _StubProbe(ExtractHtmlOutput(postings=[]))
    out = await extract_via_llm(
        _company(),
        probe=probe,  # type: ignore[arg-type]
        backend=object(),  # type: ignore[arg-type]
        session=object(),  # type: ignore[arg-type]
        client=client,
        tool=_Raising(payload=None),  # type: ignore[arg-type]
    )
    # The raise degrades to raw-HTML path; probe is still invoked.
    assert out == []
    assert probe.call_count == 1
