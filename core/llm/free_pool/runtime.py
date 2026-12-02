"""Runtime read of the worker-maintained free-tier model pool (MT-941/2).

Reads ``free_model_pool:v2`` from Redis and returns the cached
``payload["slugs"]`` when at least 3 qualified models are available.
Any failure mode (Redis unreachable, key missing, corrupt JSON, too
few slugs) falls through to the MT-939 hardcoded chain — the warm
floor that every consumer can rely on even when the worker has not
populated the cache yet.

A 30-second in-process LRU cache fronts every Redis read so a busy
onboarding flow (extractor + archetype classifier each hitting
:func:`get_free_chain` per request) cannot turn into a Redis
hot-spot. The cache TTL is short enough that a worker swap propagates
to every replica within a single tick after the next ``get_free_chain``
call following expiry.

See ``docs/superpowers/specs/2026-04-30-free-model-pool-design.md``
for the design context (cache key shape, TTL ladder, qualification
floor, fallback semantics).
"""

from __future__ import annotations

import logging
import time
from typing import Any, Final

log = logging.getLogger(__name__)


# MT-939 hardcoded chain. Used as the warm floor when:
# * Redis is unreachable (helper / connect failure);
# * the ``free_model_pool:v2`` key is missing (worker has not run yet,
#   or the 6-hour TTL elapsed before the next round);
# * the cached JSON is corrupt or missing ``slugs``;
# * fewer than three qualified models survive (we'd rather fall back
#   than serve a degraded chain that the worker itself refused to
#   write).
#
# This list MUST stay in lock-step with
# ``core.config.AgentLLMSettings.fallback_chain`` — both are sourced
# from the MT-939 ranking. Drift is caught by
# ``tests/unit/test_free_pool_runtime.py`` which pins the value.
_HARDCODED_CHAIN: Final[tuple[str, ...]] = (
    "openai/gpt-oss-120b:free",
    "inclusionai/ling-2.6-1t:free",
    "tencent/hy3-preview:free",
    "nvidia/nemotron-3-super-120b-a12b:free",
    "z-ai/glm-4.5-air:free",
)

# Redis cache key written by ``core.maintenance.free_pool_worker``.
# Schema is ``{"slugs": [...], "computed_at": "...", "candidates_seen":
# int, "qualified_count": int, "discarded": [...]}``; this runtime only
# reads ``payload["slugs"]``.
_CACHE_KEY: Final[str] = "free_model_pool:v2"

# In-process cache TTL. 30 s is short enough that a worker swap
# propagates within one tick after the next call past expiry; long
# enough that a busy onboarding flow's burst of consumer calls collapse
# into a single Redis read.
_LOCAL_CACHE_TTL_S: Final[float] = 30.0

# Minimum qualified-pool size below which the runtime treats the cached
# payload as "not enough signal" and falls through to the hardcoded
# chain. Mirrors the worker's own ``len(qualified) < 3`` guard.
_MIN_POOL_SIZE: Final[int] = 3


# Module-level in-process cache: stores ``(expires_at, slugs)``. ``None``
# means "no entry yet"; an expired entry is overwritten on the next
# call. We keep a list rather than a tuple so callers cannot mutate the
# cached value through reference sharing — :func:`get_free_chain`
# returns a fresh ``list[str]`` copy on every call.
_local_cache: tuple[float, tuple[str, ...]] | None = None


def _hardcoded_chain() -> list[str]:
    """Return a fresh copy of the MT-939 hardcoded fallback chain.

    Returned as ``list[str]`` so callers may mutate without poisoning
    the module-level constant; copy is cheap (5 strings) compared to
    the failure modes that hit this path (Redis unreachable / missing
    key / corrupt JSON).

    Returns:
        Mutable list copy of the hardcoded chain.
    """
    return list(_HARDCODED_CHAIN)


def _read_local_cache(now: float) -> list[str] | None:
    """Return the cached chain when the entry is still within TTL.

    Args:
        now: Current monotonic-clock reading (``time.monotonic()``);
            passed in by the caller so tests can pin the clock.

    Returns:
        Cached ``list[str]`` copy when the entry is fresh; ``None``
        when no entry exists or the entry has expired.
    """
    if _local_cache is None:
        return None
    expires_at, slugs = _local_cache
    if now >= expires_at:
        return None
    return list(slugs)


def _write_local_cache(slugs: list[str], now: float) -> None:
    """Stamp the in-process cache with ``slugs`` + a fresh TTL window.

    Args:
        slugs: The chain to cache. Stored as an immutable tuple so a
            later mutation of the caller's list cannot leak into the
            cached value.
        now: Current monotonic-clock reading; the TTL window starts
            here.
    """
    global _local_cache  # noqa: PLW0603 — module-scope LRU is the design
    _local_cache = (now + _LOCAL_CACHE_TTL_S, tuple(slugs))


def _reset_local_cache() -> None:
    """Drop the in-process cache (test hook).

    Production code never needs this — the TTL handles staleness on its
    own — but unit tests pin a fresh clock per case and need the cache
    to be cold between scenarios. Exposed as a private helper so the
    test module can patch it without monkey-patching the global
    directly.
    """
    global _local_cache  # noqa: PLW0603 — module-scope LRU is the design
    _local_cache = None


def _slugs_from_payload(payload: Any) -> list[str] | None:
    """Pull a clean ``list[str]`` of slugs out of a Redis JSON payload.

    The worker's contract is ``payload["slugs"]: list[str]`` of length
    ``[0, 5]``. Anything else (missing key, wrong type, non-string
    entries) is treated as corrupt — the caller falls back to the
    hardcoded chain.

    Args:
        payload: The raw object returned by ``cache.get_json``. Expected
            to be a dict; anything else is rejected as corrupt.

    Returns:
        Clean ``list[str]`` of slugs when the payload conforms to the
        contract; ``None`` when the payload is malformed.
    """
    if not isinstance(payload, dict):
        return None
    raw_slugs = payload.get("slugs")
    if not isinstance(raw_slugs, list):
        return None
    cleaned: list[str] = []
    for item in raw_slugs:
        if not isinstance(item, str) or not item:
            return None
        cleaned.append(item)
    return cleaned


async def _read_redis_payload(redis_client: Any | None) -> Any | None:
    """Fetch + parse the Redis cache payload via the global helper.

    Wraps ``cache.get_json`` so the runtime never raises on Redis being
    unreachable / disconnected — the helper itself swallows wire
    errors and returns ``None``. ``redis_client`` is reserved for
    forward compatibility with a fakeredis or test override; when
    ``None`` the global :data:`core.cache.redis_helper.cache` singleton
    is used, which is the production code path.

    Args:
        redis_client: Optional override implementing
            ``async def get_json(key: str) -> dict | None``. ``None``
            uses the production ``cache`` singleton.

    Returns:
        Parsed JSON payload (typically ``dict``), or ``None`` when
        Redis is unreachable / key is missing / payload is corrupt.
    """
    client = redis_client
    if client is None:
        try:
            from core.cache.redis_helper import cache as _redis_cache
        except Exception as exc:
            log.debug("free_pool.runtime.cache_import_failed err=%s", exc)
            return None
        client = _redis_cache
    try:
        # ``connect`` is idempotent on the global singleton; no-op when
        # the connection is already alive. Skipped silently on import-
        # failure paths because the helper module would have raised
        # above.
        connect = getattr(client, "connect", None)
        if callable(connect):
            try:
                await connect()
            except Exception as exc:
                # ``connect`` swallows most transport errors itself, but
                # a hard import-time misconfiguration could still raise.
                # Treat as a Redis-miss rather than crashing the chain
                # walk.
                log.debug("free_pool.runtime.connect_failed err=%s", exc)
                return None
        return await client.get_json(_CACHE_KEY)
    except Exception as exc:
        # Defensive: ``get_json`` already swallows its internal errors,
        # but a future helper change could surface one — never let a
        # Redis blip break the consumer's chain walk.
        log.debug("free_pool.runtime.get_json_failed err=%s", exc)
        return None


async def get_free_chain(*, redis_client: Any | None = None) -> list[str]:
    """Return the current ordered free-tier model chain.

    Reads ``free_model_pool:v2`` from Redis and returns the worker-
    maintained ranking when at least :data:`_MIN_POOL_SIZE` qualified
    slugs are available. Falls through to the MT-939 hardcoded chain
    on every other branch (Redis unreachable, missing key, corrupt
    JSON, too few slugs).

    The result is cached in-process for :data:`_LOCAL_CACHE_TTL_S` so
    a busy onboarding flow does not hammer Redis. The cache covers
    both the dynamic and the fallback paths — once a fallback is
    served, the next 30 s of calls also see the fallback even if the
    worker writes the key immediately after; this is intentional
    because flapping between fallback and dynamic on every call would
    add jitter to the user path with no upside.

    Args:
        redis_client: Optional Redis client override (test hook). When
            ``None`` the production ``cache`` singleton is used. The
            override must expose ``async get_json(key: str) -> dict |
            None``; ``connect`` is optional. Production callers pass
            ``None``.

    Returns:
        Ordered ``list[str]`` of OpenRouter free-tier model slugs, with
        ``len(result) >= 3`` always. The first entry is the worker's
        top-ranked qualified model when a Redis hit is available.
    """
    now = time.monotonic()
    cached = _read_local_cache(now)
    if cached is not None:
        return cached

    payload = await _read_redis_payload(redis_client)
    slugs = _slugs_from_payload(payload)
    if slugs is None:
        # Corrupt / missing payload — fall back. We surface a structured
        # log line at WARNING so an operator can grep for sustained
        # cache-miss without being noisy on the green path.
        if payload is not None:
            log.warning(
                "free_pool.runtime.cache_corrupt key=%s payload_type=%s",
                _CACHE_KEY,
                type(payload).__name__,
            )
        chain = _hardcoded_chain()
        _write_local_cache(chain, now)
        return chain
    if len(slugs) < _MIN_POOL_SIZE:
        log.warning(
            "free_pool.runtime.cache_underfilled key=%s qualified=%d min=%d",
            _CACHE_KEY,
            len(slugs),
            _MIN_POOL_SIZE,
        )
        chain = _hardcoded_chain()
        _write_local_cache(chain, now)
        return chain
    _write_local_cache(slugs, now)
    return list(slugs)
