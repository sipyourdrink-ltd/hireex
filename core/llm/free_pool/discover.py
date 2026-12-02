"""OpenRouter free-tier model discovery (MT-941).

Pulls the public ``/api/v1/models`` catalog and filters down to slugs
priced at $0 prompt + $0 completion -- i.e. the ``:free`` family. The
catalog endpoint already sorts by top-weekly popularity by default, so
the first ``limit`` matches are a reasonable shortlist to feed into
:mod:`core.llm.free_pool.rank`.

A 1 h in-process TTL cache keeps the worker from hammering OR's
catalog endpoint -- the worker fires every 3 h, so 1 h is a generous
floor that still picks up newly-listed slugs within one round on a
process restart.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import logging
import time
from typing import Final

import httpx

log = logging.getLogger(__name__)

# OR's public catalog endpoint -- top-weekly is the default sort.
_OR_MODELS_URL: Final[str] = "https://openrouter.ai/api/v1/models"

# Per-call timeout. The catalog body is ~200 KB; 10 s leaves slack for
# OR's CDN to warm up without holding the worker hostage.
_FETCH_TIMEOUT_S: Final[float] = 10.0

# In-process cache TTL. The worker fires every ~3 h with 10-min
# jitter, so a 1 h floor still picks up new slugs within ≤ 4 h.
_CACHE_TTL_S: Final[float] = 60 * 60.0


@dataclass(slots=True)
class _TtlCache:
    """Single-slot async TTL cache for the free-models shortlist.

    ``functools.lru_cache`` has no TTL knob, and we only need one
    slot -- the discover function is parameterised on ``limit`` but
    callers always pass the same value (15) per the spec. We key the
    slot on ``limit`` anyway so the cache stays correct under a future
    multi-limit caller.

    An ``asyncio.Lock`` funnels concurrent first-touch callers so a
    cold cache produces ONE wire request, not N. After the leader
    writes, followers hit the in-memory copy.
    """

    ttl_s: float
    _value: list[str] | None = None
    _expires_at: float = 0.0
    _key: int = 0
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    async def get(
        self,
        key: int,
        producer: "asyncio.Future | None" = None,
    ) -> list[str] | None:
        """Return the cached value when fresh, else ``None``.

        Producers are passed in by the caller because this is a
        framework-agnostic helper -- the discover module owns the
        actual fetch closure.

        Args:
            key: Cache slot key (``limit`` per spec).
            producer: Unused -- placeholder so the type stays uniform;
                the actual producer is invoked outside this class.

        Returns:
            The cached list when both the key matches AND the entry
            has not expired; ``None`` otherwise.
        """
        del producer  # Single-slot semantics handled by the caller.
        now = time.monotonic()
        if (
            self._value is not None
            and self._key == key
            and now < self._expires_at
        ):
            return list(self._value)
        return None

    def put(self, key: int, value: list[str]) -> None:
        """Store ``value`` under ``key`` with ``ttl_s`` from now."""
        self._value = list(value)
        self._key = key
        self._expires_at = time.monotonic() + self.ttl_s

    def clear(self) -> None:
        """Drop the cached entry (test helper)."""
        self._value = None
        self._expires_at = 0.0
        self._key = 0


_CACHE: _TtlCache = _TtlCache(ttl_s=_CACHE_TTL_S)


def _is_free(entry: dict) -> bool:
    """Return ``True`` iff ``entry``'s pricing dict has $0 prompt + $0 completion.

    OR returns prices as STRINGS (e.g. ``"0"`` for free, ``"0.000005"``
    for paid), not numbers, so we coerce to float and tolerate either
    shape -- a future API change to a numeric value still matches.
    """
    pricing = entry.get("pricing")
    if not isinstance(pricing, dict):
        return False
    raw_prompt = pricing.get("prompt", "1")
    raw_completion = pricing.get("completion", "1")
    try:
        # Coerce both string ("0", "0.000005") and numeric (0, 5e-6)
        # shapes -- ``or`` would mis-treat int ``0`` as falsy.
        prompt = float(raw_prompt) if raw_prompt is not None else 1.0
        completion = float(raw_completion) if raw_completion is not None else 1.0
    except (TypeError, ValueError):
        return False
    return prompt == 0.0 and completion == 0.0


async def _fetch_catalog() -> list[dict]:
    """Return the raw ``data`` list from ``GET /api/v1/models``.

    No filtering -- the caller (``fetch_free_top_weekly``) does the
    pricing filter. Splitting keeps the wire-IO surface narrow so the
    test suite can mock one URL.
    """
    async with httpx.AsyncClient(timeout=_FETCH_TIMEOUT_S) as client:
        response = await client.get(_OR_MODELS_URL)
    response.raise_for_status()
    body = response.json()
    data = body.get("data") if isinstance(body, dict) else None
    if not isinstance(data, list):
        raise RuntimeError(
            f"openrouter /models: unexpected body shape "
            f"({type(body).__name__})",
        )
    return [entry for entry in data if isinstance(entry, dict)]


async def fetch_free_top_weekly(limit: int = 15) -> list[str]:
    """Return up to ``limit`` free OR slugs sorted by top-weekly popularity.

    The catalog endpoint's default sort is top-weekly; we keep the
    order verbatim and slice the first ``limit`` matches that pass the
    free-tier pricing filter.

    Caches in-process for :data:`_CACHE_TTL_S` (1 h). A cold cache
    funnels concurrent callers through one wire request via the
    :class:`_TtlCache` lock.

    Args:
        limit: Max slugs to return. Values ``<= 0`` short-circuit to
            ``[]`` so a misconfigured caller can't fan out a 100-call
            probe round.

    Returns:
        List of slug strings (e.g. ``"openai/gpt-oss-120b:free"``).
        Length ``<= limit``; may be empty when OR has no free entries.

    Raises:
        httpx.HTTPError: 5xx / network failures bubble up so the
            worker can WARN-log and keep serving the previous Redis
            value.
        RuntimeError: when OR returns a body with no ``data`` array.
    """
    if limit <= 0:
        return []
    cached = await _CACHE.get(limit)
    if cached is not None:
        return cached
    async with _CACHE._lock:  # noqa: SLF001 -- module-private cache.
        # Re-check inside the lock to absorb the racing pre-lock get().
        cached = await _CACHE.get(limit)
        if cached is not None:
            return cached
        catalog = await _fetch_catalog()
        free_slugs: list[str] = []
        for entry in catalog:
            if not _is_free(entry):
                continue
            slug = entry.get("id")
            if isinstance(slug, str) and slug:
                free_slugs.append(slug)
            if len(free_slugs) >= limit:
                break
        log.info(
            "free_pool.discover candidates=%d limit=%d",
            len(free_slugs),
            limit,
        )
        _CACHE.put(limit, free_slugs)
        return list(free_slugs)


def _reset_cache_for_tests() -> None:
    """Drop the TTL cache (test-only helper)."""
    _CACHE.clear()


__all__ = (
    "fetch_free_top_weekly",
    "_reset_cache_for_tests",
)
