"""Remote OK JSON API source adapter.

A remote-first public feed — no auth, no scraping. Location filtering
happens downstream (LLM prefilter / scorer geo modifiers); the adapter
hard-codes ``work_type = "remote"``. A 403 or 429 marks the source
unavailable for the run (:class:`core.sources.base.SourceUnavailable`).

Every request carries the honest ``HireEx/<version>`` User-Agent from
:func:`core.utils.user_agent.user_agent` (plus the operator contact when
``HIREEX_HTTP__CONTACT`` is set).
"""

from __future__ import annotations

import logging
from typing import ClassVar

import httpx
from core.db.models import JobListing
from core.sources.base import SourceAdapter, raise_if_refused
from core.sources.registry import register_source
from core.sources.remote_rss.parsers import parse_remoteok_item
from core.sources.robots import ensure_allowed
from core.utils.user_agent import user_agent

from domain.sources.removed import removal_list

log = logging.getLogger(__name__)

_TIMEOUT = httpx.Timeout(20.0, connect=5.0)

_REMOTEOK_URL = "https://remoteok.com/remote-jobs.json"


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
        if removal_list().feed(self.source_name):
            return []
        if self._client is None:
            # Allow callers that forgot initialize() — open on demand.
            await self.initialize()
        assert self._client is not None

        await ensure_allowed(self._client, _REMOTEOK_URL, self.source_name)
        resp = await self._client.get(_REMOTEOK_URL)
        raise_if_refused(resp, self.source_name)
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
            posting = parse_remoteok_item(row)
            if posting is None:
                continue
            matched.append(posting)
            if len(matched) >= limit:
                break
        return matched

    async def get_job_details(self, job_id: str) -> dict:
        """No-op: ``search_jobs`` already returns full rows."""
        return {}

    def parse_job_listing(self, raw_data: dict) -> JobListing:
        """Wrap the canonical dict in a ``JobListing`` instance."""
        return JobListing(**raw_data)
