"""Unit tests for the A-09 funding-RSS signal adapter.

Upstream is mocked with ``respx``. A ``_StateStub`` services the
adapter's cursor / dedup / audit calls without a real Postgres.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
import respx

from core.agents.adapters.funding_rss import FundingRssSignalAdapter
from core.agents.metrics import reset_registry_for_tests

pytestmark = pytest.mark.asyncio

_FEED_URL = "https://techcrunch.com/feed/"


class _AuditStub:
    def __init__(self) -> None:
        self.entries: list[dict[str, Any]] = []

    async def write(
        self,
        *,
        event: str,
        ref_ids: dict[str, Any] | None = None,
        **_: Any,
    ) -> None:
        self.entries.append({"event": event, "ref_ids": ref_ids or {}})


class _StateStub:
    def __init__(
        self,
        *,
        cursor: datetime | None = None,
        existing_urls: set[str] | None = None,
    ) -> None:
        self._cursor = cursor
        self._existing = existing_urls or set()
        self.audit_log = _AuditStub()

    async def get_last_fired_ts(self, kind: str) -> datetime | None:
        return self._cursor

    async def signal_exists(
        self,
        *,
        url: str | None = None,
        raw_text: str | None = None,
    ) -> bool:
        return url in self._existing


@pytest.fixture(autouse=True)
def _reset_metrics() -> None:
    reset_registry_for_tests()


def _rss_body(items: list[tuple[str, str, str]]) -> str:
    """Build a minimal RSS 2.0 body from ``(title, link, pubDate)`` rows."""
    body = "".join(
        f"<item><title>{t}</title><link>{lk}</link><pubDate>{pd}</pubDate></item>"
        for t, lk, pd in items
    )
    return (
        "<?xml version='1.0'?>"
        "<rss version='2.0'><channel>"
        "<title>TechCrunch</title>"
        f"{body}"
        "</channel></rss>"
    )


@respx.mock
async def test_funding_happy_path_funding_markers_only() -> None:
    """Entries without funding markers are dropped by the heuristic."""
    body = _rss_body(
        [
            (
                "Acme raises Series B",
                "https://techcrunch.com/acme-series-b/",
                "Mon, 01 Jan 2024 12:00:00 GMT",
            ),
            (
                "CEO joins board",
                "https://techcrunch.com/ceo-joins/",
                "Tue, 02 Jan 2024 12:00:00 GMT",
            ),
        ]
    )
    respx.get(_FEED_URL).mock(return_value=httpx.Response(200, text=body))
    adapter = FundingRssSignalAdapter(feeds=(_FEED_URL,))
    state = _StateStub()

    signals = await adapter.fetch(state)

    urls = [s.url for s in signals]
    assert urls == ["https://techcrunch.com/acme-series-b/"]
    assert signals[0].signal_strength == pytest.approx(0.85)


@respx.mock
async def test_funding_429_swallowed_and_audited() -> None:
    """Rate-limit response emits no signals but writes an audit row."""
    respx.get(_FEED_URL).mock(return_value=httpx.Response(429))
    adapter = FundingRssSignalAdapter(feeds=(_FEED_URL,))
    state = _StateStub()

    signals = await adapter.fetch(state)

    assert signals == []
    ref = state.audit_log.entries[0]["ref_ids"]
    assert ref["channel"] == "funding_rss"
    assert ref["status"] == 429


@respx.mock
async def test_funding_cursor_filters_old_entries() -> None:
    """Entries at or before the cursor are filtered out."""
    body = _rss_body(
        [
            (
                "Acme raises Series A",
                "https://techcrunch.com/acme-a/",
                "Mon, 01 Jan 2024 00:00:00 GMT",
            ),
            (
                "Beta raises seed funding",
                "https://techcrunch.com/beta-seed/",
                "Fri, 05 Jan 2024 00:00:00 GMT",
            ),
        ]
    )
    respx.get(_FEED_URL).mock(return_value=httpx.Response(200, text=body))
    adapter = FundingRssSignalAdapter(feeds=(_FEED_URL,))
    state = _StateStub(cursor=datetime(2024, 1, 3, tzinfo=UTC))

    signals = await adapter.fetch(state)

    urls = [s.url for s in signals]
    assert urls == ["https://techcrunch.com/beta-seed/"]


@respx.mock
async def test_funding_dedup_via_signal_exists() -> None:
    """URLs pre-seeded in ``signal_exists`` are skipped."""
    body = _rss_body(
        [
            (
                "Acme raises Series B",
                "https://techcrunch.com/acme-b/",
                "Mon, 01 Jan 2024 12:00:00 GMT",
            ),
        ]
    )
    respx.get(_FEED_URL).mock(return_value=httpx.Response(200, text=body))
    adapter = FundingRssSignalAdapter(feeds=(_FEED_URL,))
    state = _StateStub(existing_urls={"https://techcrunch.com/acme-b/"})

    signals = await adapter.fetch(state)

    assert signals == []


@respx.mock
async def test_funding_metadata_round_and_sector_populated() -> None:
    """§4.3 Rule A can only fire when round / sector land in metadata."""
    body = _rss_body(
        [
            (
                "Acme AI raises Series A to build LLM tooling",
                "https://techcrunch.com/acme-a/",
                "Mon, 01 Jan 2024 12:00:00 GMT",
            ),
            (
                "Zeta legaltech raises seed round",
                "https://techcrunch.com/zeta-seed/",
                "Mon, 01 Jan 2024 12:00:00 GMT",
            ),
        ]
    )
    respx.get(_FEED_URL).mock(return_value=httpx.Response(200, text=body))
    adapter = FundingRssSignalAdapter(feeds=(_FEED_URL,))
    state = _StateStub()

    signals = await adapter.fetch(state)

    assert len(signals) == 2
    acme = next(s for s in signals if "acme-a" in (s.url or ""))
    assert acme.metadata.get("round") == "series_a"
    assert acme.metadata.get("sector") == "ai"
    zeta = next(s for s in signals if "zeta-seed" in (s.url or ""))
    assert zeta.metadata.get("round") == "seed"
    assert zeta.metadata.get("sector") == "legaltech"
