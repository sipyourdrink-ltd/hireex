"""Unit tests for the A-09 HN Who-is-hiring signal adapter."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
import respx

from core.agents.adapters.hn_who_hiring import HnWhoHiringSignalAdapter
from core.agents.metrics import reset_registry_for_tests

pytestmark = pytest.mark.asyncio

_API_BASE = "https://hn.algolia.com/api/v1"
_SEARCH_BY_DATE = f"{_API_BASE}/search_by_date"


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


def _mount_parent_author(parent_id: int, title: str) -> None:
    """Mock the ``tags=story,author_whoishiring`` candidate.

    respx matches on the full URL including query string; the adapter
    emits the author-tagged URL first, so we stub that precise shape.
    """
    respx.get(
        f"{_SEARCH_BY_DATE}?tags=story,author_whoishiring&hitsPerPage=5",
    ).mock(
        return_value=httpx.Response(
            200,
            json={
                "hits": [
                    {"objectID": str(parent_id), "title": title},
                ],
            },
        ),
    )


def _mount_item(parent_id: int, children: list[dict[str, Any]]) -> None:
    """Hit the Algolia items endpoint with ``children`` attached."""
    respx.get(f"{_API_BASE}/items/{parent_id}").mock(
        return_value=httpx.Response(
            200,
            json={"id": parent_id, "children": children},
        ),
    )


@respx.mock
async def test_hn_happy_path_emits_one_signal_per_child() -> None:
    """Two child comments → two SignalDTO rows, correct strength."""
    _mount_parent_author(
        parent_id=42_000,
        title="Ask HN: Who is hiring? (April 2026)",
    )
    _mount_item(
        parent_id=42_000,
        children=[
            {
                "id": 1,
                "text": "Acme is hiring senior engineers",
                "created_at": "2024-02-01T12:00:00Z",
            },
            {
                "id": 2,
                "text": "Beta needs a DevRel",
                "created_at": "2024-02-02T10:00:00Z",
            },
        ],
    )

    adapter = HnWhoHiringSignalAdapter()
    state = _StateStub()

    signals = await adapter.fetch(state)

    assert all(s.signal_strength == pytest.approx(0.80) for s in signals)
    urls = {s.url for s in signals}
    assert urls == {
        "https://news.ycombinator.com/item?id=1",
        "https://news.ycombinator.com/item?id=2",
    }


@respx.mock
async def test_hn_skips_off_topic_candidate_hits() -> None:
    """Hits whose title paraphrases the prompt are skipped in favour of a match."""
    # First candidate returns an off-topic title — skipped.
    respx.get(
        f"{_SEARCH_BY_DATE}?tags=story,author_whoishiring&hitsPerPage=5",
    ).mock(
        return_value=httpx.Response(
            200,
            json={
                "hits": [
                    {"objectID": "9", "title": "Ask HN: Who wants to be hired?"},
                ],
            },
        ),
    )
    # Second candidate (keyword search) supplies the real parent.
    respx.get(
        f"{_SEARCH_BY_DATE}?query=Ask+HN%3A+Who+is+hiring&tags=story&hitsPerPage=10",
    ).mock(
        return_value=httpx.Response(
            200,
            json={
                "hits": [
                    {
                        "objectID": "99",
                        "title": "Ask HN: Who is hiring? (April 2026)",
                    },
                ],
            },
        ),
    )
    _mount_item(
        parent_id=99,
        children=[
            {
                "id": 5,
                "text": "Delta looking for SREs",
                "created_at": "2026-04-02T10:00:00Z",
            },
        ],
    )

    adapter = HnWhoHiringSignalAdapter()
    state = _StateStub()

    signals = await adapter.fetch(state)
    assert len(signals) == 1
    assert signals[0].url == "https://news.ycombinator.com/item?id=5"


@respx.mock
async def test_hn_500_on_search_audits_and_returns_empty() -> None:
    """500 at both search candidates terminates the fetch cleanly."""
    respx.get(
        f"{_SEARCH_BY_DATE}?tags=story,author_whoishiring&hitsPerPage=5",
    ).mock(return_value=httpx.Response(500))
    respx.get(
        f"{_SEARCH_BY_DATE}?query=Ask+HN%3A+Who+is+hiring&tags=story&hitsPerPage=10",
    ).mock(return_value=httpx.Response(500))

    adapter = HnWhoHiringSignalAdapter()
    state = _StateStub()

    signals = await adapter.fetch(state)

    assert signals == []
    assert any(e["event"] == "signal_fetch_failed" for e in state.audit_log.entries)


@respx.mock
async def test_hn_cursor_filters_older_children() -> None:
    """Cursor at Feb-01 12:30 drops the earlier child."""
    _mount_parent_author(
        parent_id=42_000,
        title="Ask HN: Who is hiring? (February 2024)",
    )
    _mount_item(
        parent_id=42_000,
        children=[
            {
                "id": 1,
                "text": "Acme is hiring senior engineers",
                "created_at": "2024-02-01T12:00:00Z",
            },
            {
                "id": 2,
                "text": "Beta needs a DevRel",
                "created_at": "2024-02-02T10:00:00Z",
            },
        ],
    )
    adapter = HnWhoHiringSignalAdapter()
    state = _StateStub(
        cursor=datetime(2024, 2, 1, 12, 30, tzinfo=UTC),
    )

    signals = await adapter.fetch(state)

    urls = [s.url for s in signals]
    assert urls == ["https://news.ycombinator.com/item?id=2"]


@respx.mock
async def test_hn_dedup_via_signal_exists() -> None:
    """Pre-seeded URL is filtered out."""
    _mount_parent_author(
        parent_id=42_000,
        title="Ask HN: Who is hiring? (February 2024)",
    )
    _mount_item(
        parent_id=42_000,
        children=[
            {
                "id": 1,
                "text": "Acme is hiring senior engineers",
                "created_at": "2024-02-01T12:00:00Z",
            },
        ],
    )
    adapter = HnWhoHiringSignalAdapter()
    state = _StateStub(
        existing_urls={"https://news.ycombinator.com/item?id=1"},
    )

    signals = await adapter.fetch(state)

    assert signals == []
