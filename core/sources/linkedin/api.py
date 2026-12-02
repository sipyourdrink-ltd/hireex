"""
LinkedIn job source adapter (guest endpoint).

The authenticated Voyager API (``/voyager/api/voyagerJobsDashJobCards``) silently
ignores ``geoUrn`` / ``geoId`` / ``locationFallback`` / ``remote[]`` for sessions
LinkedIn has country-locked. Every query comes back as jobs from the locked
region regardless of filter.

This adapter therefore talks to the unauthenticated guest endpoints:

- ``/jobs-guest/jobs/api/seeMoreJobPostings/search`` — HTML card list, honours
  ``geoId`` / ``f_WT`` / ``f_TPR`` / ``f_AL`` / ``f_E`` correctly.
- ``/jobs-guest/jobs/api/jobPosting/<id>`` — HTML job detail with the full JD
  inside ``.show-more-less-html__markup``.

No cookies, no login, no Playwright. We reshape the guest output into the
Voyager-flavoured dict that ``parse_job_listing`` expects so nothing downstream
changes.
"""

from __future__ import annotations

import asyncio
import contextlib
from datetime import UTC, datetime
import logging
import random
import re
from typing import Any, Literal
from urllib.parse import urlparse

from bs4 import BeautifulSoup
import httpx

from core.cache.redis_helper import cache as redis_cache
from core.db.models import JobListing, WorkType
from core.sources.base import SourceAdapter

logger = logging.getLogger(__name__)


# Country/region → LinkedIn ``geoUrn`` numeric code. Kept in sync with
# ``flows/ingest.py::LOCATION_TO_GEO_ID``. Duplicated here so the adapter can
# resolve a bare country string without round-tripping through the flow.
LOCATION_TO_GEO_ID: dict[str, int] = {
    "Remote": 92000000,
    "Worldwide": 92000000,
    "Global": 92000000,
    "European Union": 90009551,
    "EU": 90009551,
    "Europe, Middle East and Africa": 91000000,
    "EMEA": 91000000,
    "United Kingdom": 101165590,
    "UK": 101165590,
    "Germany": 101282230,
    "Netherlands": 102890719,
    "France": 105015875,
    "Spain": 105646813,
    "United States": 103644278,
    "USA": 103644278,
    "US": 103644278,
}


# Rotating pool of desktop user-agents. Enough variety to look plausible;
# doesn't need to be huge.
_USER_AGENTS: list[str] = [
    # Chrome 120-128 on macOS / Windows / Linux
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
    # Firefox
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14.4; rv:127.0) "
    "Gecko/20100101 Firefox/127.0",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:125.0) Gecko/20100101 Firefox/125.0",
    # Safari
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/17.4 Safari/605.1.15",
    # Edge
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36 Edg/124.0.0.0",
]


_GUEST_SEARCH_URL = (
    "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"
)
_GUEST_DETAIL_URL = "https://www.linkedin.com/jobs-guest/jobs/api/jobPosting"
_PAGE_SIZE = 25


class LinkedInAdapter(SourceAdapter):
    """LinkedIn job source adapter (guest endpoint only)."""

    def __init__(
        self,
        credentials: dict[str, str],
        *,
        rate_limit_qps: float | None = None,
    ) -> None:
        """Initialize the adapter.

        Args:
            credentials: Ignored. Kept for signature compat with the old
                Voyager-backed adapter. The guest endpoint needs no auth.
            rate_limit_qps: Optional max QPS cap (e.g. ``1.0`` → 1 req/sec).
                Defaults to ``1.0`` which matches LinkedIn's rough tolerance
                for unauthenticated scraping.
        """
        self.credentials = credentials
        self._initialized = False
        # Default to 1 req/sec — guest endpoint is more tolerant than Voyager
        # but still rate-limited. Caller can override.
        self._rate_limit_qps = rate_limit_qps if rate_limit_qps is not None else 1.0
        self._last_call_ts: float | None = None
        # Reused across calls; created lazily in initialize().
        self._http: httpx.AsyncClient | None = None
        # Serialize detail fetches — the ingest flow fires many concurrent
        # `get_job_details` calls which overrun the QPS cap and draw 429s.
        # A single-slot semaphore forces one-at-a-time detail fetches
        # while search list calls stay free.
        self._detail_sem: asyncio.Semaphore | None = None

    @property
    def source_name(self) -> str:
        return "linkedin"

    async def initialize(self) -> None:
        """No-op initializer for the guest endpoint.

        Creates a single reusable :class:`httpx.AsyncClient`. No cookies, no
        login, no Playwright.
        """
        if self._initialized:
            return
        self._http = httpx.AsyncClient(
            timeout=httpx.Timeout(15.0, connect=8.0),
            follow_redirects=True,
            headers={
                "Accept": (
                    "text/html,application/xhtml+xml,application/xml;q=0.9,"
                    "image/avif,image/webp,*/*;q=0.8"
                ),
                "Accept-Language": "en-US,en;q=0.9",
            },
        )
        self._detail_sem = asyncio.Semaphore(1)
        self._initialized = True
        logger.info("LinkedIn adapter initialized (using guest endpoint)")

    async def aclose(self) -> None:
        """Close the underlying HTTP client if present."""
        if self._http is not None:
            with contextlib.suppress(Exception):
                await self._http.aclose()
            self._http = None

    # ------------------------------------------------------------------
    # Rate limiting / retry helpers
    # ------------------------------------------------------------------
    async def _maybe_rate_limit(self) -> None:
        """Respect a simple per-adapter QPS cap if configured."""
        if not self._rate_limit_qps or self._rate_limit_qps <= 0:
            return
        now = asyncio.get_event_loop().time()
        min_interval = 1.0 / float(self._rate_limit_qps)
        if self._last_call_ts is not None:
            elapsed = now - self._last_call_ts
            if elapsed < min_interval:
                await asyncio.sleep(min_interval - elapsed)
        self._last_call_ts = asyncio.get_event_loop().time()

    def _is_rate_limited_error(self, err: Exception) -> bool:
        """Best-effort detection of rate-limit / throttle errors."""
        msg = str(err).lower()
        patterns = [
            "429",
            "too many requests",
            "rate limit",
            "throttl",
            "captcha",
            "challenge",
        ]
        return any(p in msg for p in patterns)

    @staticmethod
    def _parse_retry_after(value: str | None) -> float | None:
        """Parse RFC 7231 ``Retry-After``: delta-seconds or HTTP-date.

        Returns the seconds to wait, or ``None`` when the header is
        missing / malformed. Negative or zero deltas are treated as
        absent so callers fall back to exp-backoff.
        """
        if not value:
            return None
        v = value.strip()
        try:
            seconds = float(v)
            return seconds if seconds > 0 else None
        except ValueError:
            pass
        # HTTP-date branch (rare in practice for LinkedIn).
        try:
            from email.utils import parsedate_to_datetime

            dt = parsedate_to_datetime(v)
        except (TypeError, ValueError):
            return None
        if dt is None:
            return None
        from datetime import datetime

        now = datetime.now(UTC)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        delta = (dt - now).total_seconds()
        return delta if delta > 0 else None

    async def _fetch_with_retry(
        self,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        op: str,
        attempts: int = 3,
        base_delay: float = 0.8,
        max_delay: float = 5.0,
        max_retry_after: float = 600.0,
    ) -> httpx.Response | None:
        """GET ``url`` with retry-aware backoff on 429/5xx.

        MT-542: honour the ``Retry-After`` header on 429 responses.
        LinkedIn emits 30-300 s budgets there; the legacy code used
        a 0.8-5.0 s exp-backoff that rebooted the IP into a challenge
        loop. We now sleep ``max(exp_backoff, Retry-After)`` capped at
        ``max_retry_after`` so a malicious or buggy header cannot wedge
        the worker indefinitely.

        Returns the successful response, or ``None`` if every attempt failed.
        """
        assert self._http is not None, "initialize() must be called first"
        last_err: Exception | None = None
        for attempt in range(1, attempts + 1):
            retry_after_hint: float | None = None
            try:
                await self._maybe_rate_limit()
                headers = {"User-Agent": random.choice(_USER_AGENTS)}
                resp = await self._http.get(url, params=params, headers=headers)
                if resp.status_code == 429:
                    retry_after_hint = self._parse_retry_after(
                        resp.headers.get("Retry-After"),
                    )
                    raise httpx.HTTPStatusError(
                        "429 Too Many Requests",
                        request=resp.request,
                        response=resp,
                    )
                if resp.status_code >= 500:
                    raise httpx.HTTPStatusError(
                        f"{resp.status_code} server error",
                        request=resp.request,
                        response=resp,
                    )
                return resp
            except httpx.HTTPStatusError as e:
                last_err = e
                # Pull Retry-After even if the inner branch above already
                # set ``retry_after_hint`` — keeps non-429 5xx flows safe
                # when an upstream proxy injects the header anyway.
                if retry_after_hint is None and e.response is not None:
                    retry_after_hint = self._parse_retry_after(
                        e.response.headers.get("Retry-After"),
                    )
                if attempt >= attempts:
                    logger.exception(f"{op}: giving up after {attempt} attempt(s): {e}")
                    return None
                base = min(max_delay, base_delay * (2 ** (attempt - 1)))
                jitter = random.uniform(0.3, 0.9)
                # Honour Retry-After when present; cap so a bad header
                # cannot freeze the worker for hours.
                retry_after = (
                    min(retry_after_hint, max_retry_after)
                    if retry_after_hint is not None
                    else 0.0
                )
                sleep_for = max(base + jitter, retry_after)
                logger.warning(
                    "%s: %s, retry in %.2fs (attempt %d/%d, retry_after=%s)",
                    op,
                    e,
                    sleep_for,
                    attempt,
                    attempts,
                    f"{retry_after_hint:.1f}" if retry_after_hint else "n/a",
                )
                await asyncio.sleep(sleep_for)
            except Exception as e:
                last_err = e
                retryable = self._is_rate_limited_error(e) or isinstance(
                    e, (httpx.TimeoutException, httpx.TransportError)
                )
                if not retryable or attempt >= attempts:
                    logger.exception(f"{op}: giving up after {attempt} attempt(s): {e}")
                    return None
                delay = min(max_delay, base_delay * (2 ** (attempt - 1)))
                jitter = random.uniform(0.3, 0.9)
                sleep_for = delay + jitter
                logger.warning(
                    f"{op}: transient error '{e}', retrying in {sleep_for:.2f}s "
                    f"(attempt {attempt}/{attempts})",
                )
                await asyncio.sleep(sleep_for)
        if last_err is not None:
            logger.error(f"{op}: final error: {last_err}")
        return None

    # ------------------------------------------------------------------
    # Guest search
    # ------------------------------------------------------------------
    @staticmethod
    def _parse_job_url_id(url: str) -> str | None:
        """Extract the numeric job id from a ``/jobs/view/<slug>-<id>?...`` URL.

        LinkedIn formats the slug as ``<title>-at-<company>-<id>`` so we pull
        the trailing integer after the final hyphen of the path segment.
        """
        if not url:
            return None
        try:
            path = urlparse(url).path
        except Exception:
            return None
        # e.g. /jobs/view/ai-developer-at-vida-bank-4399511777
        m = re.search(r"/jobs/view/(?:[^/]*-)?(\d+)", path)
        if m:
            return m.group(1)
        # Fallback: last path segment purely numeric
        seg = path.rstrip("/").rsplit("/", 1)[-1]
        return seg if seg.isdigit() else None

    @staticmethod
    def _parse_applicants(text: str | None) -> int | None:
        if not text:
            return None
        m = re.search(r"(\d[\d,]*)", text)
        if not m:
            return None
        try:
            return int(m.group(1).replace(",", ""))
        except ValueError:
            return None

    def _parse_cards(self, html: str) -> list[dict[str, Any]]:
        """Parse a guest search HTML response into card dicts.

        Returns cards already reshaped into the Voyager-flavoured dict that
        :meth:`parse_job_listing` downstream consumes.
        """
        soup = BeautifulSoup(html, "lxml")
        cards = soup.find_all("div", class_=lambda c: bool(c) and "base-card" in c)
        out: list[dict[str, Any]] = []
        for card in cards:
            entity_urn = card.get("data-entity-urn") or ""
            job_id: str | None = None
            if entity_urn.startswith("urn:li:jobPosting:"):
                job_id = entity_urn.rsplit(":", 1)[-1]

            # Title — either base-search-card__title or job-search-card__title.
            title_el = card.find(
                ["h3"],
                class_=lambda c: bool(c) and "base-search-card__title" in c,
            ) or card.find(
                ["h3"],
                class_=lambda c: bool(c) and "job-search-card__title" in c,
            )
            title = title_el.get_text(" ", strip=True) if title_el else ""

            # Company (anchor inside h4.base-search-card__subtitle).
            company = ""
            subtitle = card.find(
                ["h4"],
                class_=lambda c: bool(c) and "base-search-card__subtitle" in c,
            )
            if subtitle:
                a = subtitle.find("a")
                company = (
                    a.get_text(" ", strip=True)
                    if a
                    else subtitle.get_text(" ", strip=True)
                )

            # Location.
            loc_el = card.find(
                "span",
                class_=lambda c: bool(c) and "job-search-card__location" in c,
            )
            location = loc_el.get_text(" ", strip=True) if loc_el else ""

            # Card anchor → jobUrl.
            a_full = card.find(
                "a",
                class_=lambda c: bool(c) and "base-card__full-link" in c,
            )
            job_url = a_full.get("href") if a_full else ""
            if not job_id and job_url:
                job_id = self._parse_job_url_id(job_url)

            if not job_id:
                # Without an id the record is useless downstream.
                continue

            # Posted-at: prefer the time[datetime] attribute.
            listed_at_ms: int | None = None
            t_el = card.find("time")
            if t_el and t_el.get("datetime"):
                try:
                    dt = datetime.strptime(t_el["datetime"], "%Y-%m-%d")
                    dt = dt.replace(tzinfo=UTC)
                    listed_at_ms = int(dt.timestamp() * 1000)
                except ValueError:
                    listed_at_ms = None

            # Applicants bucket (rarely present on the card).
            applies: int | None = None
            applicants_el = card.find(
                "span",
                class_=lambda c: bool(c) and "num-applicants__caption" in c,
            )
            if applicants_el:
                applies = self._parse_applicants(
                    applicants_el.get_text(" ", strip=True),
                )

            reshaped: dict[str, Any] = {
                # Voyager-flavoured keys — parse_job_listing / dedup hashers
                # read these directly.
                "entityUrn": f"urn:li:jobPosting:{job_id}",
                "title": title,
                "companyName": company,
                "formattedLocation": location,
                "jobUrl": job_url,
                "listedAt": listed_at_ms,
                "applies": applies,
                # Description is populated later by get_job_details.
                "description": "",
            }
            out.append(reshaped)
        return out

    async def _search_jobs_guest(
        self,
        query: str,
        limit: int,
        offset: int,
        *,
        geo_id: int | None = None,
        workplace_types: list[int] | None = None,
        listed_at_seconds: int | None = None,
        experience_levels: list[int] | None = None,
        easy_apply: bool = False,
        under_10_applicants: bool = False,
    ) -> list[dict[str, Any]]:
        """Page through the guest search endpoint until ``limit`` is reached."""
        assert self._http is not None
        params_base: dict[str, Any] = {"keywords": query}
        if geo_id:
            params_base["geoId"] = str(int(geo_id))
        if workplace_types:
            params_base["f_WT"] = ",".join(str(int(w)) for w in workplace_types)
        if listed_at_seconds and listed_at_seconds > 0:
            params_base["f_TPR"] = f"r{int(listed_at_seconds)}"
        if experience_levels:
            params_base["f_E"] = ",".join(str(int(e)) for e in experience_levels)
        if easy_apply:
            params_base["f_AL"] = "true"
        if under_10_applicants:
            # Note: LinkedIn's low-applicant filter on the guest endpoint is
            # best-effort; Voyager's equivalent is `applicantCount=List(1)`.
            # We forward the URL flag; absence of an effect is silent.
            params_base["f_JIYN"] = "1"

        collected: list[dict[str, Any]] = []
        start = int(offset or 0)
        # Hard cap on pages so a noisy query can't loop forever.
        max_pages = max(1, (limit + _PAGE_SIZE - 1) // _PAGE_SIZE) + 2
        for page_idx in range(max_pages):
            if len(collected) >= limit:
                break
            params = dict(params_base)
            params["start"] = str(start)
            resp = await self._fetch_with_retry(
                _GUEST_SEARCH_URL,
                params=params,
                op=f"linkedin.guest.search[start={start}]",
                attempts=3,
                base_delay=0.8,
                max_delay=6.0,
            )
            if resp is None or resp.status_code != 200:
                status = resp.status_code if resp is not None else "none"
                logger.warning(
                    f"linkedin.guest.search: aborting page {page_idx} "
                    f"(status={status})",
                )
                break
            cards = self._parse_cards(resp.text)
            if not cards:
                logger.info(
                    f"linkedin.guest.search: no cards at start={start}; stopping",
                )
                break
            # Stamp work-type hint based on what we requested — guest cards
            # don't carry a workplace badge, and `parse_job_listing` was
            # defaulting every unknown row to ONSITE. If the caller asked for
            # `f_WT=2` alone, every returned posting is remote-by-filter;
            # mark it so the parser's `workRemoteAllowed` short-circuit fires.
            # For the mixed `[2, 3]` case we cannot per-card disambiguate —
            # leave unmarked and let the parser sit at UNKNOWN.
            wt = list(workplace_types or [])
            if wt == [2]:
                for c in cards:
                    c["workRemoteAllowed"] = True
            elif wt == [3]:
                for c in cards:
                    c["_hybridHint"] = True
            collected.extend(cards)
            start += _PAGE_SIZE
        # Trim to the requested limit — LinkedIn returns up to ~25 per page.
        return collected[:limit]

    # ------------------------------------------------------------------
    # Public adapter API
    # ------------------------------------------------------------------
    async def search_jobs(
        self,
        query: str,
        location: str | None = None,
        limit: int = 10,
        offset: int = 0,
        time_filter: Literal["day", "week", "month", "all", "early"] | None = None,
        *,
        listed_at_hours: int | None = None,
        experience_levels: list[int] | None = None,
        workplace_types: list[int] | None = None,
        easy_apply: bool = False,
        under_10_applicants: bool = False,
        geo_id: int | None = None,
    ) -> list[dict[str, Any]]:
        """Search LinkedIn jobs via the guest endpoint.

        Arguments kept identical to the old Voyager-backed implementation so
        ``flows/ingest.py`` needs zero changes. All filter kwargs map onto the
        guest URL schema (``geoId`` / ``f_WT`` / ``f_TPR`` / ``f_E`` /
        ``f_AL`` / ``f_JIYN``).
        """
        if not self._initialized:
            await self.initialize()

        # Resolve geo_id from a country-name fallback when the caller didn't
        # provide one. This is the difference between "UK" as a text hint (the
        # Voyager bug source) and a hard geoUrn filter the guest endpoint
        # honours.
        resolved_geo = int(geo_id) if geo_id else None
        if resolved_geo is None and location:
            resolved_geo = LOCATION_TO_GEO_ID.get(location.strip())

        # Map time_filter → listed_at_seconds (same semantics as before).
        listed_at_map = {
            "day": 24 * 60 * 60,
            "week": 7 * 24 * 60 * 60,
            "month": 30 * 24 * 60 * 60,
        }
        listed_at_seconds: int | None = None
        apply_early_filter = False
        if listed_at_hours is not None and listed_at_hours > 0:
            listed_at_seconds = int(listed_at_hours) * 3600
        elif time_filter == "early":
            apply_early_filter = True  # URL flag is f_EA; treat like easy_apply
        elif time_filter and time_filter in listed_at_map:
            listed_at_seconds = listed_at_map[time_filter]
        # "all" / None → leave listed_at_seconds as None

        logger.info(
            "linkedin.guest.search: keywords=%r location=%r geo_id=%s limit=%d "
            "offset=%d listed_at_hours=%s wt=%s exp=%s easy_apply=%s under10=%s",
            query,
            location,
            resolved_geo,
            limit,
            offset,
            listed_at_hours,
            workplace_types,
            experience_levels,
            easy_apply,
            under_10_applicants,
        )

        # Small jitter to desynchronise concurrent callers.
        await asyncio.sleep(random.uniform(0.2, 0.8))

        try:
            jobs = await self._search_jobs_guest(
                query=query,
                limit=limit,
                offset=offset,
                geo_id=resolved_geo,
                workplace_types=workplace_types,
                listed_at_seconds=listed_at_seconds,
                experience_levels=experience_levels,
                easy_apply=easy_apply or apply_early_filter,
                under_10_applicants=under_10_applicants,
            )
        except Exception as e:
            logger.exception(f"Error searching LinkedIn (guest) jobs: {e}")
            raise

        logger.info(
            "linkedin.guest.search: returning %d card(s) (geo_id=%s)",
            len(jobs),
            resolved_geo,
        )
        if jobs:
            logger.debug(
                f"First card: title={jobs[0].get('title')!r} "
                f"loc={jobs[0].get('formattedLocation')!r} "
                f"id={jobs[0].get('entityUrn')}",
            )
        return jobs

    # ------------------------------------------------------------------
    # Guest job detail
    # ------------------------------------------------------------------
    def _extract_description(self, html: str) -> str:
        soup = BeautifulSoup(html, "lxml")
        # Primary: show-more-less-html__markup from the jobPosting endpoint.
        markup = soup.find(
            "div",
            class_=lambda c: bool(c) and "show-more-less-html__markup" in c,
        )
        if markup is None:
            # Fallback: description__text wrapper from the public /jobs/view
            # page.
            markup = soup.find(
                "div",
                class_=lambda c: bool(c) and "description__text" in c,
            )
        if markup is None:
            return ""
        # Preserve line breaks by converting <br> and block elements to \n.
        for br in markup.find_all("br"):
            br.replace_with("\n")
        text = markup.get_text("\n", strip=True)
        # Collapse runs of blank lines.
        return re.sub(r"\n{3,}", "\n\n", text)

    async def _get_job_detail_guest(self, job_id: str) -> dict[str, Any]:
        """Fetch a single job's detail page and return a Voyager-shaped dict."""
        if not self._initialized:
            await self.initialize()

        # Serialize detail fetches through the adapter-wide semaphore so
        # concurrent ingest workers don't blow past the guest endpoint's
        # rate limit (observed 429 storms under max_concurrent=5).
        sem = self._detail_sem
        if sem is None:
            sem = asyncio.Semaphore(1)
            self._detail_sem = sem

        async with sem:
            return await self._get_job_detail_guest_locked(job_id)

    async def _get_job_detail_guest_locked(self, job_id: str) -> dict[str, Any]:
        """Inner detail fetch — must be called while holding ``_detail_sem``."""
        # Try the jobPosting endpoint first — it reliably returns the JD.
        primary_url = f"{_GUEST_DETAIL_URL}/{job_id}"
        resp = await self._fetch_with_retry(
            primary_url,
            op=f"linkedin.guest.detail[{job_id}]",
            attempts=3,
            base_delay=0.7,
            max_delay=5.0,
        )
        html = ""
        if resp is not None and resp.status_code == 200 and resp.text:
            html = resp.text
            description = self._extract_description(html)
        else:
            description = ""

        # Fallback to the public view page if the primary endpoint came back
        # empty or blocked.
        if not description:
            fallback_url = f"https://www.linkedin.com/jobs/view/{job_id}/"
            resp2 = await self._fetch_with_retry(
                fallback_url,
                op=f"linkedin.guest.detail.view[{job_id}]",
                attempts=2,
                base_delay=0.7,
                max_delay=4.0,
            )
            if resp2 is not None and resp2.status_code == 200 and resp2.text:
                html = resp2.text
                description = self._extract_description(html)

        # Only pull title/company/location from the detail page when we can
        # parse each field CLEANLY. LinkedIn's top-card uses a single
        # `topcard__flavor` class for both the company anchor and the
        # location bullet, so a permissive OR-match finds the same element
        # for both and ends up writing `OpenAI Munich, Bavaria, Germany`
        # into BOTH `companyName` and `formattedLocation`. We narrow:
        #   * company  -> only `topcard__org-name-link`
        #   * location -> only `topcard__flavor--bullet`
        # If either is missing we OMIT the key so `raw_job.update(detailed)`
        # at the call site does not stomp over the clean card values.
        title = ""
        out_extra: dict[str, Any] = {}
        company_clean = ""
        if html:
            soup = BeautifulSoup(html, "lxml")
            t = soup.find(
                class_=lambda c: (
                    bool(c) and ("top-card-layout__title" in c or "topcard__title" in c)
                ),
            )
            if t:
                title = t.get_text(" ", strip=True)

            c_el = soup.find(
                class_=lambda c: bool(c) and "topcard__org-name-link" in c,
            )
            if c_el:
                company_clean = c_el.get_text(" ", strip=True)
                if company_clean:
                    out_extra["companyName"] = company_clean

            l_el = soup.find(
                class_=lambda c: bool(c) and "topcard__flavor--bullet" in c,
            )
            if l_el:
                loc_clean = l_el.get_text(" ", strip=True)
                if loc_clean:
                    out_extra["formattedLocation"] = loc_clean

        detail: dict[str, Any] = {
            "entityUrn": f"urn:li:jobPosting:{job_id}",
            # parse_job_listing handles both str and {"text": ...} shapes.
            "description": {"text": description} if description else "",
            "jobPostingUrl": f"https://www.linkedin.com/jobs/view/{job_id}/",
        }
        if title:
            detail["title"] = title
        detail.update(out_extra)
        if company_clean:
            # Voyager-flavoured companyDetails nest so downstream code that
            # digs for the WebCompactJobPostingCompany path still works.
            detail["companyDetails"] = {
                "com.linkedin.voyager.deco.jobs.web.shared.WebCompactJobPostingCompany": {
                    "companyResolutionResult": {"name": company_clean},
                },
            }
        return detail

    async def get_job_details(self, job_id: str) -> dict[str, Any]:
        """Return a Voyager-shaped detail dict for ``job_id``.

        Falls back to Redis (24h TTL) to avoid refetching on rescrapes.
        """
        if not self._initialized:
            await self.initialize()

        # Cache layer (24h TTL for JD).
        try:
            cached = await redis_cache.get_job_details_cache(job_id)
            if cached:
                logger.debug(f"Cache hit for job details {job_id}")
                return cached
        except Exception:
            pass

        # Small jitter before each detail request.
        await asyncio.sleep(random.uniform(0.1, 0.4))

        try:
            job_details = await self._get_job_detail_guest(job_id)
        except Exception as e:
            logger.exception(f"Error getting LinkedIn guest details for {job_id}: {e}")
            raise

        if job_details:
            desc = job_details.get("description") or ""
            desc_len = (
                len(desc.get("text", "")) if isinstance(desc, dict) else len(desc)
            )
            logger.info(
                f"linkedin.guest.detail[{job_id}]: title={job_details.get('title')!r} "
                f"company={job_details.get('companyName')!r} desc_len={desc_len}",
            )

        # 24h cache per the task spec.
        with contextlib.suppress(Exception):
            await redis_cache.cache_job_details(job_id, job_details, ttl=24 * 3600)
        return job_details

    # ------------------------------------------------------------------
    # Parsing
    # ------------------------------------------------------------------
    def parse_job_listing(self, raw_data: dict[str, Any]) -> JobListing:
        """Convert a Voyager-shaped dict into a :class:`JobListing`.

        Kept compatible with the old Voyager payload since
        :meth:`_search_jobs_guest` and :meth:`_get_job_detail_guest` both
        reshape their output into the same keys.
        """
        job_id = raw_data.get("entityUrn", "").split(":")[-1]
        logger.debug(f"Parsing LinkedIn job {job_id}")

        # Work type. Priority: explicit hints from the adapter (guest search
        # stamps `workRemoteAllowed` when the `f_WT=2` filter did the
        # narrowing server-side), then Voyager's `workplaceTypesResolutionResults`,
        # then a string sniff of the posting location/description, then
        # UNKNOWN. Do NOT default to ONSITE for unknown-but-ambiguous
        # postings — that silently mislabels entire batches when the
        # upstream source omits the workplace badge (e.g. guest cards).
        work_type = WorkType.UNKNOWN
        if raw_data.get("workRemoteAllowed"):
            work_type = WorkType.REMOTE
        elif raw_data.get("_hybridHint"):
            work_type = WorkType.HYBRID
        if (
            work_type == WorkType.UNKNOWN
            and "workplaceTypesResolutionResults" in raw_data
        ):
            try:
                wp_values = list(raw_data["workplaceTypesResolutionResults"].values())
                if wp_values:
                    loc_name = wp_values[0].get("localizedName", "").lower()
                    if "remote" in loc_name:
                        work_type = WorkType.REMOTE
                    elif "hybrid" in loc_name:
                        work_type = WorkType.HYBRID
                    elif "on-site" in loc_name or "onsite" in loc_name:
                        work_type = WorkType.ONSITE
            except Exception as e:
                logger.debug(f"Failed to parse workplace types: {e}")
        if work_type == WorkType.UNKNOWN:
            sniff_text = " ".join(
                str(x)
                for x in (
                    raw_data.get("formattedLocation"),
                    raw_data.get("location"),
                    raw_data.get("title"),
                )
                if x
            ).lower()
            if "remote" in sniff_text:
                work_type = WorkType.REMOTE
            elif "hybrid" in sniff_text:
                work_type = WorkType.HYBRID
            # else: leave UNKNOWN — don't fabricate ONSITE.

        # Posting date — Voyager sends ms epoch; guest sends same after reshape.
        posting_date = None
        if "listedAt" in raw_data and raw_data["listedAt"] is not None:
            try:
                timestamp = raw_data["listedAt"]
                if isinstance(timestamp, (int, float)) and timestamp > 0:
                    posting_date = datetime.fromtimestamp(
                        timestamp / 1000,
                        tz=UTC,
                    )
            except (TypeError, ValueError, OSError) as e:
                logger.warning(f"Failed to parse posting date: {e}")

        # Applicants.
        applicants_count: int | None = None
        if "applies" in raw_data and raw_data["applies"] is not None:
            try:
                applicants_count = int(raw_data["applies"])
            except (TypeError, ValueError):
                applicants_count = None

        easy_apply = bool(raw_data.get("applyMethod") == "SIMPLE_APPLY")

        title = (raw_data.get("title") or "").strip()
        company = (
            raw_data.get("companyName")
            or raw_data.get("company")
            or raw_data.get("company_title")
            or (
                raw_data.get("companyDetails", {})
                .get(
                    "com.linkedin.voyager.deco.jobs.web.shared.WebCompactJobPostingCompany",
                    {},
                )
                .get("companyResolutionResult", {})
                .get("name")
            )
            or ""
        ).strip()

        location = (
            raw_data.get("formattedLocation")
            or raw_data.get("location")
            or raw_data.get("role_location")
            or ""
        ).strip()
        location = " ".join(location.split())

        raw_description = raw_data.get("description", "")
        if isinstance(raw_description, dict):
            role_description = (
                raw_description.get("text") or raw_description.get("plainText") or ""
            )
        elif isinstance(raw_description, list):
            role_description = "\n".join(str(item) for item in raw_description)
        else:
            role_description = str(raw_description or "")

        job = JobListing(
            source="linkedin",
            external_id=job_id,
            role_title=title,
            company_title=company,
            role_location=location,
            role_description=role_description,
            work_type=work_type,
            job_posting_url=f"https://www.linkedin.com/jobs/view/{job_id}/",
            posting_date=posting_date,
            applicants_count=applicants_count,
            easyapply=easy_apply,
            raw_payload={},
        )

        logger.info(
            f"Parsed LinkedIn job: ID={job_id}, Title='{title}', "
            f"Company='{company}', Location='{location}', Work type={work_type}",
        )
        return job
