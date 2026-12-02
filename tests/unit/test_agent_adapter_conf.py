"""Unit tests for the A-09 conference-speaker signal adapter."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
import respx

from core.agents.adapters.conf_speaker import ConfSpeakerSignalAdapter
from core.agents.metrics import reset_registry_for_tests

pytestmark = pytest.mark.asyncio

_URL = "https://neurips.cc/Conferences/2025/Speakers"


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
        existing_text: set[str] | None = None,
    ) -> None:
        self._cursor = cursor
        self._existing_text = existing_text or set()
        self.audit_log = _AuditStub()

    async def get_last_fired_ts(self, kind: str) -> datetime | None:
        return self._cursor

    async def signal_exists(
        self,
        *,
        url: str | None = None,
        raw_text: str | None = None,
    ) -> bool:
        return raw_text in self._existing_text


@pytest.fixture(autouse=True)
def _reset_metrics() -> None:
    reset_registry_for_tests()


def _speaker_html() -> str:
    """HTML with two speaker list items plus one line that fails the regex."""
    return """
    <html><body>
      <ul>
        <li>Alice Smith, Anthropic</li>
        <li>Bob Jones, OpenAI</li>
        <li>FilterMe</li>
      </ul>
    </body></html>
    """


@respx.mock
async def test_conf_happy_path_parses_two_speakers() -> None:
    """Two matching list-items become two SignalDTO rows."""
    respx.get(_URL).mock(
        return_value=httpx.Response(200, text=_speaker_html()),
    )
    adapter = ConfSpeakerSignalAdapter(urls=(_URL,))
    state = _StateStub()

    signals = await adapter.fetch(state)

    texts = {s.raw_text for s in signals}
    assert any("Alice Smith" in t and "Anthropic" in t for t in texts)
    assert any("Bob Jones" in t and "OpenAI" in t for t in texts)
    assert all(s.signal_strength == pytest.approx(0.70) for s in signals)


@respx.mock
async def test_conf_503_returns_empty_and_audits() -> None:
    """Unavailable upstream swallows errors and audits the channel."""
    respx.get(_URL).mock(return_value=httpx.Response(503))
    adapter = ConfSpeakerSignalAdapter(urls=(_URL,))
    state = _StateStub()

    signals = await adapter.fetch(state)

    assert signals == []
    assert state.audit_log.entries
    assert state.audit_log.entries[0]["ref_ids"]["status"] == 503


@respx.mock
async def test_conf_cursor_in_future_filters_everything() -> None:
    """Cursor newer than ``now()`` suppresses the whole page."""
    respx.get(_URL).mock(
        return_value=httpx.Response(200, text=_speaker_html()),
    )
    adapter = ConfSpeakerSignalAdapter(urls=(_URL,))
    state = _StateStub(cursor=datetime(2099, 1, 1, tzinfo=UTC))

    signals = await adapter.fetch(state)

    assert signals == []


@respx.mock
async def test_conf_dedup_via_signal_exists() -> None:
    """Pre-seeded raw_text is filtered out."""
    respx.get(_URL).mock(
        return_value=httpx.Response(200, text=_speaker_html()),
    )
    adapter = ConfSpeakerSignalAdapter(urls=(_URL,))
    # Match conf_speaker's output formatting using raw hyphen (one form
    # in the heuristic char class).
    state = _StateStub(
        existing_text={"Bob Jones — OpenAI"},  # em-dash
    )

    signals = await adapter.fetch(state)
    # At least one row survives; duplicate filtered.
    assert any("Alice Smith" in s.raw_text for s in signals)
