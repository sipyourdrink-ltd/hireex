"""X/Twitter-post signal adapter (§4.1 — strength 0.55).

Reads a curated list of X handles via an RSSHub or Nitter mirror.
Upstream mirrors are frequently unreachable (502/504/DNS); the adapter
writes a single ``signal_fetch_failed`` audit row and returns ``[]`` on
every failure mode so the coordinator tick never crashes on X flakiness.
``source_channel='x_post'``.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
import re
from typing import TYPE_CHECKING, ClassVar
from urllib.parse import urlparse
from uuid import uuid4

import feedparser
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

_TIMEOUT = httpx.Timeout(12.0, connect=4.0)
_DEFAULT_RSS_BASE = "https://rsshub.app/twitter/user"

# Hiring-mention keywords trim the firehose; downstream LLM filter
# finalises intent.
_HIRING_MARKERS = re.compile(
    r"\b(hiring|open\s+role|we'?re\s+hiring|join\s+us|applied|apply|"
    r"career[s]?)\b",
    re.IGNORECASE,
)


@register_signal_source
class XPostSignalAdapter:
    """X/Twitter-post adapter (blueprint §4.1, strength 0.55)."""

    kind: ClassVar[str] = "x_post"
    poll_freq_seconds: ClassVar[int] = 3_600
    signal_strength_default: ClassVar[float] = 0.55
    enabled: ClassVar[bool] = True

    def __init__(
        self,
        *,
        rss_base: str = _DEFAULT_RSS_BASE,
        handles: tuple[str, ...] = (),
    ) -> None:
        """Bind the adapter to ``rss_base`` + watched ``handles``."""
        self._rss_base = rss_base.rstrip("/")
        self._handles = tuple(handles)

    async def fetch(self, state: GraphState) -> list[SignalDTO]:
        """Fetch each watched handle's feed, emit after-cursor signals."""
        if not self._handles:
            return []
        cursor = await state.get_last_fired_ts(self.kind)
        out: list[SignalDTO] = []

        async with httpx.AsyncClient(
            timeout=_TIMEOUT,
            headers=default_headers(
                {"Accept": "application/rss+xml, application/xml;q=0.9"},
            ),
            follow_redirects=True,
        ) as client:
            for handle in self._handles:
                parsed = await self._fetch_one(client, state, handle)
                if parsed is None:
                    continue
                for entry in parsed.entries or []:
                    signal = self._entry_to_signal(entry, handle, cursor)
                    if signal is None:
                        continue
                    if await state.signal_exists(
                        url=signal.url,
                        raw_text=signal.raw_text,
                    ):
                        continue
                    out.append(signal)

        if out and agent_signals_consumed_total is not None:
            agent_signals_consumed_total.labels(channel=self.kind).inc(len(out))
        return out

    async def _fetch_one(
        self,
        client: httpx.AsyncClient,
        state: GraphState,
        handle: str,
    ) -> feedparser.FeedParserDict | None:
        """Fetch one handle's RSS; swallow + audit on 5xx / timeout."""
        url = f"{self._rss_base}/{handle}"
        host = urlparse(url).netloc or "rsshub.app"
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
                "agent.signal.x_post.fetch_failed",
                status=status,
                handle=handle,
            )
            return None
        return await asyncio.to_thread(feedparser.parse, resp.text)

    def _entry_to_signal(
        self,
        entry: feedparser.FeedParserDict,
        handle: str,
        cursor: datetime | None,
    ) -> SignalDTO | None:
        """Map one RSS entry to a :class:`SignalDTO` (or ``None``)."""
        text = (entry.get("title") or entry.get("summary") or "").strip()
        link = entry.get("link") or ""
        if not text or not link:
            return None
        if not _HIRING_MARKERS.search(text):
            return None
        observed = _parse_pub_ts(entry)
        if cursor is not None and observed <= cursor:
            return None
        return SignalDTO(
            uuid=uuid4(),
            source_channel=self.kind,
            raw_text=text[:4000],
            url=link,
            entity_mentions=[{"kind": "handle", "name": handle}],
            signal_strength=self.signal_strength_default,
            observed_ts=observed,
            metadata={"handle": handle},
        )


def _parse_pub_ts(entry: feedparser.FeedParserDict) -> datetime:
    """Return entry's parsed pub date as UTC, or ``now()``."""
    st = entry.get("published_parsed") or entry.get("updated_parsed")
    if st is None:
        return datetime.now(tz=UTC)
    try:
        return datetime(*st[:6], tzinfo=UTC)
    except (TypeError, ValueError):
        return datetime.now(tz=UTC)


__all__ = ("XPostSignalAdapter",)
