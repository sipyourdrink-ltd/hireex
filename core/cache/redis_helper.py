"""Redis cache helper for ingestion optimization (MT-594).

DB allocation (single Redis instance, multi-DB topology):

* **DB-0 (cache)** — the global :data:`cache` singleton in this module
  binds here. Hosts every piece of best-effort cache state: prefilter
  cache, OR cooldowns + busy locks, Tavily wallet + cache, agent
  ratelimit token-buckets, auth limiter ZSETs, proc/tool metrics,
  score-audit, plan-cache (MT-594), job content-hash dedup.
* **DB-3 (queue)** — RQ queue + worker heartbeats + cancel pub/sub.
  The RQ runner that bound it is removed (not-available-in-this-version).

The split exists because RQ's keyspace (``rq:queue:*``, ``rq:job:*``)
is large + churn-heavy, and consolidating it with the cache DB would
muddy operator dashboards (``INFO keyspace`` reports per-DB) and risk
key collisions on a future rename. The plan-cache lived on DB-3 pre-
MT-594 by accident — it has been moved to DB-0 so cache invalidation
is a single-DB story.

``REDIS_URL`` MUST end ``/0`` in every container (api, api-worker,
public + dev compose) — pinned by ``tests/unit/test_compose_redis_persistence.py``.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import secrets
import time
from collections.abc import Awaitable, Callable
from hashlib import sha1
from typing import TypeVar

import redis.asyncio as redis

logger = logging.getLogger(__name__)

T = TypeVar("T")

# MT-595: single-flight defaults for cold-cache stampede control.
# A 30 s lock TTL keeps a single deadlocked worker from starving the
# next request more than 30 s; pollers wait up to ``_SF_POLL_TIMEOUT``
# total for the leader's write before degrading to compute_fn.
_SF_LOCK_TTL_SECONDS: int = 30
_SF_POLL_INTERVAL_SECONDS: float = 0.1
_SF_POLL_TIMEOUT_SECONDS: float = 3.0

# Cache publication and release each require the lease held by this caller.
# This helper uses the documented standalone Redis cache database, so both
# keys can be checked in one server-side operation.
_SF_PUBLISH = """
if redis.call('GET', KEYS[1]) ~= ARGV[1] then
    return 0
end
redis.call('SET', KEYS[2], ARGV[2], 'EX', ARGV[3])
return 1
"""
_SF_RELEASE = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
    return redis.call('DEL', KEYS[1])
end
return 0
"""


class RedisCache:
    def __init__(self) -> None:
        self.redis_url = os.environ.get("REDIS_URL", "redis://localhost:6379")
        self.client: redis.Redis | None = None
        self.connected = False
        # MT-598: serialize concurrent connect() calls so a cold-start
        # burst doesn't replace ``self.client`` mid-flight (each
        # replacement leaks the prior client — no aclose). The lock is
        # created lazily so picking up the singleton on a worker boot
        # doesn't bind to the wrong event loop.
        self._connect_lock: asyncio.Lock | None = None

    def _get_lock(self) -> asyncio.Lock:
        """Return a per-event-loop ``asyncio.Lock`` (MT-598).

        ``asyncio.Lock`` is bound to the loop it's created on — building
        it eagerly in ``__init__`` would tie the singleton to a single
        loop, which breaks unit tests that spin up fresh loops per case.
        """
        if self._connect_lock is None:
            self._connect_lock = asyncio.Lock()
        return self._connect_lock

    async def connect(self) -> None:
        """Idempotent, race-free connect to Redis (MT-598).

        Concurrent first-touch callers used to all enter ``connect()``
        in parallel, each replacing ``self.client`` and ``self.connected``.
        Up to N orphan clients per cold start with no ``aclose`` on the
        prior — connection leak under load. The asyncio lock funnels the
        race into a single connect call; subsequent callers see the
        already-connected singleton and short-circuit.

        Failure is logged at WARN with a structured tag the operator
        can grep for; the silent fail-open semantics of every helper
        downstream are preserved (they no-op when ``self.client`` is
        ``None``).
        """
        async with self._get_lock():
            # Re-check inside the lock — a peer may have already
            # connected while we were waiting on the lock.
            if self.client is not None and self.connected:
                return
            try:
                logger.info(
                    "redis.connecting url=%s",
                    self.redis_url,
                )
                self.client = redis.from_url(self.redis_url)
                await self.client.ping()
                self.connected = True
                logger.info("redis.connected url=%s", self.redis_url)
            except Exception as e:
                logger.warning(
                    "redis.connect_failed reason=%s url=%s",
                    type(e).__name__,
                    self.redis_url,
                )
                # Make sure a partial-handshake client is closed so we
                # don't leak it. Wrap in try/except — ``aclose`` itself
                # may raise if the handshake never landed.
                if self.client is not None:
                    with contextlib.suppress(Exception):
                        await self.client.aclose()
                self.client = None
                self.connected = False

    @staticmethod
    def _hashes_key(source: str, user_id: str | None = None) -> str:
        """Tenant-scoped Redis key for content-hash dedup (MT-118).

        Multi-tenant callers must pass ``user_id`` so Alice's "already
        seen" set never suppresses fresh rows for Bob's first ingest.
        Zero-arg fallback preserves the legacy single-tenant key shape
        for daemons that have not yet been threaded an actor.
        """
        if user_id:
            return f"job_hashes:{user_id}:{source}"
        return f"job_hashes:{source}"

    async def get_existing_job_hashes(
        self,
        source: str,
        *,
        user_id: str | None = None,
    ) -> set[str]:
        """Get cached job content hashes for duplicate checking.

        MT-118: ``user_id`` scopes the lookup so a new tenant's first
        cycle is not poisoned by an earlier tenant's warmed cache.
        """
        if not self.client or not self.connected:
            logger.debug("🚫 Redis not available, returning empty set")
            return set()

        try:
            start_time = time.time()
            key = self._hashes_key(source, user_id)
            if user_id is None:
                logger.warning("cache_helper.user_id_missing source=%s", source)
            hashes = await self.client.smembers(key)
            duration = time.time() - start_time

            # Robustly handle both bytes and str depending on client configuration
            result = {
                h.decode() if isinstance(h, (bytes, bytearray)) else str(h)
                for h in hashes
            }
            if result:
                logger.info(
                    f"🎯 Redis CACHE HIT: {len(result)} job hashes in {duration * 1000:.1f}ms"
                )
            else:
                logger.info(
                    f"💨 Redis CACHE MISS: empty set in {duration * 1000:.1f}ms"
                )
            return result
        except Exception as e:
            logger.warning(f"❌ Redis get failed: {e}")
            return set()

    def _job_hash(self, job: dict) -> str:
        """Create a stable content hash for job deduplication.

        Be defensive about field types coming from various sources: description
        can be dict/list/None, and company/location/title may use alternate keys.
        """
        # Prefer raw keys but accept alternates commonly seen in adapters
        title = job.get("title") or job.get("role_title") or ""
        company = (
            job.get("company")
            or job.get("companyName")
            or job.get("company_title")
            or ""
        )
        location = (
            job.get("location")
            or job.get("formattedLocation")
            or job.get("role_location")
            or ""
        )

        # Normalize description into a string safely
        desc_val = job.get("description") or job.get("role_description") or ""
        try:
            if isinstance(desc_val, dict):
                normalized_desc = (
                    desc_val.get("text")
                    or desc_val.get("plainText")
                    or json.dumps(desc_val)
                )
            elif isinstance(desc_val, list):
                normalized_desc = "\n".join(str(item) for item in desc_val)
            else:
                normalized_desc = str(desc_val)
        except Exception:
            normalized_desc = str(desc_val)

        # Create compact content signature (limit description to reduce hash churn)
        content = f"{title!s}{company!s}{location!s}{normalized_desc[:200]}"
        return sha1(content.encode("utf-8", errors="ignore")).hexdigest()[:16]

    async def cache_job_hashes(
        self,
        source: str,
        jobs: list[dict],
        ttl: int = 1800,
        *,
        user_id: str | None = None,
    ) -> None:
        """Cache job content hashes with shorter TTL.

        MT-118: tenant-scoped key — without ``user_id`` the per-source
        set is shared across every tenant, so Alice's first ingest
        suppresses every fresh row for Bob's onboarding cycle.
        """
        if not self.client or not self.connected or not jobs:
            logger.debug("🚫 Redis not available or no jobs to cache")
            return

        try:
            start_time = time.time()
            key = self._hashes_key(source, user_id)
            if user_id is None:
                logger.warning("cache_helper.user_id_missing source=%s", source)
            hashes = [self._job_hash(job) for job in jobs]
            if hashes:
                await self.client.sadd(key, *hashes)
                await self.client.expire(key, ttl)
            duration = time.time() - start_time

            logger.info(
                f"💾 Redis CACHED: {len(hashes)} job hashes (TTL: {ttl}s) "
                f"in {duration * 1000:.1f}ms"
            )
        except Exception as e:
            logger.warning(f"❌ Redis cache failed: {e}")

    def is_job_duplicate(self, job: dict, cached_hashes: set[str]) -> bool:
        """Check if job is duplicate based on content hash"""
        job_hash = self._job_hash(job)
        is_duplicate = job_hash in cached_hashes

        # Diagnostic logging for first few jobs
        if len(cached_hashes) > 0:  # Only log if we have cache
            job_title = job.get("title", "Unknown")[:50]
            logger.debug(
                f"🔍 Content check: '{job_title}' -> hash={job_hash[:8]}... "
                f"duplicate={is_duplicate}"
            )

        return is_duplicate

    # ---- Generic JSON helpers ----
    async def get_json(self, key: str) -> dict | None:
        if not self.client or not self.connected:
            return None
        try:
            raw = await self.client.get(key)
            if not raw:
                return None
            return json.loads(raw)
        except Exception as e:
            logger.debug(f"Redis get_json error for {key}: {e}")
            return None

    async def set_json(self, key: str, value: dict, ttl: int) -> None:
        if not self.client or not self.connected:
            return
        try:
            data = json.dumps(value)
            await self.client.set(key, data, ex=ttl)
        except Exception as e:
            logger.debug(f"Redis set_json error for {key}: {e}")

    # ---- LLM response cache (raw JSON string, SHA-256-keyed) ----
    async def get_llm_response(self, key: str) -> str | None:
        """Return cached LLM JSON string for ``key`` or None.

        No-ops (returns None) when Redis is not connected. Never raises —
        the LLM call path must stay alive even if Redis is degraded.
        """
        if not self.client or not self.connected:
            return None
        try:
            raw = await self.client.get(key)
            if not raw:
                return None
            return raw.decode() if isinstance(raw, (bytes, bytearray)) else str(raw)
        except Exception as exc:
            logger.debug(f"Redis get_llm_response error for {key}: {exc}")
            return None

    async def set_llm_response(
        self,
        key: str,
        value: str,
        ttl: int = 86400,
    ) -> None:
        """Cache ``value`` under ``key`` with SETEX (default 24h TTL).

        No-ops when Redis is not connected; swallows all exceptions so a
        cache write failure can never poison a successful wire call.
        """
        if not self.client or not self.connected:
            return
        try:
            await self.client.set(key, value, ex=ttl)
        except Exception as exc:
            logger.debug(f"Redis set_llm_response error for {key}: {exc}")

    # ---- Specialized helpers ----
    async def get_job_details_cache(self, job_id: str) -> dict | None:
        return await self.get_json(f"job_details:{job_id}")

    async def cache_job_details(
        self, job_id: str, details: dict, ttl: int = 6 * 3600
    ) -> None:
        # TTL default 6h to balance freshness vs. rate-limit protection
        await self.set_json(f"job_details:{job_id}", details, ttl)

    async def get_prefilter_result(self, key_fingerprint: str) -> dict | None:
        return await self.get_json(f"prefilter:{key_fingerprint}")

    async def cache_prefilter_result(
        self, key_fingerprint: str, result: dict, ttl: int = 24 * 3600
    ) -> None:
        await self.set_json(f"prefilter:{key_fingerprint}", result, ttl)

    async def clear_job_cache(self, source: str | None = None) -> None:
        """Clear job cache for source (legacy + per-tenant) or all sources.

        MT-118: per-tenant keys are ``job_hashes:<user>:<source>``; the
        wildcard sweep matches both legacy and MT-118 shapes so a single
        operator command still wipes everything.

        MT-597: switched from ``self.client.keys(pattern)`` (O(N)
        blocking the entire Redis event loop) to ``scan_iter`` (cursor-
        based, non-blocking) + DELETE in 500-key chunks. ``KEYS`` on a
        50 K-key namespace was pausing Redis for hundreds of ms on every
        operator-triggered flush — long enough to brick auth limiter
        ZSETs, cap counters, and OR cooldown checks for every in-flight
        request. Mirrors the pattern already used by
        ``core.maintenance.caps`` (the original SCAN-based reference).
        """
        if not self.client or not self.connected:
            logger.warning("Redis not connected")
            return

        try:
            if source:
                # Wildcard match across legacy (job_hashes:<src>) and
                # tenant-scoped (job_hashes:<uid>:<src>) keys. Legacy
                # exact-match shapes are added directly so we never SCAN
                # for a single literal — DELETE just no-ops on absence.
                patterns = (
                    f"job_hashes:*:{source}",
                    f"job_ids:*:{source}",
                )
                literal_keys = [
                    f"job_hashes:{source}",
                    f"job_ids:{source}",
                ]
                deleted = await self._scan_and_delete(patterns, literal_keys)
                logger.info(
                    "🗑️ Cleared cache for %s: %d keys deleted",
                    source,
                    deleted,
                )
            else:
                deleted = await self._scan_and_delete(
                    ("job_hashes:*", "job_ids:*"),
                    [],
                )
                if deleted:
                    logger.info(
                        "🗑️ Cleared all job caches: %d keys deleted",
                        deleted,
                    )
                else:
                    logger.info("🗑️ No job cache keys found")
        except Exception as e:
            logger.exception(f"❌ Cache clear failed: {e}")

    async def _scan_and_delete(
        self,
        patterns: tuple[str, ...],
        literal_keys: list[str],
        *,
        scan_count: int = 500,
        delete_chunk: int = 500,
    ) -> int:
        """Scan ``patterns`` non-blocking, batch-delete in chunks.

        MT-597: ``client.keys(pattern)`` blocks the Redis event loop for
        O(N); ``scan_iter`` walks the keyspace with a cursor so each
        round-trip touches only ``scan_count`` keys. Deletes go out in
        batches of ``delete_chunk`` to avoid the proto-max-bulk-len cap
        and to keep individual DELETE commands cheap.

        Args:
            patterns: Glob patterns to scan (each yields its own
                cursor).
            literal_keys: Keys to delete unconditionally — used for
                legacy single-tenant key shapes that don't need a SCAN.
            scan_count: Hint to Redis on how many keys to inspect per
                ``SCAN`` round-trip. 500 is the same value used by
                ``core.maintenance.caps``.
            delete_chunk: Max keys per ``DELETE`` command.

        Returns:
            Total keys actually deleted (sum across all DELETE calls).
        """
        deleted_total = 0
        if literal_keys:
            try:
                deleted_total += int(
                    await self.client.delete(*literal_keys) or 0,
                )
            except Exception as exc:
                logger.debug(
                    "redis_helper.literal_delete_failed err=%s",
                    exc,
                )

        for pattern in patterns:
            chunk: list[bytes | str] = []
            try:
                async for raw_key in self.client.scan_iter(
                    match=pattern,
                    count=scan_count,
                ):
                    chunk.append(raw_key)
                    if len(chunk) >= delete_chunk:
                        deleted_total += int(
                            await self.client.delete(*chunk) or 0,
                        )
                        chunk = []
                if chunk:
                    deleted_total += int(
                        await self.client.delete(*chunk) or 0,
                    )
            except Exception as exc:
                logger.debug(
                    "redis_helper.scan_failed pattern=%s err=%s",
                    pattern,
                    exc,
                )
        return deleted_total

    # ---- Single-flight helper (MT-595) -------------------------------
    async def single_flight(
        self,
        cache_key: str,
        ttl: int,
        compute_fn: Callable[[], Awaitable[T]],
        *,
        encode: Callable[[T], str] = json.dumps,
        decode: Callable[[str], T] = json.loads,
        cache_predicate: Callable[[T], bool] | None = None,
        lock_ttl: int = _SF_LOCK_TTL_SECONDS,
        poll_interval: float = _SF_POLL_INTERVAL_SECONDS,
        poll_timeout: float = _SF_POLL_TIMEOUT_SECONDS,
    ) -> T:
        """Single-flight cold-miss compute (MT-595).

        Read ``cache_key``; on hit, decode + return. On miss, attempt
        ``SET <cache_key>:lock <unique token> NX EX lock_ttl``:

        * Lock acquired → run ``compute_fn``, encode + persist under
          ``cache_key`` with ``ttl`` while the token still owns the lease,
          release only that lease, and return the result. A computed value
          remains usable by its caller if the best-effort lease has expired.
        * Lock not acquired → poll ``cache_key`` every
          ``poll_interval`` for up to ``poll_timeout`` seconds. If a
          peer's write lands, decode + return it. If the poll times
          out (peer crashed, leader still running long compute), fall
          through to ``compute_fn`` directly so a deadlocked leader
          never starves the next request more than ``poll_timeout``.

        Best-effort: any Redis fault (or ``self.connected is False``)
        bypasses the lock and runs ``compute_fn`` directly — the cache
        layer must never block a successful upstream call.

        Args:
            cache_key: Redis key holding the encoded value.
            ttl: Expiry seconds for the value write.
            compute_fn: Async callable producing the value on miss.
            encode: ``T -> str`` serialiser; defaults to ``json.dumps``.
            decode: ``str -> T`` deserialiser; defaults to
                ``json.loads``. Raise on malformed payload to force a
                re-compute.
            cache_predicate: Optional ``T -> bool`` filter on the
                computed value. ``False`` skips the cache write so
                failure sentinels (empty lists, rate-limit fall-throughs)
                do not poison the key for the next request.
            lock_ttl: Lock TTL seconds; default 30 s.
            poll_interval: Sleep between cache reads while waiting on
                the leader; default 100 ms.
            poll_timeout: Total wait budget; default 3 s. Must be
                ``< lock_ttl`` so a stuck leader cannot starve us.

        Returns:
            Decoded cached value or freshly-computed value.
        """
        client = self.client
        if client is None or not self.connected:
            return await compute_fn()

        # Cache hit fast-path.
        try:
            raw = await client.get(cache_key)
        except Exception as exc:
            logger.debug("single_flight.get_failed key=%s err=%s", cache_key, exc)
            return await compute_fn()
        if raw is not None:
            try:
                payload = (
                    raw.decode() if isinstance(raw, (bytes, bytearray)) else str(raw)
                )
                return decode(payload)
            except Exception as exc:
                logger.debug(
                    "single_flight.decode_failed key=%s err=%s",
                    cache_key,
                    exc,
                )
                # Treat malformed payload as a miss; fall through.

        lock_key = f"{cache_key}:lock"
        token = secrets.token_hex(16)
        acquired = False
        try:
            acquired = bool(
                await client.set(lock_key, token, ex=lock_ttl, nx=True),
            )
        except Exception as exc:
            logger.debug(
                "single_flight.lock_failed key=%s err=%s",
                cache_key,
                exc,
            )
            return await compute_fn()

        if not acquired:
            # Wait for the leader's write to land, then read it.
            deadline = time.monotonic() + poll_timeout
            while time.monotonic() < deadline:
                await asyncio.sleep(poll_interval)
                try:
                    raw = await client.get(cache_key)
                except Exception:
                    return await compute_fn()
                if raw is not None:
                    try:
                        payload = (
                            raw.decode()
                            if isinstance(raw, (bytes, bytearray))
                            else str(raw)
                        )
                        return decode(payload)
                    except Exception:
                        break  # malformed → re-compute below
            # Leader didn't write within budget — degrade and compute
            # ourselves so callers never wait > poll_timeout.
            return await compute_fn()

        try:
            value = await compute_fn()
            should_cache = cache_predicate is None or bool(cache_predicate(value))
            if should_cache:
                try:
                    await client.eval(
                        _SF_PUBLISH, 2, lock_key, cache_key, token, encode(value), ttl
                    )
                except Exception as exc:
                    logger.debug(
                        "single_flight.set_failed key=%s err=%s",
                        cache_key,
                        exc,
                    )
            return value
        finally:
            try:
                await client.eval(_SF_RELEASE, 1, lock_key, token)
            except Exception as exc:
                logger.debug(
                    "single_flight.unlock_failed key=%s err=%s",
                    cache_key,
                    exc,
                )

    async def close(self) -> None:
        """Close Redis connection"""
        if self.client:
            await self.client.close()
            logger.info("🔌 Redis connection closed")

    # ---- Rate-limit coordination helpers (per OpenRouter key) ----
    async def is_key_on_cooldown(self, key_value: str) -> bool:
        if not self.client or not self.connected:
            return False
        try:
            ttl = await self.client.ttl(f"or_key:cooldown:{key_value}")
            return ttl is not None and ttl > 0
        except Exception as exc:
            logger.debug(f"Cooldown TTL check failed: {exc}")
            return False

    async def set_key_cooldown(self, key_value: str, seconds: int) -> None:
        if not self.client or not self.connected or seconds <= 0:
            return
        try:
            await self.client.set(f"or_key:cooldown:{key_value}", "1", ex=seconds)
        except Exception as e:
            logger.debug(f"Failed to set cooldown for key: {e}")

    async def try_acquire_key_lock(self, key_value: str, ttl: int = 15) -> bool:
        """Best-effort per-key in-flight lock to avoid concurrent use of the same key."""
        if not self.client or not self.connected:
            return True  # behave permissively without Redis
        try:
            res = await self.client.set(
                f"or_key:busy:{key_value}", "1", ex=ttl, nx=True
            )
            return bool(res)
        except Exception as exc:
            logger.debug(f"Failed to acquire key lock: {exc}")
            return True

    async def release_key_lock(self, key_value: str) -> None:
        if not self.client or not self.connected:
            return
        try:
            await self.client.delete(f"or_key:busy:{key_value}")
        except Exception as exc:
            logger.debug(f"Failed to release key lock: {exc}")


# Global cache instance
cache = RedisCache()
