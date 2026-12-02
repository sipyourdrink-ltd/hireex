"""Tavily retrieval adapter implementing :class:`WebSearchTool` (A-13 +).

Four Tavily endpoints exposed on one adapter; every one optional, every
one gracefully degrades to ``[]`` / ``None`` on any failure so a
missing key or upstream outage never crashes the discovery tick:

* ``/search`` — query → ranked results. Powers
  ``fire_query(channel="web")``.
* ``/extract`` — URL → markdown + raw_content. Used by the extraction
  cascade as a Path-D enrichment fallback when the LLM probe cannot
  make sense of the raw HTML; also used by signal adapters to enrich
  a blurb with the full company-description text.
* ``/crawl`` — URL → recursive crawl (depth-limited). Used when the
  agent discovers a new ``careers_url`` and wants a list of every
  posting sub-URL without walking the HTML itself.
* ``/map`` — URL → sitemap-like flat URL list. Cheaper than crawl for
  discovering every public URL on a domain when the operator already
  knows the schema.

The registry resolver in :mod:`core.agents.adapters.web_search`
returns ``None`` whenever the API key is absent, so every downstream
caller is expected to tolerate a missing tool without branching.

Graceful degrade on every error path: 4xx/5xx, timeout (30 s),
per-domain bucket denial, and Redis outage all return ``[]`` / ``None``
without raising. The A-05 :class:`~core.agents.budgets.TokenBucket` is
used at 1 qps against ``api.tavily.com``; responses are cached 24 h.

The caller owns audit-row emission: this surface does not hold an
``AsyncSession``, and the A-04 audit writer requires one, so the
scheduler logs ``signal_fetch_failed`` after receiving an empty list.
"""

from __future__ import annotations

from hashlib import sha256
import json
from typing import Any, ClassVar

import httpx
import structlog

from core.agents.adapters.web_search import WebSearchResult
from core.agents.budgets import TokenBucket
from core.agents.tool_metrics import instrument
from core.cache.redis_helper import cache as _cache

log = structlog.get_logger(__name__)


class TavilyUnavailable(Exception):  # noqa: N818 — name pinned by A-13 contract
    """Raised by :class:`TavilyWebSearch` when the API key is empty."""


class TavilyRateLimit(Exception):  # noqa: N818 — matches TavilyUnavailable naming
    """Raised when Tavily returns HTTP 429 or the local bucket denies.

    Callers swallow this with an ``audit.write("tavily.skipped",
    {reason: "rate_limit"})`` per T-507 step C; the adapter still
    returns ``[]`` on this path so existing call sites that do not
    catch it stay unchanged.
    """


class TavilyWebSearch:
    """Tavily-backed :class:`WebSearchTool` (§13 — default web channel)."""

    name: ClassVar[str] = "tavily"
    enabled: ClassVar[bool] = True

    _BASE = "https://api.tavily.com"
    _ENDPOINT = f"{_BASE}/search"
    _EXTRACT_ENDPOINT = f"{_BASE}/extract"
    _CRAWL_ENDPOINT = f"{_BASE}/crawl"
    _MAP_ENDPOINT = f"{_BASE}/map"
    _TIMEOUT = httpx.Timeout(30.0, connect=10.0)
    _DOMAIN = "api.tavily.com"
    _CACHE_TTL_SECONDS = 86_400
    _PER_DOMAIN_QPS = 1.0

    def __init__(
        self,
        *,
        api_key: str | None,
        client: httpx.AsyncClient | None = None,
        bucket: TokenBucket | None = None,
        user_id: str | None = None,
    ) -> None:
        """Bind ``api_key``; caller supplies optional client + bucket.

        ``user_id`` (MT-593) namespaces the per-domain bucket so one
        tenant's runaway tick cannot starve other tenants on
        ``api.tavily.com``. Defaults to ``None`` for back-compat with
        the legacy single-tenant boot path; the unscoped key shape is
        preserved in that case.

        Raises:
            TavilyUnavailable: When ``api_key`` is empty or ``None`` —
                the registry resolver treats this as "tool not
                available" and returns ``None`` to the caller.
        """
        if not api_key:
            raise TavilyUnavailable("Tavily API key missing")
        self._key = api_key
        self._client = client or httpx.AsyncClient(timeout=self._TIMEOUT)
        self._bucket = bucket or TokenBucket(
            capacity=1,
            refill_per_second=self._PER_DOMAIN_QPS,
        )
        self._user_id = user_id

    def _domain_bucket_key(self) -> str:
        """Return the per-domain bucket key, scoped to user when known.

        MT-593: pre-fix, ``agent:ratelimit:domain:api.tavily.com`` was a
        single bucket shared across every tenant. Now each tenant gets
        an isolated bucket so an aggressive tenant cannot drain other
        coordinators' allowance on the same upstream.
        """
        if self._user_id:
            return f"agent:ratelimit:user:{self._user_id}:domain:{self._DOMAIN}"
        return f"agent:ratelimit:domain:{self._DOMAIN}"

    @instrument("tavily.search")
    async def search(
        self,
        query: str,
        *,
        max_results: int = 10,
    ) -> list[WebSearchResult]:
        """Call Tavily ``/search`` and return parsed results.

        Order: cache lookup -> single-flight gate -> token-bucket ->
        HTTP POST -> parse -> cache write (only on hit results). Every
        failure path returns ``[]`` after logging a ``tavily_*`` warning;
        the caller emits audit rows.

        MT-595: cold-cache miss is single-flighted via Redis SETNX so
        N concurrent searches on the same query hit the upstream once,
        not N times. ``cache_predicate`` keeps an empty result set
        (rate-limit / HTTP fail) out of the persistent cache.

        The :func:`~core.agents.tool_metrics.instrument` decorator
        records calls / errors / latency to ``hireex:tool:tavily.search
        :metrics`` on every invocation. A cache hit still counts as a
        call (so operators see the cache-hit ratio) but runs in <1 ms.
        """
        cache_key = self._cache_key(query)

        async def _compute() -> list[dict[str, Any]]:
            bucket_key = self._domain_bucket_key()
            allowed = await self._bucket.acquire(
                bucket_key,
                capacity=1,
                refill_per_second=self._PER_DOMAIN_QPS,
            )
            if not allowed:
                log.warning("tavily_rate_limited", query=query[:80])
                return []
            try:
                # MT-113: switch /search to Bearer auth (matches
                # /extract /crawl /map). Keeping the key in the JSON
                # body let httpx surface it in error reprs whenever
                # raise_for_status fired.
                response = await self._client.post(
                    self._ENDPOINT,
                    json={
                        "query": query,
                        "max_results": max_results,
                        "search_depth": "advanced",
                        "topic": "general",
                    },
                    headers={"Authorization": f"Bearer {self._key}"},
                )
                response.raise_for_status()
                body = response.json()
            except httpx.HTTPStatusError as exc:
                # MT-113: never log ``str(exc)`` — httpx repr embeds the
                # request URL/body which used to leak the api key.
                log.warning(
                    "tavily_search_failed",
                    query=query[:80],
                    status=exc.response.status_code,
                    error_class=type(exc).__name__,
                )
                return []
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                log.warning(
                    "tavily_search_failed",
                    query=query[:80],
                    error_class=type(exc).__name__,
                )
                return []
            return [row.model_dump() for row in self._parse(body)]

        rows = await _cache.single_flight(
            cache_key,
            ttl=self._CACHE_TTL_SECONDS,
            compute_fn=_compute,
            cache_predicate=bool,
        )
        return [WebSearchResult(**row) for row in rows]

    @staticmethod
    def _cache_key(query: str) -> str:
        """Return the ``agent:tavily:q:`` cache key for ``query``."""
        digest = sha256(query.encode("utf-8")).hexdigest()[:64]
        return f"agent:tavily:q:{digest}"

    @staticmethod
    def _parse(body: dict[str, Any]) -> list[WebSearchResult]:
        """Map Tavily's ``results`` array into :class:`WebSearchResult`."""
        out: list[WebSearchResult] = []
        for item in body.get("results", []) or []:
            if not isinstance(item, dict):
                continue
            try:
                out.append(
                    WebSearchResult(
                        title=str(item.get("title", "") or ""),
                        url=str(item.get("url", "") or ""),
                        snippet=str(item.get("content", "") or ""),
                        score=float(item.get("score", 0.0) or 0.0),
                    ),
                )
            except (TypeError, ValueError) as exc:
                log.debug("tavily_parse_item_skipped", error=str(exc))
        return out

    @staticmethod
    async def _get_cached(key: str) -> list[WebSearchResult] | None:
        """Return cached results for ``key`` or ``None`` on any fault."""
        client = _cache.client
        if client is None:
            return None
        try:
            raw = await client.get(key)
        except Exception as exc:  # cache is best-effort; any fault -> miss
            log.debug("tavily_cache_get_error", key=key, error=str(exc))
            return None
        if raw is None:
            return None
        try:
            payload = json.loads(
                raw.decode() if isinstance(raw, (bytes, bytearray)) else str(raw),
            )
            if not isinstance(payload, list):
                return None
            return [WebSearchResult(**row) for row in payload]
        except (json.JSONDecodeError, TypeError, ValueError) as exc:
            log.debug("tavily_cache_decode_error", key=key, error=str(exc))
            return None

    @staticmethod
    async def _set_cached(
        key: str,
        value: list[WebSearchResult],
        *,
        ttl_seconds: int,
    ) -> None:
        """Write ``value`` under ``key`` with ``ttl_seconds`` TTL."""
        client = _cache.client
        if client is None:
            return
        try:
            payload = json.dumps([row.model_dump() for row in value])
            await client.set(key, payload, ex=ttl_seconds)
        except Exception as exc:  # cache write is best-effort; swallow all
            log.debug("tavily_cache_set_error", key=key, error=str(exc))

    # --------------------------------------------------------------- #
    # Extended API: /extract, /crawl, /map.
    # --------------------------------------------------------------- #

    async def extract(
        self,
        url: str,
        *,
        extract_depth: str = "advanced",
        fmt: str = "markdown",
    ) -> dict[str, Any] | None:
        """Pull markdown + raw_content for ``url`` via Tavily ``/extract``.

        Returns ``{"title", "markdown", "raw_content", "url"}`` on
        success, ``None`` on any failure. Used by the extraction cascade
        as a Path-D enrichment fallback when the custom-HTML LLM probe
        can't parse the raw page — Tavily has seen it before and often
        returns clean markdown that the subsequent probe can work on.

        MT-595: cold-cache miss is single-flighted via Redis SETNX so
        concurrent extracts on the same URL hit Tavily once.
        ``cache_predicate`` keeps a ``None`` failure sentinel out of the
        persistent cache.

        Cached 24 h under ``agent:tavily:extract:<sha256(url)[:64]>``.
        """
        cache_key = f"agent:tavily:extract:{sha256(url.encode()).hexdigest()[:64]}"

        async def _compute() -> dict[str, Any] | None:
            if not await self._bucket.acquire(
                self._domain_bucket_key(),
                capacity=1,
                refill_per_second=self._PER_DOMAIN_QPS,
            ):
                log.warning("tavily_extract_rate_limited", url=url[:120])
                return None
            try:
                response = await self._client.post(
                    self._EXTRACT_ENDPOINT,
                    json={
                        "urls": url,
                        "extract_depth": extract_depth,
                        "format": fmt,
                        "timeout": 30,
                    },
                    headers={"Authorization": f"Bearer {self._key}"},
                )
                response.raise_for_status()
                body = response.json()
            except (
                httpx.HTTPStatusError,
                httpx.TimeoutException,
                httpx.TransportError,
            ) as exc:
                log.warning("tavily_extract_failed", url=url[:120], error=str(exc))
                return None
            results = (body.get("results") or []) if isinstance(body, dict) else []
            if not results:
                return None
            first = results[0] or {}
            return {
                "title": str(first.get("title", "") or ""),
                "markdown": str(first.get("raw_content", "") or ""),
                "raw_content": str(first.get("raw_content", "") or ""),
                "url": str(first.get("url", url) or url),
            }

        return await _cache.single_flight(
            cache_key,
            ttl=self._CACHE_TTL_SECONDS,
            compute_fn=_compute,
            cache_predicate=lambda v: v is not None,
        )

    async def crawl(
        self,
        url: str,
        *,
        max_depth: int = 2,
        max_breadth: int = 20,
        limit: int = 50,
        extract_depth: str = "basic",
    ) -> list[dict[str, Any]]:
        """Recursively crawl ``url``; return a list of page dicts.

        Depth + breadth capped so a runaway careers domain never bills
        the free tier into an outage. Result shape follows Tavily:
        ``[{"url", "title", "raw_content"}, ...]``. Returns ``[]`` on
        any failure path — crawl is optional enrichment, never load-
        bearing.
        """
        cache_key = (
            f"agent:tavily:crawl:"
            f"{sha256(f'{url}|{max_depth}|{max_breadth}|{limit}'.encode()).hexdigest()[:64]}"
        )
        cached = await self._get_json_cached(cache_key)
        if isinstance(cached, list):
            log.debug("tavily_crawl_cache_hit", url=url[:120])
            return cached
        if not await self._bucket.acquire(
            self._domain_bucket_key(),
            capacity=1,
            refill_per_second=self._PER_DOMAIN_QPS,
        ):
            log.warning("tavily_crawl_rate_limited", url=url[:120])
            return []
        try:
            response = await self._client.post(
                self._CRAWL_ENDPOINT,
                json={
                    "url": url,
                    "max_depth": max_depth,
                    "max_breadth": max_breadth,
                    "limit": limit,
                    "extract_depth": extract_depth,
                },
                headers={"Authorization": f"Bearer {self._key}"},
            )
            response.raise_for_status()
            body = response.json()
        except (
            httpx.HTTPStatusError,
            httpx.TimeoutException,
            httpx.TransportError,
        ) as exc:
            log.warning("tavily_crawl_failed", url=url[:120], error=str(exc))
            return []
        results = (body.get("results") or []) if isinstance(body, dict) else []
        rows = [row for row in results if isinstance(row, dict)]
        await self._set_json_cached(
            cache_key,
            rows,
            ttl_seconds=self._CACHE_TTL_SECONDS,
        )
        return rows

    async def map(
        self,
        url: str,
        *,
        max_depth: int = 2,
        max_breadth: int = 40,
        limit: int = 100,
    ) -> list[str]:
        """Return a sitemap-like list of URLs on ``url``'s domain.

        Cheaper than :meth:`crawl` — no per-page content retrieval.
        Used for discovering posting URLs inside a careers domain without
        paying the HTML-retrieval round-trip.
        """
        cache_key = (
            f"agent:tavily:map:"
            f"{sha256(f'{url}|{max_depth}|{max_breadth}|{limit}'.encode()).hexdigest()[:64]}"
        )
        cached = await self._get_json_cached(cache_key)
        if isinstance(cached, list):
            log.debug("tavily_map_cache_hit", url=url[:120])
            return [str(u) for u in cached if isinstance(u, (str, bytes))]
        if not await self._bucket.acquire(
            self._domain_bucket_key(),
            capacity=1,
            refill_per_second=self._PER_DOMAIN_QPS,
        ):
            log.warning("tavily_map_rate_limited", url=url[:120])
            return []
        try:
            response = await self._client.post(
                self._MAP_ENDPOINT,
                json={
                    "url": url,
                    "max_depth": max_depth,
                    "max_breadth": max_breadth,
                    "limit": limit,
                },
                headers={"Authorization": f"Bearer {self._key}"},
            )
            response.raise_for_status()
            body = response.json()
        except (
            httpx.HTTPStatusError,
            httpx.TimeoutException,
            httpx.TransportError,
        ) as exc:
            log.warning("tavily_map_failed", url=url[:120], error=str(exc))
            return []
        results = (body.get("results") or []) if isinstance(body, dict) else []
        urls = [str(u) for u in results if isinstance(u, str)]
        await self._set_json_cached(
            cache_key,
            urls,
            ttl_seconds=self._CACHE_TTL_SECONDS,
        )
        return urls

    # --------------------------------------------------------------- #
    # Generic JSON cache helpers (shared by extract/crawl/map).
    # --------------------------------------------------------------- #

    @staticmethod
    async def _get_json_cached(key: str) -> Any | None:
        """Return cached JSON value under ``key`` or ``None`` on any fault."""
        client = _cache.client
        if client is None:
            return None
        try:
            raw = await client.get(key)
        except Exception as exc:  # cache is best-effort; any fault -> miss
            log.debug("tavily_json_cache_get_error", key=key, error=str(exc))
            return None
        if raw is None:
            return None
        try:
            return json.loads(
                raw.decode() if isinstance(raw, (bytes, bytearray)) else str(raw),
            )
        except (json.JSONDecodeError, TypeError, ValueError) as exc:
            log.debug("tavily_json_cache_decode_error", key=key, error=str(exc))
            return None

    @staticmethod
    async def _set_json_cached(
        key: str,
        value: Any,
        *,
        ttl_seconds: int,
    ) -> None:
        """Write any JSON-serialisable ``value`` under ``key``."""
        client = _cache.client
        if client is None:
            return
        try:
            payload = json.dumps(value)
            await client.set(key, payload, ex=ttl_seconds)
        except Exception as exc:
            log.debug("tavily_json_cache_set_error", key=key, error=str(exc))


__all__ = ("TavilyRateLimit", "TavilyUnavailable", "TavilyWebSearch")
