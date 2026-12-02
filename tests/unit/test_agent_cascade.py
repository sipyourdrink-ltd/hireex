"""Unit tests for A-11 :class:`ExtractionCascade` + ``html_normalize``.

Uses :class:`_RecordingAudit` to assert every stage writes an audit
event. Path A-D are real code paths but each test wires just enough
respx mocks / stub probe to force the cascade into a specific branch.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
import respx

from core.agents.extraction.cascade import ExtractionCascade
from core.agents.extraction.html_normalize import normalize
from core.agents.models import CompanyStatus
from core.agents.probes.schemas import ExtractHtmlInput, ExtractHtmlOutput
from core.agents.schemas import CompanyDTO

# ---------------------------------------------------------------------- #
# html_normalize unit tests.
# ---------------------------------------------------------------------- #


def test_normalize_strips_script_style_nav_noscript() -> None:
    """Script / style / nav / noscript tags + contents are removed."""
    html = (
        "<html><head><style>.x{color:red}</style></head>"
        "<body><nav>menu</nav><noscript>enable js</noscript>"
        "<script>alert(1)</script><p>Keep me</p></body></html>"
    )
    out = normalize(html)
    assert "Keep me" in out
    assert "alert" not in out
    assert "menu" not in out
    assert "color:red" not in out
    assert "enable js" not in out


def test_normalize_decodes_entities_and_collapses_whitespace() -> None:
    """``&amp;`` becomes ``&``; runs of whitespace collapse to one space."""
    html = "<p>Foo   &amp;  bar\n\n\nbaz</p>"
    assert normalize(html) == "Foo & bar baz"


def test_normalize_truncates_at_30k() -> None:
    """A large page is truncated to ``max_chars`` (30k by default)."""
    big = "x " * 40_000
    out = normalize(big)
    assert len(out) <= 30_000


def test_normalize_custom_max_chars() -> None:
    """``max_chars`` is honored when overridden."""
    big = "x " * 400
    out = normalize(big, max_chars=50)
    assert len(out) == 50


def test_normalize_empty_input_returns_empty_string() -> None:
    assert normalize("") == ""


def test_normalize_strips_html_comments() -> None:
    html = "<html><body><!-- hidden --><p>Visible</p></body></html>"
    assert "hidden" not in normalize(html)
    assert "Visible" in normalize(html)


# ---------------------------------------------------------------------- #
# Cascade tests — audit + path routing.
# ---------------------------------------------------------------------- #


class _RecordingAudit:
    """Minimal audit-log stand-in; records every ``write`` call."""

    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    async def write(
        self,
        *,
        event: str,
        inputs: dict[str, Any] | None = None,
        outputs: dict[str, Any] | None = None,
        ref_ids: dict[str, Any] | None = None,
        notes: str | None = None,
        session_id: UUID | None = None,
    ) -> None:
        self.events.append({"event": event, "ref_ids": ref_ids or {}})

    @property
    def event_names(self) -> list[str]:
        return [e["event"] for e in self.events]


class _StubProbe:
    """Path-D stand-in used by the cascade tests."""

    def __init__(self, output: ExtractHtmlOutput) -> None:
        self.output = output
        self.call_count = 0

    async def __call__(
        self,
        *,
        inputs: ExtractHtmlInput,
        backend: Any,
        session: Any,
        audit: Any = None,
    ) -> ExtractHtmlOutput:
        self.call_count += 1
        return self.output


def _company(
    domain: str = "acme.com",
    *,
    ats: dict[str, str] | None = None,
) -> CompanyDTO:
    """Return a CompanyDTO, optionally pre-fingerprinted."""
    return CompanyDTO(
        uuid=uuid4(),
        name_canonical="Acme Corp",
        domain=domain,
        aliases=[],
        ats=dict(ats) if ats else {},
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
async def test_cascade_path_a_hit_short_circuits(
    client: httpx.AsyncClient,
) -> None:
    """Known ATS + 200 → Path A returns; B / C / D never fire."""
    audit = _RecordingAudit()
    respx.get(
        "https://boards-api.greenhouse.io/v1/boards/acme/jobs",
    ).mock(
        return_value=httpx.Response(
            200,
            json={
                "jobs": [
                    {
                        "id": 1,
                        "title": "Engineer",
                        "absolute_url": "https://boards.greenhouse.io/acme/j/1",
                        "content": "x",
                        "updated_at": "2026-04-01T00:00:00Z",
                        "location": {"name": "Remote"},
                    },
                ],
            },
        ),
    )

    probe = _StubProbe(ExtractHtmlOutput(postings=[]))
    cascade = ExtractionCascade()
    out = await cascade.extract(
        _company(ats={"provider": "greenhouse", "slug": "acme"}),
        probe=probe,  # type: ignore[arg-type]
        backend=object(),  # type: ignore[arg-type]
        session=object(),  # type: ignore[arg-type]
        client=client,
        audit=audit,  # type: ignore[arg-type]
    )
    assert len(out) == 1
    assert out[0].source_channel == "ats_greenhouse"
    assert probe.call_count == 0
    assert "extraction_path_a_hit" in audit.event_names
    assert not any(e.startswith("extraction_path_b") for e in audit.event_names)


@pytest.mark.asyncio
@respx.mock
async def test_cascade_path_a_error_falls_through_to_b(
    client: httpx.AsyncClient,
) -> None:
    """Path A raises ATSAPIError → Path B runs and wins."""
    audit = _RecordingAudit()
    respx.get(
        "https://boards-api.greenhouse.io/v1/boards/acme/jobs",
    ).mock(return_value=httpx.Response(500))
    schema_html = """
    <html><head>
    <script type="application/ld+json">
    {"@type": "JobPosting", "title": "B Role",
     "url": "https://acme.com/j/b", "identifier": "B-1"}
    </script></head></html>
    """
    respx.get("https://acme.com/careers").mock(
        return_value=httpx.Response(200, text=schema_html),
    )

    probe = _StubProbe(ExtractHtmlOutput(postings=[]))
    cascade = ExtractionCascade()
    out = await cascade.extract(
        _company(ats={"provider": "greenhouse", "slug": "acme"}),
        probe=probe,  # type: ignore[arg-type]
        backend=object(),  # type: ignore[arg-type]
        session=object(),  # type: ignore[arg-type]
        client=client,
        audit=audit,  # type: ignore[arg-type]
    )
    assert len(out) == 1
    assert out[0].source_channel == "schema_org"
    assert probe.call_count == 0
    assert "extraction_path_a_error" in audit.event_names
    assert "extraction_path_b_hit" in audit.event_names


@pytest.mark.asyncio
@respx.mock
async def test_cascade_no_ats_no_schema_heuristic_wins(
    client: httpx.AsyncClient,
) -> None:
    """No fingerprint, no JSON-LD → Path C fires and wins."""
    audit = _RecordingAudit()
    # Fingerprint probe gets a plain page.
    respx.get(
        url__regex=r"https://noats\.co/.*",
    ).mock(
        return_value=httpx.Response(
            200,
            text=(
                "<html><body>"
                "<h2><a href='/careers/senior-eng'>Senior Engineer</a>"
                "</h2>"
                "<h2><a href='/careers/designer'>Senior Designer</a>"
                "</h2>"
                "<h2><a href='/jobs/analyst'>Lead Analyst</a></h2>"
                "</body></html>"
            ),
        ),
    )

    probe = _StubProbe(ExtractHtmlOutput(postings=[]))
    cascade = ExtractionCascade()
    out = await cascade.extract(
        _company("noats.co"),
        probe=probe,  # type: ignore[arg-type]
        backend=object(),  # type: ignore[arg-type]
        session=object(),  # type: ignore[arg-type]
        client=client,
        audit=audit,  # type: ignore[arg-type]
    )
    assert len(out) == 3
    assert all(dto.source_channel == "html_heuristic" for dto in out)
    assert "extraction_path_c_hit" in audit.event_names
    assert "extraction_path_b_miss" in audit.event_names
    assert probe.call_count == 0


@pytest.mark.asyncio
@respx.mock
async def test_cascade_escalates_to_path_d_on_low_confidence(
    client: httpx.AsyncClient,
) -> None:
    """Heuristic confidence < 0.7 → Path D probe runs and wins."""
    audit = _RecordingAudit()
    low_conf_html = """
    <html><body>
    <h1>About us</h1>
    <h2>Mission</h2>
    <h2>Press</h2>
    <h2>FAQ</h2>
    <h2>Contact</h2>
    <h2><a href="/jobs/engineer">Senior Engineer</a></h2>
    </body></html>
    """
    respx.get(url__regex=r"https://noats2\.co/.*").mock(
        return_value=httpx.Response(200, text=low_conf_html),
    )

    probe_output = ExtractHtmlOutput(
        postings=[
            {  # type: ignore[list-item]
                "role_title": "LLM Extracted",
                "location": None,
                "work_type": "unknown",
                "description": None,
                "apply_url": "https://noats2.co/apply/1",
            },
        ],
    )
    probe = _StubProbe(probe_output)
    cascade = ExtractionCascade()
    out = await cascade.extract(
        _company("noats2.co"),
        probe=probe,  # type: ignore[arg-type]
        backend=object(),  # type: ignore[arg-type]
        session=object(),  # type: ignore[arg-type]
        client=client,
        audit=audit,  # type: ignore[arg-type]
    )
    assert len(out) == 1
    assert out[0].source_channel == "html_llm_extract"
    assert probe.call_count == 1
    assert "extraction_path_c_miss" in audit.event_names
    assert "extraction_path_d_hit" in audit.event_names


@pytest.mark.asyncio
@respx.mock
async def test_cascade_all_paths_miss_returns_empty(
    client: httpx.AsyncClient,
) -> None:
    """All four paths empty → empty result and every miss audit row."""
    audit = _RecordingAudit()
    respx.get(url__regex=r"https://blank\.co/.*").mock(
        return_value=httpx.Response(
            200,
            text="<html><body><p>nothing to see</p></body></html>",
        ),
    )
    probe = _StubProbe(ExtractHtmlOutput(postings=[]))
    cascade = ExtractionCascade()
    out = await cascade.extract(
        _company("blank.co"),
        probe=probe,  # type: ignore[arg-type]
        backend=object(),  # type: ignore[arg-type]
        session=object(),  # type: ignore[arg-type]
        client=client,
        audit=audit,  # type: ignore[arg-type]
    )
    assert out == []
    # A/B/C/D all issued `miss` events (no fingerprint so A is skipped).
    assert "extraction_path_b_miss" in audit.event_names
    assert "extraction_path_c_miss" in audit.event_names
    assert "extraction_path_d_miss" in audit.event_names


@pytest.mark.asyncio
@respx.mock
async def test_cascade_fingerprint_discovered_then_cached(
    client: httpx.AsyncClient,
) -> None:
    """No ats initially → fingerprint detect → Path A hit."""
    audit = _RecordingAudit()
    # Careers fetch reveals Greenhouse embed.
    respx.get("https://freshco.com/careers").mock(
        return_value=httpx.Response(
            200,
            text=(
                "<html><body>"
                "<script src='https://boards.greenhouse.io/embed/"
                "job_board/js?for=freshco'></script>"
                "</body></html>"
            ),
        ),
    )
    respx.get(
        "https://boards-api.greenhouse.io/v1/boards/freshco/jobs",
    ).mock(
        return_value=httpx.Response(
            200,
            json={
                "jobs": [
                    {
                        "id": 42,
                        "title": "Fresh Role",
                        "absolute_url": "https://boards.greenhouse.io/freshco/j/42",
                        "content": "",
                        "updated_at": "2026-04-01T00:00:00Z",
                        "location": {"name": "Remote"},
                    },
                ],
            },
        ),
    )
    probe = _StubProbe(ExtractHtmlOutput(postings=[]))
    cascade = ExtractionCascade()
    out = await cascade.extract(
        _company("freshco.com"),
        probe=probe,  # type: ignore[arg-type]
        backend=object(),  # type: ignore[arg-type]
        session=object(),  # type: ignore[arg-type]
        client=client,
        audit=audit,  # type: ignore[arg-type]
    )
    assert len(out) == 1
    assert out[0].source_channel == "ats_greenhouse"
    assert "extraction_path_a_hit" in audit.event_names
