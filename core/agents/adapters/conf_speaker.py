"""Conference-speaker signal adapter (§4.1 — strength 0.70).

Scrapes a configurable list of conference speaker pages (NeurIPS / ICML
by default). One signal per speaker entry with
``source_channel='conf_speaker'`` — "$speaker at $venue" is a weak
hiring signal for the speaker's affiliation.
"""

from __future__ import annotations

from datetime import UTC, datetime
import re
from typing import TYPE_CHECKING, ClassVar
from urllib.parse import urlparse
from uuid import uuid4

from bs4 import BeautifulSoup
import httpx
import structlog

from core.agents.adapters._http import (
    audit_fetch_failure,
    default_headers,
    http_get,
)
from core.agents.adapters.registry import register_signal_source
from core.agents.metrics import agent_signals_consumed_total
from core.agents.schemas import SignalDTO

if TYPE_CHECKING:
    from core.agents.state import GraphState

log = structlog.get_logger(__name__)

_TIMEOUT = httpx.Timeout(20.0, connect=5.0)
_DEFAULT_URLS: tuple[str, ...] = (
    "https://neurips.cc/Conferences/2025/Speakers",
    "https://icml.cc/Conferences/2025/Speakers",
)

# Match "Name - Affiliation" / "Name, Affiliation" forms. The char
# class accepts ASCII hyphen + em-dash (U+2014) + en-dash (U+2013)
# because conference pages use any of the three interchangeably.
_NAME_AFFIL = re.compile(
    "^(?P<name>[^,\\u2013\\u2014-]+?)[,\\u2013\\u2014-]\\s*(?P<aff>.+)$",
)


@register_signal_source
class ConfSpeakerSignalAdapter:
    """Conference-speaker-list adapter (blueprint §4.1, strength 0.70)."""

    kind: ClassVar[str] = "conf_speaker"
    poll_freq_seconds: ClassVar[int] = 90 * 86_400
    signal_strength_default: ClassVar[float] = 0.70
    enabled: ClassVar[bool] = True

    def __init__(self, *, urls: tuple[str, ...] = _DEFAULT_URLS) -> None:
        """Bind the adapter to ``urls`` (defaults to NeurIPS + ICML)."""
        self._urls = tuple(urls) or _DEFAULT_URLS

    async def fetch(self, state: GraphState) -> list[SignalDTO]:
        """Fetch every configured URL and extract speaker rows."""
        cursor = await state.get_last_fired_ts(self.kind)
        out: list[SignalDTO] = []

        async with httpx.AsyncClient(
            timeout=_TIMEOUT,
            headers=default_headers(
                {"Accept": "text/html,application/xhtml+xml;q=0.9"},
            ),
            follow_redirects=True,
        ) as client:
            for url in self._urls:
                signals = await self._fetch_one(client, state, url, cursor)
                for sig in signals:
                    if await state.signal_exists(
                        url=sig.url,
                        raw_text=sig.raw_text,
                    ):
                        continue
                    out.append(sig)

        if out and agent_signals_consumed_total is not None:
            agent_signals_consumed_total.labels(channel=self.kind).inc(len(out))
        return out

    async def _fetch_one(
        self,
        client: httpx.AsyncClient,
        state: GraphState,
        url: str,
        cursor: datetime | None,
    ) -> list[SignalDTO]:
        """Fetch + parse a single speaker page."""
        host = urlparse(url).netloc or "unknown"
        resp = await http_get(client, url, state=state, host=host)
        if resp is None or resp.status_code >= 400:
            status = resp.status_code if resp is not None else 0
            await audit_fetch_failure(
                state,
                channel=self.kind,
                status=status,
                url=url,
            )
            log.warning(
                "agent.signal.conf_speaker.fetch_failed",
                status=status,
                url=url,
            )
            return []
        return self._parse(resp.text, url, cursor)

    def _parse(
        self,
        html: str,
        source_url: str,
        cursor: datetime | None,
    ) -> list[SignalDTO]:
        """Extract speaker rows from ``html``.

        Targets list-item markup first, then falls back to headings with
        adjacent paragraphs. Keeps the parser conservative — noise here
        is fine, downstream A-10 resolution filters again.
        """
        soup = BeautifulSoup(html, "lxml")
        now = datetime.now(tz=UTC)
        if cursor is not None and cursor > now:
            return []

        rows: list[SignalDTO] = []
        for card in soup.select("li, .speaker, .speaker-card, h3"):
            text = card.get_text(" ", strip=True)
            if not text or len(text) < 5:
                continue
            match = _NAME_AFFIL.match(text)
            if not match:
                continue
            name = match.group("name").strip()
            affiliation = match.group("aff").strip()
            if not name or not affiliation:
                continue
            rows.append(
                SignalDTO(
                    uuid=uuid4(),
                    source_channel=self.kind,
                    raw_text=f"{name} — {affiliation}",
                    url=source_url,
                    entity_mentions=[
                        {"kind": "person", "name": name},
                        {"kind": "company", "name": affiliation},
                    ],
                    signal_strength=self.signal_strength_default,
                    observed_ts=now,
                    metadata={"conference": source_url},
                ),
            )
        return rows


__all__ = ("ConfSpeakerSignalAdapter",)
