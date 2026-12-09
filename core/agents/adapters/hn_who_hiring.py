"""HN "Who is hiring?" signal adapter (§4.1 — strength 0.80).

Uses the free HN Algolia search API to find the most recent
"Ask HN: Who is hiring?" parent thread (posted once per month by
``whoishiring``) and pulls its top-level comments. One signal per
comment. ``source_channel='hn_who_hiring'``.

The previous revision used ``/search`` (relevance-sorted) which pinned
the parent to a 2020 thread — the cursor logic then filtered out every
fresh comment. This revision hits ``/search_by_date``, filters to
titles actually starting with ``"Ask HN: Who is hiring"`` (several
unrelated threads paraphrase the phrase), and picks the newest hit.

Polling cadence (MT-14)
-----------------------
``poll_freq_seconds = 6 * 3600`` (6 h). The previous value was
``30 * 86_400`` — once-a-month polling for a thread that accepts
fresh comments daily; that was Bug 2 of the 2026-04-24 incident.
Algolia's free tier supports ≥ 10 k req/month per IP; a 6-hour cadence
amounts to ~120 req/month per channel, well within budget.
"""

from __future__ import annotations

from datetime import UTC, datetime
import re
from typing import TYPE_CHECKING, Any, ClassVar
from urllib.parse import urlparse
from uuid import uuid4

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
_DEFAULT_API_BASE = "https://hn.algolia.com/api/v1"

# Pin the parent to threads whose title actually starts with the
# canonical phrase. "Ask HN: Who is hiring right now?" (2020) was
# returned first by the relevance-sorted endpoint, which is why the
# old search path pinned to a 2020 thread.
_PARENT_TITLE_RE = re.compile(r"^ask hn:\s*who\s*is\s*hiring", re.IGNORECASE)


@register_signal_source
class HnWhoHiringSignalAdapter:
    """HN "Who is hiring?" thread adapter (blueprint §4.1, strength 0.80)."""

    kind: ClassVar[str] = "hn_who_hiring"
    # MT-14: 6 h polling. Was 30 d (Bug 2, 2026-04-24 incident);
    # see module docstring for budget math.
    poll_freq_seconds: ClassVar[int] = 6 * 3600
    signal_strength_default: ClassVar[float] = 0.80
    enabled: ClassVar[bool] = True

    def __init__(self, *, api_base: str = _DEFAULT_API_BASE) -> None:
        """Bind the adapter to ``api_base`` (defaults to public Algolia)."""
        self._api_base = api_base.rstrip("/")

    async def fetch(self, state: GraphState) -> list[SignalDTO]:
        """Find the parent 'Who is hiring?' thread and pull comments."""
        cursor = await state.get_last_fired_ts(self.kind)
        host = urlparse(self._api_base).netloc or "hn.algolia.com"

        async with httpx.AsyncClient(
            timeout=_TIMEOUT,
            headers=default_headers({"Accept": "application/json"}),
            follow_redirects=True,
        ) as client:
            parent_id = await self._find_parent(client, state, host)
            if parent_id is None:
                return []
            item = await self._fetch_item(client, state, host, parent_id)
            if item is None:
                return []

            out: list[SignalDTO] = []
            for child in self._walk_children(item):
                signal = self._child_to_signal(child, parent_id, cursor)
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

    async def _find_parent(
        self,
        client: httpx.AsyncClient,
        state: GraphState,
        host: str,
    ) -> int | None:
        """Locate the most recent 'Who is hiring?' parent story.

        Uses ``search_by_date`` with ``tags=story,author_whoishiring``
        so the newest thread comes first and we never drift to the
        2020 "right now" paraphrase. Falls back to a generic date-sorted
        query when the authored-by tag yields nothing (Algolia
        occasionally reshards the author filter).
        """
        candidates = [
            (
                f"{self._api_base}/search_by_date"
                "?tags=story,author_whoishiring&hitsPerPage=5"
            ),
            (
                f"{self._api_base}/search_by_date"
                "?query=Ask+HN%3A+Who+is+hiring&tags=story&hitsPerPage=10"
            ),
        ]
        for url in candidates:
            parent = await self._try_candidate(client, state, host, url)
            if parent is not None:
                return parent
        return None

    async def _try_candidate(
        self,
        client: httpx.AsyncClient,
        state: GraphState,
        host: str,
        url: str,
    ) -> int | None:
        """Execute one search URL; return first acceptable parent id."""
        resp = await http_get(client, url, state=state, host=host)
        if resp is None or resp.status_code >= 400:
            status = resp.status_code if resp is not None else 0
            await audit_fetch_failure(
                state,
                channel=self.kind,
                status=status,
                url=url,
            )
            return None
        try:
            hits = resp.json().get("hits") or []
        except ValueError:
            return None
        for hit in hits:
            title = str(hit.get("title") or "")
            if not _PARENT_TITLE_RE.match(title):
                continue
            try:
                return int(hit.get("objectID"))
            except (TypeError, ValueError):
                continue
        return None

    async def _fetch_item(
        self,
        client: httpx.AsyncClient,
        state: GraphState,
        host: str,
        item_id: int,
    ) -> dict[str, Any] | None:
        """Fetch the parent item incl. ``children`` from Algolia."""
        url = f"{self._api_base}/items/{item_id}"
        resp = await http_get(client, url, state=state, host=host)
        if resp is None or resp.status_code >= 400:
            status = resp.status_code if resp is not None else 0
            await audit_fetch_failure(
                state,
                channel=self.kind,
                status=status,
                url=url,
            )
            return None
        try:
            return resp.json()
        except ValueError:
            return None

    def _walk_children(
        self,
        item: dict[str, Any],
    ) -> list[dict[str, Any]]:
        """Return direct children of the parent (ignore nested replies)."""
        children = item.get("children") or []
        return [c for c in children if isinstance(c, dict)]

    def _child_to_signal(
        self,
        child: dict[str, Any],
        parent_id: int,
        cursor: datetime | None,
    ) -> SignalDTO | None:
        """Map one comment dict to a :class:`SignalDTO`."""
        text = (child.get("text") or "").strip()
        if not text:
            return None
        child_id = child.get("id")
        if child_id is None:
            return None
        observed = _parse_created(child.get("created_at"))
        if cursor is not None and observed <= cursor:
            return None
        url = f"https://news.ycombinator.com/item?id={child_id}"
        return SignalDTO(
            uuid=uuid4(),
            source_channel=self.kind,
            raw_text=text[:4000],
            url=url,
            entity_mentions=[],
            signal_strength=self.signal_strength_default,
            observed_ts=observed,
            metadata={"parent_id": parent_id},
        )


def _parse_created(raw: Any) -> datetime:
    """Parse Algolia ``created_at`` (ISO-8601) into UTC, else ``now()``."""
    if not isinstance(raw, str):
        return datetime.now(tz=UTC)
    try:
        # Algolia emits ``2024-03-01T12:34:56.000Z``.
        cleaned = raw.replace("Z", "+00:00")
        return datetime.fromisoformat(cleaned).astimezone(UTC)
    except ValueError:
        return datetime.now(tz=UTC)


__all__ = ("HnWhoHiringSignalAdapter",)
