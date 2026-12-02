"""YC-batch signal adapter (§4.1 — strength 0.95).

YC ships the ``/companies`` directory as a client-side SPA backed by a
public Algolia index (``YCCompany_production``). The previous revision
scraped server-rendered HTML and silently collected zero anchors
because the React bundle hydrates the list after page load.

This revision calls Algolia directly: one POST per batch label, up to
``_PAGE_SIZE`` hits per page. Each hit becomes one
:class:`core.agents.schemas.SignalDTO` with ``source_channel='yc_batch'``.
``entity_mentions`` carries the company's ``domain`` (parsed from the
hit's ``website``) so the A-10 resolver's structured-lane (step 3)
honours the canonical pairing instead of falling back to LLM.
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
    http_post,
)
from core.agents.adapters.registry import register_signal_source
from core.agents.metrics import agent_signals_consumed_total
from core.agents.schemas import SignalDTO

if TYPE_CHECKING:
    from core.agents.state import GraphState

log = structlog.get_logger(__name__)

_TIMEOUT = httpx.Timeout(15.0, connect=5.0)
_DIRECTORY_URL = "https://www.ycombinator.com/companies"

# Algolia endpoint for the YC company directory. The ``app`` + public
# search ``key`` are baked into every page of ycombinator.com (the
# bootstrap snippet embeds them under ``window.AlgoliaOpts``); they are
# not secrets.
_ALGOLIA_APP = "45BWZJ1SGC"
_ALGOLIA_KEY = (
    "NzllNTY5MzJiZGM2OTY2ZTQwMDEzOTNhYWZiZGRjODlhYzVkNjBmOGRjNzJiMWM4"
    "ZTU0ZDlhYTZjOTJiMjlhMWFuYWx5dGljc1RhZ3M9eWNkYyZyZXN0cmljdEluZGlj"
    "ZXM9WUNDb21wYW55X3Byb2R1Y3Rpb24lMkNZQ0NvbXBhbnlfQnlfTGF1bmNoX0Rh"
    "dGVfcHJvZHVjdGlvbiZ0YWdGaWx0ZXJzPSU1QiUyMnljZGNfcHVibGljJTIyJTVE"
)
_ALGOLIA_INDEX = "YCCompany_production"
_ALGOLIA_URL = f"https://{_ALGOLIA_APP.lower()}-dsn.algolia.net/1/indexes/*/queries"
_PAGE_SIZE = 50

# Batch-code → Algolia facet label. YC stores labels like
# "Winter 2026" / "Summer 2025" / "Fall 2025" / "Spring 2025" — not the
# short "W26"/"S25" codes the old URL-query form accepted. Operators can
# still configure the adapter with the short code; we expand it.
_BATCH_CODE_RE = re.compile(
    r"^\s*([WSwsFfSsP])\s*(?:20)?(\d{2})\s*$",
)
_SEASON_MAP = {
    "w": "Winter",
    "s": "Summer",  # default "S" → Summer (the historical cohort)
    "f": "Fall",
    "p": "Spring",
}


def _expand_batch(code: str) -> str:
    """Return the Algolia facet label for ``code`` (e.g. ``W25`` → ``Winter 2025``).

    Labels already in long form (``Winter 2026``) pass through. Two-digit
    years are pinned to the 2000s — YC does not have W19xx cohorts in the
    public index.
    """
    code = code.strip()
    m = _BATCH_CODE_RE.match(code)
    if not m:
        return code  # Already a full label such as "Winter 2026".
    season_char, year_suffix = m.group(1).lower(), m.group(2)
    season = _SEASON_MAP.get(season_char, "Summer")
    return f"{season} 20{year_suffix}"


@register_signal_source
class YcBatchSignalAdapter:
    """YC batch announcement adapter (blueprint §4.1, strength 0.95)."""

    kind: ClassVar[str] = "yc_batch"
    poll_freq_seconds: ClassVar[int] = 7 * 86_400
    signal_strength_default: ClassVar[float] = 0.95
    enabled: ClassVar[bool] = True

    def __init__(self, *, batch: str = "W25") -> None:
        """Bind the adapter to ``batch`` (defaults to the latest cohort)."""
        self._batch = batch

    async def fetch(self, state: GraphState) -> list[SignalDTO]:
        """Fetch newly-announced YC companies posted after the cursor."""
        cursor = await state.get_last_fired_ts(self.kind)
        facet_label = _expand_batch(self._batch)
        now = datetime.now(tz=UTC)
        if cursor is not None and cursor > now:
            return []

        async with httpx.AsyncClient(
            timeout=_TIMEOUT,
            headers=default_headers(
                {
                    "Accept": "application/json",
                    "Content-Type": "application/json",
                    "X-Algolia-Api-Key": _ALGOLIA_KEY,
                    "X-Algolia-Application-Id": _ALGOLIA_APP,
                },
            ),
            follow_redirects=True,
        ) as client:
            hits = await self._query_algolia(client, state, facet_label)

        if not hits:
            return []

        out: list[SignalDTO] = []
        for hit in hits:
            signal = self._hit_to_signal(hit, facet_label, now)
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

    async def _query_algolia(
        self,
        client: httpx.AsyncClient,
        state: GraphState,
        facet_label: str,
    ) -> list[dict[str, Any]]:
        """POST one multi-queries payload to Algolia; return hits list."""
        host = urlparse(_ALGOLIA_URL).netloc or "algolia.net"
        # ``facetFilters`` is JSON-inside-querystring; Algolia requires
        # URL-encoded JSON in the ``params`` value.
        params = (
            f"facetFilters=%5B%22batch%3A{facet_label.replace(' ', '%20')}%22%5D"
            f"&hitsPerPage={_PAGE_SIZE}&page=0&query="
        )
        body = {
            "requests": [
                {"indexName": _ALGOLIA_INDEX, "params": params},
            ],
        }
        resp = await http_post(
            client,
            _ALGOLIA_URL,
            state=state,
            host=host,
            json=body,
        )
        if resp is None or resp.status_code >= 400:
            status = resp.status_code if resp is not None else 0
            await audit_fetch_failure(
                state,
                channel=self.kind,
                status=status,
                url=_ALGOLIA_URL,
            )
            log.warning(
                "agent.signal.yc_batch.fetch_failed",
                status=status,
                batch=facet_label,
            )
            return []
        try:
            payload = resp.json()
        except ValueError:
            return []
        results = payload.get("results") or []
        if not results:
            return []
        hits = results[0].get("hits") or []
        return [h for h in hits if isinstance(h, dict)]

    def _hit_to_signal(
        self,
        hit: dict[str, Any],
        facet_label: str,
        now: datetime,
    ) -> SignalDTO | None:
        """Turn one Algolia company hit into a :class:`SignalDTO`."""
        name = str(hit.get("name") or "").strip()
        slug = str(hit.get("slug") or "").strip()
        if not name or not slug:
            return None
        website = str(hit.get("website") or "").strip()
        one_liner = str(hit.get("one_liner") or "").strip()
        url = f"{_DIRECTORY_URL}/{slug}"
        raw_text = f"YC {facet_label}: {name}"
        if one_liner:
            raw_text = f"{raw_text} — {one_liner}"
        domain = _domain_of(website)
        entity: dict[str, Any] = {"kind": "company", "name": name}
        if domain:
            entity["domain"] = domain
        return SignalDTO(
            uuid=uuid4(),
            source_channel=self.kind,
            raw_text=raw_text[:4000],
            url=url,
            entity_mentions=[entity],
            signal_strength=self.signal_strength_default,
            observed_ts=now,
            metadata={
                "batch": facet_label,
                "slug": slug,
                "is_hiring": bool(hit.get("isHiring")),
                "website": website or None,
            },
        )


def _domain_of(url: str) -> str | None:
    """Lowercase host from ``url``; returns ``None`` for empty/invalid input."""
    if not url:
        return None
    parsed = urlparse(url if "://" in url else f"https://{url}")
    host = (parsed.hostname or "").lower().strip().lstrip(".")
    if not host or "." not in host:
        return None
    return host.removeprefix("www.")


__all__ = ("YcBatchSignalAdapter",)
