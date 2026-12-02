"""Unit tests for the A-09 X/Twitter-post signal adapter."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
import respx

from core.agents.adapters.x_post import XPostSignalAdapter
from core.agents.metrics import reset_registry_for_tests

pytestmark = pytest.mark.asyncio

_BASE = "https://rsshub.app/twitter/user"
_HANDLE = "acme_careers"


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
    """Build a minimal RSS 2.0 body from rows."""
    body = "".join(
        f"<item><title>{t}</title><link>{lk}</link><pubDate>{pd}</pubDate></item>"
        for t, lk, pd in items
    )
    return (
        "<?xml version='1.0'?>"
        "<rss version='2.0'><channel>"
        "<title>Acme</title>"
        f"{body}"
        "</channel></rss>"
    )


@respx.mock
async def test_x_happy_path_keeps_only_hiring_posts() -> None:
    """Hiring-keyword posts kept, others discarded."""
    body = _rss_body(
        [
            (
                "We are hiring Senior SREs",
                "https://rsshub.app/tweet/1",
                "Mon, 01 Jan 2024 12:00:00 GMT",
            ),
            (
                "Just grabbed coffee",
                "https://rsshub.app/tweet/2",
                "Tue, 02 Jan 2024 12:00:00 GMT",
            ),
        ]
    )
    respx.get(f"{_BASE}/{_HANDLE}").mock(
        return_value=httpx.Response(200, text=body),
    )
    adapter = XPostSignalAdapter(rss_base=_BASE, handles=(_HANDLE,))
    state = _StateStub()

    signals = await adapter.fetch(state)

    urls = [s.url for s in signals]
    assert urls == ["https://rsshub.app/tweet/1"]
    assert signals[0].signal_strength == pytest.approx(0.55)


@respx.mock
async def test_x_502_graceful_degrade_audits() -> None:
    """502 (common for rsshub) returns ``[]`` and writes audit row."""
    respx.get(f"{_BASE}/{_HANDLE}").mock(
        return_value=httpx.Response(502),
    )
    adapter = XPostSignalAdapter(rss_base=_BASE, handles=(_HANDLE,))
    state = _StateStub()

    signals = await adapter.fetch(state)

    assert signals == []
    assert state.audit_log.entries[0]["ref_ids"]["status"] == 502


@respx.mock
async def test_x_cursor_filters_old_posts() -> None:
    """Posts at or before the cursor are dropped."""
    body = _rss_body(
        [
            (
                "We are hiring engineers",
                "https://rsshub.app/tweet/old",
                "Mon, 01 Jan 2024 00:00:00 GMT",
            ),
            (
                "We are hiring SREs",
                "https://rsshub.app/tweet/new",
                "Fri, 05 Jan 2024 00:00:00 GMT",
            ),
        ]
    )
    respx.get(f"{_BASE}/{_HANDLE}").mock(
        return_value=httpx.Response(200, text=body),
    )
    adapter = XPostSignalAdapter(rss_base=_BASE, handles=(_HANDLE,))
    state = _StateStub(cursor=datetime(2024, 1, 3, tzinfo=UTC))

    signals = await adapter.fetch(state)

    urls = [s.url for s in signals]
    assert urls == ["https://rsshub.app/tweet/new"]


@respx.mock
async def test_x_dedup_via_signal_exists() -> None:
    """URL already seen → adapter drops the duplicate."""
    body = _rss_body(
        [
            (
                "We are hiring",
                "https://rsshub.app/tweet/dup",
                "Mon, 01 Jan 2024 00:00:00 GMT",
            ),
        ]
    )
    respx.get(f"{_BASE}/{_HANDLE}").mock(
        return_value=httpx.Response(200, text=body),
    )
    adapter = XPostSignalAdapter(rss_base=_BASE, handles=(_HANDLE,))
    state = _StateStub(existing_urls={"https://rsshub.app/tweet/dup"})

    signals = await adapter.fetch(state)

    assert signals == []
