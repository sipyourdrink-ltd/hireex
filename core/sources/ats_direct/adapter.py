"""ATS-direct source adapters.

One class per supported ATS — Greenhouse, Lever, Ashby, Workable. Each
adapter reads the curated board-slug list from
``config/ats_companies.toml`` (see ``companies.py``) and fans out one
public HTTP GET per company per ingest cycle. No auth, no browser.

Design:
- ``__init__`` is cheap: no network, no client. Keeps the registry
  decorator free to instantiate for name extraction.
- ``initialize`` loads slugs and opens a shared ``httpx.AsyncClient``.
- ``search_jobs`` walks the slug list, applies a case-insensitive
  substring filter on job title against ``query``, and caps at
  ``limit``. Per-slug HTTP errors are logged and skipped so one bad
  slug doesn't break the cycle.
- ``teardown`` closes the client.
"""

from __future__ import annotations

import asyncio
import logging
import random
from typing import ClassVar

import httpx

from core.db.models import JobListing
from core.sources.ats_direct.companies import load_companies_with_seed
from core.sources.ats_direct.parsers import (
    parse_ashby_job,
    parse_greenhouse_job,
    parse_lever_job,
    parse_workable_job,
)
from core.sources.base import SourceAdapter
from core.sources.registry import register_source

log = logging.getLogger(__name__)

_USER_AGENT = "HireEx/1.0 (+https://hireex.ai)"
_TIMEOUT = httpx.Timeout(20.0, connect=5.0)
_PER_SLUG_DELAY = 1.0  # Base sleep between slug fetches (seconds).
_JITTER = 0.5  # +/- uniform jitter so we don't phase-lock on an ATS.


async def _polite_sleep() -> None:
    """Sleep ``_PER_SLUG_DELAY`` +/- ``_JITTER`` seconds."""
    await asyncio.sleep(max(0.0, _PER_SLUG_DELAY + random.uniform(-_JITTER, _JITTER)))


class _ATSBase(SourceAdapter):
    """Shared config + async HTTP client wiring.

    Subclasses override ``source_name``, ``ats_key``, ``display_label``
    and the per-endpoint search logic.
    """

    source_name: ClassVar[str] = ""
    ats_key: ClassVar[str] = ""
    requires_auth: ClassVar[bool] = False
    display_label: ClassVar[str] = ""

    def __init__(self) -> None:
        self._slugs: list[str] = []
        self._client: httpx.AsyncClient | None = None

    async def initialize(self) -> None:
        """Load slug list (TOML ∪ companies_seed) and open httpx client.

        MT-541: previously read TOML only — fresh installs without
        ``config/ats_companies.toml`` got an empty slug list and the
        7,950 ``companies_seed`` rows were dead weight. We now fold in
        DB seed slugs; TOML still wins on collision so per-deploy
        overrides remain authoritative.
        """
        self._slugs = await load_companies_with_seed(self.ats_key)
        self._client = httpx.AsyncClient(
            timeout=_TIMEOUT,
            headers={
                "User-Agent": _USER_AGENT,
                "Accept": "application/json",
            },
        )
        log.info(
            "ats_direct[%s] initialized with %d slug(s)",
            self.source_name,
            len(self._slugs),
        )

    async def teardown(self) -> None:
        """Close the underlying httpx client."""
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def get_job_details(self, job_id: str) -> dict:
        """Listings already embed full JD; detail endpoint is unused."""
        return {}

    def parse_job_listing(self, raw_data: dict) -> JobListing:
        """Canonical dicts map 1:1 onto ``JobListing`` fields."""
        return JobListing(**raw_data)


@register_source
class GreenhouseAdapter(_ATSBase):
    """Greenhouse boards-api adapter.

    Endpoint: ``GET /v1/boards/{slug}/jobs?content=true``. Returns a
    top-level ``{"jobs": [...]}`` envelope with HTML-embedded
    descriptions.
    """

    source_name: ClassVar[str] = "greenhouse"
    ats_key: ClassVar[str] = "greenhouse"
    display_label: ClassVar[str] = "Greenhouse ATS"

    async def search_jobs(
        self,
        query: str,
        location: str | None = None,
        limit: int = 50,
    ) -> list[dict]:
        assert self._client is not None, "initialize() not called"
        out: list[dict] = []
        q = (query or "").lower()
        for slug in self._slugs:
            url = f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs"
            try:
                r = await self._client.get(url, params={"content": "true"})
                r.raise_for_status()
            except httpx.HTTPError as exc:
                log.warning("greenhouse %s failed: %s", slug, exc)
                await _polite_sleep()
                continue
            for raw in r.json().get("jobs") or []:
                title = (raw.get("title") or "").lower()
                if q and q not in title:
                    continue
                out.append(parse_greenhouse_job(raw, company_slug=slug))
                if len(out) >= limit:
                    break
            if len(out) >= limit:
                break
            await _polite_sleep()
        return out


@register_source
class LeverAdapter(_ATSBase):
    """Lever public-postings adapter.

    Endpoint: ``GET /v0/postings/{slug}?mode=json``. Returns a bare
    JSON array of posting objects.
    """

    source_name: ClassVar[str] = "lever"
    ats_key: ClassVar[str] = "lever"
    display_label: ClassVar[str] = "Lever ATS"

    async def search_jobs(
        self,
        query: str,
        location: str | None = None,
        limit: int = 50,
    ) -> list[dict]:
        assert self._client is not None, "initialize() not called"
        out: list[dict] = []
        q = (query or "").lower()
        for slug in self._slugs:
            url = f"https://api.lever.co/v0/postings/{slug}"
            try:
                r = await self._client.get(url, params={"mode": "json"})
                r.raise_for_status()
            except httpx.HTTPError as exc:
                log.warning("lever %s failed: %s", slug, exc)
                await _polite_sleep()
                continue
            payload = r.json()
            items = payload if isinstance(payload, list) else []
            for raw in items:
                title = (raw.get("text") or "").lower()
                if q and q not in title:
                    continue
                out.append(parse_lever_job(raw, company_slug=slug))
                if len(out) >= limit:
                    break
            if len(out) >= limit:
                break
            await _polite_sleep()
        return out


@register_source
class AshbyAdapter(_ATSBase):
    """Ashby posting-api adapter.

    Endpoint: ``GET /posting-api/job-board/{slug}?includeCompensation=true``.
    Returns ``{"jobBoard": {...}, "jobs": [...]}``.
    """

    source_name: ClassVar[str] = "ashby"
    ats_key: ClassVar[str] = "ashby"
    display_label: ClassVar[str] = "Ashby ATS"

    async def search_jobs(
        self,
        query: str,
        location: str | None = None,
        limit: int = 50,
    ) -> list[dict]:
        assert self._client is not None, "initialize() not called"
        out: list[dict] = []
        q = (query or "").lower()
        for slug in self._slugs:
            url = f"https://api.ashbyhq.com/posting-api/job-board/{slug}"
            try:
                r = await self._client.get(
                    url,
                    params={"includeCompensation": "true"},
                )
                r.raise_for_status()
            except httpx.HTTPError as exc:
                log.warning("ashby %s failed: %s", slug, exc)
                await _polite_sleep()
                continue
            for raw in r.json().get("jobs") or []:
                title = (raw.get("title") or "").lower()
                if q and q not in title:
                    continue
                out.append(parse_ashby_job(raw, company_slug=slug))
                if len(out) >= limit:
                    break
            if len(out) >= limit:
                break
            await _polite_sleep()
        return out


@register_source
class WorkableAdapter(_ATSBase):
    """Workable widget adapter (listing-only).

    Endpoint: ``GET apply.workable.com/api/v1/widget/accounts/{slug}``.
    The widget API is undocumented; we use the single listing call and
    synthesize a canonical job URL from the returned shortcode. Skips
    the per-posting detail endpoint to keep the cycle under budget.
    """

    source_name: ClassVar[str] = "workable"
    ats_key: ClassVar[str] = "workable"
    display_label: ClassVar[str] = "Workable ATS"

    async def search_jobs(
        self,
        query: str,
        location: str | None = None,
        limit: int = 50,
    ) -> list[dict]:
        assert self._client is not None, "initialize() not called"
        out: list[dict] = []
        q = (query or "").lower()
        for slug in self._slugs:
            url = f"https://apply.workable.com/api/v1/widget/accounts/{slug}"
            try:
                r = await self._client.get(url)
                r.raise_for_status()
            except httpx.HTTPError as exc:
                log.warning("workable %s failed: %s", slug, exc)
                await _polite_sleep()
                continue
            payload = r.json()
            # The widget API has shipped both a flat ``jobs`` list and
            # a paginated ``{"jobs": [...]}`` envelope across versions;
            # handle either.
            if isinstance(payload, list):
                items = payload
            elif isinstance(payload, dict):
                items = payload.get("jobs") or payload.get("results") or []
            else:
                items = []
            for raw in items:
                title = (raw.get("title") or raw.get("full_title") or "").lower()
                if q and q not in title:
                    continue
                out.append(parse_workable_job(raw, company_slug=slug))
                if len(out) >= limit:
                    break
            if len(out) >= limit:
                break
            await _polite_sleep()
        return out
