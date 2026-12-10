"""Funding-RSS signal adapter (§4.1 — strength 0.85).

Fans in one or more funding-announcement RSS feeds (TechCrunch by
default). ``feedparser`` is already a dep so we use it instead of
re-rolling XML parsing. Each entry becomes one
:class:`core.agents.schemas.SignalDTO` with ``source_channel='funding_rss'``.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
import re
from typing import TYPE_CHECKING, Any, ClassVar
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

_TIMEOUT = httpx.Timeout(15.0, connect=5.0)
_DEFAULT_FEEDS: tuple[str, ...] = ("https://techcrunch.com/feed/",)
# Publisher names kept on every item (compliance TC-1): the item text and
# its link to the full article are stored unchanged, never rewritten.
_FEED_NAMES: dict[str, str] = {_DEFAULT_FEEDS[0]: "TechCrunch"}

# Keep the filter cheap and permissive — downstream signal→company
# resolution (A-10) handles the heavy lifting.
_FUNDING_MARKERS = re.compile(
    r"\b(raises?|raised|seed|series\s+[a-e]|funding|round|investors?)\b",
    re.IGNORECASE,
)

# Pluck the funding round label out of the entry body so §4.3 Rule A
# (funding_rss + series_a+ + target sector) can actually fire. Without
# this, ``metadata['round']`` stayed ``None`` and every funding_rss
# signal quietly missed the rule.
_ROUND_RE = re.compile(
    r"\b(?:"
    r"(series\s+[a-e])"  # "Series A" / "series b"
    r"|(seed\s+round)"  # "seed round"
    r"|(?<!\w)(seed)(?!\w)"  # "seed"
    r"|(pre[-\s]?seed)"  # "pre-seed"
    r")\b",
    re.IGNORECASE,
)

# Best-effort sector sniff. Picks up explicit mentions of common
# Blueprint §2 target_sector buckets in the headline / summary so
# Rule A doesn't drop every real lead for missing metadata.
_SECTOR_ALIASES: dict[str, str] = {
    "ai": "ai",
    "artificial intelligence": "ai",
    "machine learning": "ai",
    "ml": "ai",
    "llm": "ai",
    "legaltech": "legaltech",
    "legal tech": "legaltech",
    "fintech": "fintech",
    "healthtech": "healthtech",
    "health tech": "healthtech",
    "biotech": "biotech",
    "cybersecurity": "cybersecurity",
    "devtools": "devtools",
    "dev tools": "devtools",
    "observability": "observability",
}


def _extract_round(body: str) -> str | None:
    """Normalise a detected funding round to ``series_a`` / ``seed`` form.

    Collapses "seed round" / "seed" → ``seed``, "pre-seed" → ``pre_seed``,
    and "Series A" → ``series_a``. The §4.3 Rule A check is keyed on the
    canonical form.
    """
    m = _ROUND_RE.search(body)
    if not m:
        return None
    raw = next((g for g in m.groups() if g), "").strip().lower()
    if not raw:
        return None
    normalised = re.sub(r"[\s-]+", "_", raw)
    # "seed_round" collapses to plain "seed" so Rule A's caller reads the
    # same token regardless of how the RSS headline phrases it.
    if normalised == "seed_round":
        return "seed"
    return normalised


def _extract_sector(body: str) -> str | None:
    """Return the first matched sector alias, lowercased and canonicalised."""
    lowered = body.lower()
    for alias, canonical in _SECTOR_ALIASES.items():
        # Word-boundary match against multi-word aliases — "ml" must not
        # pick up "html" or "mlk"; "ai" must not match "airbnb".
        pattern = r"\b" + re.escape(alias) + r"\b"
        if re.search(pattern, lowered):
            return canonical
    return None


@register_signal_source
class FundingRssSignalAdapter:
    """Funding-announcement RSS adapter (blueprint §4.1, strength 0.85)."""

    kind: ClassVar[str] = "funding_rss"
    poll_freq_seconds: ClassVar[int] = 86_400
    signal_strength_default: ClassVar[float] = 0.85
    enabled: ClassVar[bool] = True

    def __init__(self, *, feeds: tuple[str, ...] = _DEFAULT_FEEDS) -> None:
        """Bind the adapter to ``feeds`` (defaults to TechCrunch)."""
        self._feeds = tuple(feeds) or _DEFAULT_FEEDS

    async def fetch(self, state: GraphState) -> list[SignalDTO]:
        """Fetch all feeds, parse, emit after-cursor signals."""
        cursor = await state.get_last_fired_ts(self.kind)
        out: list[SignalDTO] = []

        async with httpx.AsyncClient(
            timeout=_TIMEOUT,
            headers=default_headers(
                {"Accept": "application/rss+xml, application/xml;q=0.9, */*;q=0.8"},
            ),
            follow_redirects=True,
        ) as client:
            for feed_url in self._feeds:
                parsed = await self._fetch_one(client, state, feed_url)
                if parsed is None:
                    continue
                for entry in parsed.entries or []:
                    signal = self._entry_to_signal(entry, feed_url, cursor)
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
        feed_url: str,
    ) -> feedparser.FeedParserDict | None:
        """Fetch ``feed_url`` via throttled GET and parse into feedparser."""
        host = urlparse(feed_url).netloc or "unknown"
        resp = await http_get(client, feed_url, state=state, host=host)
        if resp is None or resp.status_code >= 400:
            status = resp.status_code if resp is not None else 0
            await audit_fetch_failure(
                state,
                channel=self.kind,
                status=status,
                url=feed_url,
            )
            log.warning(
                "agent.signal.funding_rss.fetch_failed",
                status=status,
                feed=feed_url,
            )
            return None
        return await asyncio.to_thread(feedparser.parse, resp.text)

    def _entry_to_signal(
        self,
        entry: feedparser.FeedParserDict,
        feed_url: str,
        cursor: datetime | None,
    ) -> SignalDTO | None:
        """Map one RSS entry to a :class:`SignalDTO` (or ``None``)."""
        title = (entry.get("title") or "").strip()
        link = entry.get("link") or ""
        if not title or not link:
            return None
        summary = (entry.get("summary") or "").strip()
        observed = _parse_pub_ts(entry)
        if cursor is not None and observed <= cursor:
            return None
        body = f"{title}\n{summary}".strip()
        if not _FUNDING_MARKERS.search(body):
            return None
        metadata: dict[str, Any] = {"feed": feed_url}
        publisher = _FEED_NAMES.get(feed_url)
        if publisher:
            metadata["source_name"] = publisher
        round_label = _extract_round(body)
        if round_label:
            metadata["round"] = round_label
        sector = _extract_sector(body)
        if sector:
            metadata["sector"] = sector
        return SignalDTO(
            uuid=uuid4(),
            source_channel=self.kind,
            raw_text=body[:4000],
            url=link,
            entity_mentions=[],
            signal_strength=self.signal_strength_default,
            observed_ts=observed,
            metadata=metadata,
        )


def _parse_pub_ts(entry: feedparser.FeedParserDict) -> datetime:
    """Return ``entry.published_parsed`` as a UTC datetime, or now()."""
    st = entry.get("published_parsed") or entry.get("updated_parsed")
    if st is None:
        return datetime.now(tz=UTC)
    try:
        return datetime(*st[:6], tzinfo=UTC)
    except (TypeError, ValueError):
        return datetime.now(tz=UTC)


__all__ = ("FundingRssSignalAdapter",)
