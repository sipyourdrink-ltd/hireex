"""Unit tests for A-11 ATS fingerprinting.

Covers known-subdomain hits, HTML-embed scans (one per provider), and a
negative case where none of the signals fire. All HTTP traffic is
mocked via ``respx`` — the tests never reach the network.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import httpx
import pytest
import respx

from core.agents.extraction.fingerprint import (
    ATSFingerprint,
    detect_ats,
)


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    """Shared async client; respx intercepts every call."""
    async with httpx.AsyncClient() as c:
        yield c


@pytest.mark.asyncio
@respx.mock
async def test_greenhouse_hint_url_resolves_immediately(
    client: httpx.AsyncClient,
) -> None:
    """A vendor-subdomain hint needs zero HTTP calls."""
    hint = "https://boards.greenhouse.io/acme"
    fp = await detect_ats("acme.com", client=client, careers_url_hint=hint)
    assert fp == ATSFingerprint(provider="greenhouse", slug="acme")
    assert not respx.calls.called


@pytest.mark.asyncio
@respx.mock
async def test_greenhouse_embed_in_self_hosted_careers(
    client: httpx.AsyncClient,
) -> None:
    """Greenhouse embed script on a self-hosted page → positive match."""
    html = (
        "<html><head><title>Acme jobs</title></head><body>"
        "<div id='grnhse_app'></div>"
        "<script src='https://boards.greenhouse.io/embed/job_board/"
        "js?for=acme-corp'></script>"
        "</body></html>"
    )
    respx.get("https://acme.com/careers").mock(
        return_value=httpx.Response(200, text=html),
    )
    fp = await detect_ats("acme.com", client=client)
    assert fp == ATSFingerprint(provider="greenhouse", slug="acme-corp")


@pytest.mark.asyncio
@respx.mock
async def test_lever_iframe_embed(client: httpx.AsyncClient) -> None:
    """Lever iframe → positive match."""
    html = (
        "<html><body>"
        "<iframe src='https://jobs.lever.co/example-co/'></iframe>"
        "</body></html>"
    )
    respx.get("https://example.co/careers").mock(
        return_value=httpx.Response(200, text=html),
    )
    fp = await detect_ats("example.co", client=client)
    assert fp == ATSFingerprint(provider="lever", slug="example-co")


@pytest.mark.asyncio
@respx.mock
async def test_ashby_data_attribute_embed(
    client: httpx.AsyncClient,
) -> None:
    """Ashby widget ``data-ashby-job-board-id`` → positive match."""
    html = "<html><body><div data-ashby-job-board-id='widgetco'></div></body></html>"
    respx.get("https://widgetco.com/careers").mock(
        return_value=httpx.Response(200, text=html),
    )
    fp = await detect_ats("widgetco.com", client=client)
    assert fp == ATSFingerprint(provider="ashby", slug="widgetco")


@pytest.mark.asyncio
@respx.mock
async def test_workable_embed(client: httpx.AsyncClient) -> None:
    """Workable subdomain in anchor href → positive match."""
    html = (
        "<html><body>"
        "<a href='https://apply.workable.com/acmeworks/j/abc'>Apply</a>"
        "</body></html>"
    )
    respx.get("https://acmeworks.io/careers").mock(
        return_value=httpx.Response(200, text=html),
    )
    fp = await detect_ats("acmeworks.io", client=client)
    assert fp == ATSFingerprint(provider="workable", slug="acmeworks")


@pytest.mark.asyncio
@respx.mock
async def test_smartrecruiters_careers_link(
    client: httpx.AsyncClient,
) -> None:
    """SmartRecruiters careers.* link → positive match."""
    html = (
        "<html><body>"
        "<a href='https://careers.smartrecruiters.com/FooCorp'>"
        "See jobs</a>"
        "</body></html>"
    )
    respx.get("https://foocorp.example/careers").mock(
        return_value=httpx.Response(200, text=html),
    )
    fp = await detect_ats("foocorp.example", client=client)
    assert fp == ATSFingerprint(
        provider="smartrecruiters",
        slug="FooCorp",
    )


@pytest.mark.asyncio
@respx.mock
async def test_no_signal_returns_none(client: httpx.AsyncClient) -> None:
    """A careers page without any vendor signature → ``None``."""
    html = (
        "<html><body><h1>Careers</h1><p>We're not hiring right now.</p></body></html>"
    )
    # Every candidate path returns the same benign body so we exhaust
    # the probe list without a hit.
    respx.get(url__regex=r"https://noats\.co/.*").mock(
        return_value=httpx.Response(200, text=html),
    )
    fp = await detect_ats("noats.co", client=client)
    assert fp is None


@pytest.mark.asyncio
@respx.mock
async def test_all_fetches_4xx_returns_none(
    client: httpx.AsyncClient,
) -> None:
    """Every careers URL 404s → no fingerprint, no crash."""
    respx.get(url__regex=r"https://gone\.example/.*").mock(
        return_value=httpx.Response(404),
    )
    fp = await detect_ats("gone.example", client=client)
    assert fp is None


@pytest.mark.asyncio
@respx.mock
async def test_redirect_to_vendor_subdomain(
    client: httpx.AsyncClient,
) -> None:
    """302 → Greenhouse board URL is caught from ``response.url``."""
    respx.get("https://redirectsite.com/careers").mock(
        return_value=httpx.Response(
            302,
            headers={"location": "https://boards.greenhouse.io/redirectco"},
        ),
    )
    respx.get("https://boards.greenhouse.io/redirectco").mock(
        return_value=httpx.Response(
            200,
            text="<html><body><p>redirectco jobs</p></body></html>",
        ),
    )
    fp = await detect_ats("redirectsite.com", client=client)
    assert fp == ATSFingerprint(provider="greenhouse", slug="redirectco")
