"""Remote OK JSON API + We Work Remotely RSS source adapters.

Both sources are remote-first public feeds — no auth, no scraping.
Location filtering happens downstream (LLM prefilter / scorer geo
modifiers); these adapters hard-code ``work_type = "remote"``.

Every request carries the honest ``HireEx/<version>`` User-Agent from
:func:`core.utils.user_agent.user_agent` (plus the operator contact when
``HIREEX_HTTP__CONTACT`` is set).
"""

from __future__ import annotations

import asyncio
import logging
from typing import ClassVar

import feedparser
import httpx

from core.db.models import JobListing
from core.sources.base import SourceAdapter
from core.sources.registry import register_source
from core.sources.remote_rss.parsers import parse_remoteok_item, parse_wwr_item
from core.utils.user_agent import user_agent

log = logging.getLogger(__name__)

_TIMEOUT = httpx.Timeout(20.0, connect=5.0)

_REMOTEOK_URL = "https://remoteok.com/remote-jobs.json"

_WWR_CATEGORIES: tuple[str, ...] = (
    "remote-programming-jobs",
    "remote-devops-sysadmin-jobs",
    "remote-full-stack-programming-jobs",
    "remote-back-end-programming-jobs",
    "remote-front-end-programming-jobs",
)
_WWR_FEED_TMPL = "https://weworkremotely.com/categories/{cat}.rss"


@register_source
class RemoteOKAdapter(SourceAdapter):
    """Adapter for the Remote OK public JSON API.

    Attribution: Remote OK's API terms ask every consumer to credit
    Remote OK as the source and link back to it. This adapter keeps the
    credit visible by (a) labelling the source "Remote OK" wherever the
    source catalog is shown and (b) storing each job's own remoteok.com
    page URL (the API's ``url`` field) as ``job_posting_url``, so every
    listing links back to Remote OK rather than straight to the employer.
    Operators who change how jobs are displayed must keep both.
    """

    source_name: ClassVar[str] = "remoteok"
    display_label: ClassVar[str] = "Remote OK"
    requires_auth: ClassVar[bool] = False

    def __init__(self) -> None:
        self._client: httpx.AsyncClient | None = None

    async def initialize(self) -> None:
        """Open a shared ``httpx.AsyncClient`` for the session.

        ``follow_redirects=True`` because RemoteOK currently 301s the
        legacy ``/remote-jobs.json`` path to ``/api`` — the redirect
        target is the same JSON payload.
        """
        self._client = httpx.AsyncClient(
            timeout=_TIMEOUT,
            follow_redirects=True,
            headers={"User-Agent": user_agent(), "Accept": "application/json"},
        )

    async def teardown(self) -> None:
        """Close the underlying HTTP client."""
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def search_jobs(
        self,
        query: str,
        location: str | None = None,
        limit: int = 50,
    ) -> list[dict]:
        """Fetch the RemoteOK feed and filter by case-insensitive match.

        Args:
            query: Substring matched against ``position`` or joined
                ``tags``. Empty string matches everything.
            location: Ignored (RemoteOK is remote-only).
            limit: Maximum rows returned.
        """
        if self._client is None:
            # Allow callers that forgot initialize() — open on demand.
            await self.initialize()
        assert self._client is not None

        resp = await self._client.get(_REMOTEOK_URL)
        resp.raise_for_status()
        items = resp.json()
        # First element is the API's legal boilerplate — skip any row
        # without an ``id`` field.
        items = [it for it in items if isinstance(it, dict) and it.get("id")]

        needle = (query or "").lower().strip()
        matched: list[dict] = []
        for row in items:
            title = (row.get("position") or "").lower()
            tags_joined = " ".join(row.get("tags") or []).lower()
            if needle and needle not in title and needle not in tags_joined:
                continue
            matched.append(parse_remoteok_item(row))
            if len(matched) >= limit:
                break
        return matched

    async def get_job_details(self, job_id: str) -> dict:
        """No-op: ``search_jobs`` already returns full rows."""
        return {}

    def parse_job_listing(self, raw_data: dict) -> JobListing:
        """Wrap the canonical dict in a ``JobListing`` instance."""
        return JobListing(**raw_data)


@register_source
class WWRAdapter(SourceAdapter):
    """Adapter for WeWorkRemotely's per-category RSS feeds."""

    source_name: ClassVar[str] = "wwr"
    display_label: ClassVar[str] = "We Work Remotely"
    requires_auth: ClassVar[bool] = False

    def __init__(self) -> None:
        self._client: httpx.AsyncClient | None = None

    async def initialize(self) -> None:
        """Open a shared ``httpx.AsyncClient`` for the session."""
        self._client = httpx.AsyncClient(
            timeout=_TIMEOUT,
            follow_redirects=True,
            headers={"User-Agent": user_agent()},
        )

    async def teardown(self) -> None:
        """Close the underlying HTTP client."""
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def search_jobs(
        self,
        query: str,
        location: str | None = None,
        limit: int = 50,
    ) -> list[dict]:
        """Fetch each WWR category RSS and filter by title substring.

        ``feedparser.parse`` is sync and CPU-bound, so it runs in a
        worker thread to avoid blocking the event loop.
        """
        if self._client is None:
            await self.initialize()
        assert self._client is not None

        needle = (query or "").lower().strip()
        matched: list[dict] = []
        for cat in _WWR_CATEGORIES:
            try:
                resp = await self._client.get(_WWR_FEED_TMPL.format(cat=cat))
            except httpx.HTTPError as exc:
                log.debug("wwr: fetch %s failed: %s", cat, exc)
                continue
            if resp.status_code >= 400:
                log.debug("wwr: %s returned HTTP %s", cat, resp.status_code)
                continue
            feed = await asyncio.to_thread(feedparser.parse, resp.text)
            for entry in feed.entries or []:
                title = (entry.get("title") or "").lower()
                if needle and needle not in title:
                    continue
                matched.append(parse_wwr_item(entry))
                if len(matched) >= limit:
                    break
            if len(matched) >= limit:
                break
        return matched

    async def get_job_details(self, job_id: str) -> dict:
        """No-op: RSS entries ship full descriptions inline."""
        return {}

    def parse_job_listing(self, raw_data: dict) -> JobListing:
        """Wrap the canonical dict in a ``JobListing`` instance."""
        return JobListing(**raw_data)
