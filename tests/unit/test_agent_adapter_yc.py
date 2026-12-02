"""Unit tests for the A-09 YC-batch signal adapter (``yc_batch``).

All upstream HTTP is mocked with ``respx``. The ``GraphState`` surface
is replaced with a tiny stub that services the three adapter entry
points: ``get_last_fired_ts``, ``signal_exists``, and the optional
``audit_log.write``.

The adapter now targets YC's public Algolia index directly; fixtures
build the exact request envelope Algolia emits.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
import respx

from core.agents.adapters.yc_batch import (
    YcBatchSignalAdapter,
    _expand_batch,
)
from core.agents.metrics import reset_registry_for_tests

pytestmark = pytest.mark.asyncio

_ALGOLIA_URL = "https://45bwzj1sgc-dsn.algolia.net/1/indexes/*/queries"


class _AuditStub:
    """Capture ``signal_fetch_failed`` audit writes for assertions."""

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
    """Minimal :class:`GraphState` replacement for adapter unit tests."""

    def __init__(
        self,
        *,
        cursor: datetime | None = None,
        existing_urls: set[str] | None = None,
    ) -> None:
        self._cursor = cursor
        self._existing = existing_urls or set()
        self.audit_log = _AuditStub()
        self.signals_emitted: list[Any] = []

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
    """Drop the prometheus registry so each test starts clean."""
    reset_registry_for_tests()


def _algolia_payload(hits: list[dict[str, Any]]) -> dict[str, Any]:
    """Wrap ``hits`` in the multi-queries response envelope."""
    return {
        "results": [
            {
                "hits": hits,
                "nbHits": len(hits),
                "page": 0,
            },
        ],
    }


def test_expand_batch_short_codes() -> None:
    """Short codes map to Algolia long-form labels."""
    assert _expand_batch("W25") == "Winter 2025"
    assert _expand_batch("S24") == "Summer 2024"
    assert _expand_batch("F25") == "Fall 2025"
    assert _expand_batch("Winter 2026") == "Winter 2026"


@respx.mock
async def test_yc_happy_path_returns_two_signals() -> None:
    """Two Algolia hits → two SignalDTO rows keyed on website domain."""
    respx.post(_ALGOLIA_URL).mock(
        return_value=httpx.Response(
            200,
            json=_algolia_payload(
                [
                    {
                        "name": "Alpha",
                        "slug": "alpha",
                        "website": "https://alpha.ai",
                        "one_liner": "robots for farms",
                        "batch": "Winter 2025",
                        "isHiring": True,
                    },
                    {
                        "name": "Beta",
                        "slug": "beta",
                        "website": "https://beta.example.com/",
                        "one_liner": "ai for contracts",
                        "batch": "Winter 2025",
                        "isHiring": False,
                    },
                ]
            ),
        ),
    )
    adapter = YcBatchSignalAdapter(batch="W25")
    state = _StateStub()

    signals = await adapter.fetch(state)

    assert len(signals) == 2
    kinds = {s.source_channel for s in signals}
    assert kinds == {"yc_batch"}
    assert signals[0].signal_strength == pytest.approx(0.95)
    urls = {s.url for s in signals}
    assert "https://www.ycombinator.com/companies/alpha" in urls
    assert "https://www.ycombinator.com/companies/beta" in urls
    # Structured-lane resolver hint: entity_mentions carries domain.
    domains = {
        m["domain"] for s in signals for m in s.entity_mentions if m.get("domain")
    }
    assert domains == {"alpha.ai", "beta.example.com"}


@respx.mock
async def test_yc_500_returns_empty_and_audits() -> None:
    """On 500, adapter swallows error and writes a ``signal_fetch_failed``."""
    respx.post(_ALGOLIA_URL).mock(
        return_value=httpx.Response(500),
    )
    adapter = YcBatchSignalAdapter(batch="W25")
    state = _StateStub()

    signals = await adapter.fetch(state)

    assert signals == []
    assert any(e["event"] == "signal_fetch_failed" for e in state.audit_log.entries)
    ref = state.audit_log.entries[0]["ref_ids"]
    assert ref.get("channel") == "yc_batch"
    assert ref.get("status") == 500


@respx.mock
async def test_yc_dedup_via_signal_exists() -> None:
    """URL already present in ``signal_exists`` is filtered out."""
    respx.post(_ALGOLIA_URL).mock(
        return_value=httpx.Response(
            200,
            json=_algolia_payload(
                [
                    {
                        "name": "Alpha",
                        "slug": "alpha",
                        "website": "https://alpha.ai",
                        "batch": "Winter 2025",
                    },
                    {
                        "name": "Beta",
                        "slug": "beta",
                        "website": "https://beta.com",
                        "batch": "Winter 2025",
                    },
                ]
            ),
        ),
    )
    adapter = YcBatchSignalAdapter(batch="W25")
    state = _StateStub(
        existing_urls={"https://www.ycombinator.com/companies/alpha"},
    )

    signals = await adapter.fetch(state)

    urls = {s.url for s in signals}
    assert urls == {"https://www.ycombinator.com/companies/beta"}


@respx.mock
async def test_yc_cursor_in_future_filters_all() -> None:
    """A cursor newer than ``now()`` suppresses every emission."""
    respx.post(_ALGOLIA_URL).mock(
        return_value=httpx.Response(
            200,
            json=_algolia_payload(
                [
                    {"name": "Alpha", "slug": "alpha", "batch": "Winter 2025"},
                ]
            ),
        ),
    )
    adapter = YcBatchSignalAdapter(batch="W25")
    future = datetime(2099, 1, 1, tzinfo=UTC)
    state = _StateStub(cursor=future)

    signals = await adapter.fetch(state)

    assert signals == []


@respx.mock
async def test_yc_empty_hits_returns_empty_no_audit() -> None:
    """Empty Algolia response is a clean ``empty`` result, not a failure."""
    respx.post(_ALGOLIA_URL).mock(
        return_value=httpx.Response(200, json=_algolia_payload([])),
    )
    adapter = YcBatchSignalAdapter(batch="W25")
    state = _StateStub()

    signals = await adapter.fetch(state)

    assert signals == []
    assert state.audit_log.entries == []
