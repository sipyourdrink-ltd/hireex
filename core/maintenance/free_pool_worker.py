"""Free-tier OR pool refresh worker (MT-941, phase 3).

Runs every ~3 h with 10-min jitter inside the api-worker's apscheduler.
On each tick:

1.  Discover top-weekly free OR slugs (cap 15) via
    :func:`core.llm.free_pool.discover.fetch_free_top_weekly`.
2.  Rank the shortlist via :func:`core.llm.free_pool.rank.rank_pool`.
3.  Atomically swap the result into Redis under
    :data:`POOL_CACHE_KEY` with :data:`POOL_TTL_SECONDS`.

A Redis SETNX advisory lock with 5-min expiry funnels concurrent
replica ticks so we never double-probe OR. When the round qualifies
fewer than :data:`_MIN_QUALIFIED` slugs, the previous Redis value is
left intact -- a sparse pool is worse than a slightly stale one.

Telemetry:

* One ``INFO free_pool.swap`` structured-log line per round with
  ``candidates`` / ``qualified`` / ``ranked`` / ``discarded`` fields.
* :data:`UNDERQUALIFIED_KEY` increments on every bad round; resets on
  every good one. Hits 3 -> Sentry alert + reset.
"""

from __future__ import annotations

import contextlib
from datetime import UTC, datetime
import json
import logging
from typing import Any, Final

from core.llm.free_pool.discover import fetch_free_top_weekly
from core.llm.free_pool.rank import RankResult, rank_pool

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------
# Public contract -- Agent Y's runtime reads these.
# ---------------------------------------------------------------------
POOL_CACHE_KEY: Final[str] = "free_model_pool:v2"
"""Redis key the worker writes; runtime reads. Schema in module docstring."""

POOL_TTL_SECONDS: Final[int] = 6 * 60 * 60
"""TTL on :data:`POOL_CACHE_KEY` -- 6 h = 2x the worker cadence."""

# ---------------------------------------------------------------------
# Internals.
# ---------------------------------------------------------------------
_LOCK_KEY: Final[str] = "free_pool_worker:lock"
_LOCK_TTL_SECONDS: Final[int] = 5 * 60

# Min qualified pool size below which we skip the Redis swap. Below 3
# candidates the dynamic chain is barely better than the hardcoded
# floor; staleness is preferable to a one-slug "pool".
_MIN_QUALIFIED: Final[int] = 3

# Discover shortlist cap. 15 candidates × 9 trials ≈ 135 OR calls per
# round, all free tier -- $0 cost, ~1 min wallclock at 5-10 s/call.
_DISCOVER_LIMIT: Final[int] = 15

# Sentry consecutive-underqualified counter. Three bad rounds (~9 h
# wallclock) is the operator's cue that OR's free catalog has
# regressed.
UNDERQUALIFIED_KEY: Final[str] = "free_pool:consecutive_underqualified"
_UNDERQUALIFIED_THRESHOLD: Final[int] = 3


async def _try_acquire_lock(redis_client: Any) -> bool:
    """Best-effort SETNX advisory lock.

    Returns ``True`` iff this replica acquired the lock for the next
    :data:`_LOCK_TTL_SECONDS`. ``False`` means a sibling replica is
    already running the round; this replica must no-op.

    A bare-bones SETNX (without a per-replica fencing token) is fine
    here because the lock is cooperative -- worst case two replicas
    each write the same Redis key, with the later write winning. No
    correctness invariant is violated.
    """
    try:
        acquired = bool(
            await redis_client.set(
                _LOCK_KEY,
                "1",
                ex=_LOCK_TTL_SECONDS,
                nx=True,
            ),
        )
    except Exception as exc:
        log.warning("free_pool.lock_failed err=%s", exc)
        return False
    return acquired


async def _release_lock(redis_client: Any) -> None:
    """Best-effort lock release.

    Failure is logged at DEBUG -- the lock has a 5-min expiry so a
    failed delete only delays the next replica by at most 5 min.
    """
    try:
        await redis_client.delete(_LOCK_KEY)
    except Exception as exc:
        log.debug("free_pool.lock_release_failed err=%s", exc)


def _build_payload(rank: RankResult, *, computed_at: datetime) -> dict[str, Any]:
    """Render the Redis JSON payload from a :class:`RankResult`.

    Schema (locked with Agent Y, do not change mid-work)::

        {
          "slugs": ["openai/gpt-oss-120b:free", ...],   # 0..5
          "computed_at": "2026-04-30T19:23:00Z",
          "candidates_seen": 15,
          "qualified_count": 7,
          "discarded": [{"slug": "x/y:free",
                         "reason": "extractor 0/3"}, ...]
        }
    """
    iso = computed_at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {
        "slugs": list(rank.slugs),
        "computed_at": iso,
        "candidates_seen": rank.candidates_seen,
        "qualified_count": rank.qualified_count,
        "discarded": list(rank.discarded),
    }


async def _atomic_swap(
    redis_client: Any,
    payload: dict[str, Any],
) -> None:
    """SET the Redis key with the rendered payload + TTL.

    Atomic by construction -- a single ``SET key value EX ttl``
    replaces both value and TTL in one round-trip. No SET / EXPIRE
    split that could leave a TTL-less stale value.
    """
    body = json.dumps(payload, separators=(",", ":"), sort_keys=True)
    await redis_client.set(
        POOL_CACHE_KEY,
        body,
        ex=POOL_TTL_SECONDS,
    )


async def _record_underqualified(redis_client: Any) -> int:
    """Increment :data:`UNDERQUALIFIED_KEY` and return the new count."""
    try:
        # Use a TTL slightly larger than the worker cadence so a
        # stuck counter eventually resets even if a deploy lands
        # mid-streak.
        count = int(await redis_client.incr(UNDERQUALIFIED_KEY))
        with contextlib.suppress(Exception):
            await redis_client.expire(
                UNDERQUALIFIED_KEY,
                4 * 60 * 60,
            )
        return count
    except Exception as exc:
        log.warning("free_pool.counter_incr_failed err=%s", exc)
        return 0


async def _reset_underqualified(redis_client: Any) -> None:
    """Drop :data:`UNDERQUALIFIED_KEY` after a healthy round."""
    with contextlib.suppress(Exception):
        await redis_client.delete(UNDERQUALIFIED_KEY)


def _alert_sentry(consecutive: int, qualified: int) -> None:
    """Best-effort Sentry capture when the underqualified threshold trips.

    Silent when the SDK is missing -- the structured log line is the
    durable signal; Sentry is the push channel on top.
    """
    try:
        import sentry_sdk

        sentry_sdk.set_tag("free_pool.consecutive", consecutive)
        sentry_sdk.set_tag("free_pool.qualified", qualified)
        sentry_sdk.capture_message(
            (
                f"free pool underqualified for {consecutive} consecutive "
                f"rounds (qualified={qualified})"
            ),
            level="error",
        )
    except Exception as exc:
        log.debug("free_pool.sentry_skip err=%s", exc)


async def _resolve_redis_client(redis_client: Any | None) -> Any:
    """Return a connected Redis client or ``None`` when unreachable.

    When ``redis_client`` is ``None`` we fall back to the project-wide
    :data:`core.cache.redis_helper.cache` singleton -- the same handle
    every other maintenance job uses. Returns the underlying
    ``redis.asyncio.Redis`` so callers can use ``set/get/delete/incr``
    directly.
    """
    if redis_client is not None:
        return redis_client
    try:
        from core.cache.redis_helper import cache as _cache

        if not getattr(_cache, "connected", False):
            await _cache.connect()
        return _cache.client
    except Exception as exc:
        log.warning("free_pool.redis_unavailable err=%s", exc)
        return None


# ---------------------------------------------------------------------
# Public entry-points.
# ---------------------------------------------------------------------
async def run_free_pool_swap(
    *,
    redis_client: Any | None = None,
    discover_limit: int = _DISCOVER_LIMIT,
    trials_per_probe: int = 3,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    """Run one full discover + rank + atomic-swap round.

    Args:
        redis_client: ``redis.asyncio.Redis`` (or compatible
            fakeredis instance). ``None`` falls back to the shared
            cache singleton.
        discover_limit: Max candidates to feed into the ranker.
        trials_per_probe: How many times each probe runs per
            candidate. The spec pins 3.
        now: Clock override for deterministic tests; defaults to
            ``datetime.now(UTC)``.

    Returns:
        The JSON payload that landed in Redis when the round wrote;
        ``None`` when the round was skipped (lock contention, no
        Redis, OR catalog 5xx, or qualified < 3).
    """
    redis_client = await _resolve_redis_client(redis_client)
    if redis_client is None:
        log.warning("free_pool.skip reason=no_redis")
        return None

    acquired = await _try_acquire_lock(redis_client)
    if not acquired:
        log.info("free_pool.skip reason=lock_held")
        return None

    try:
        try:
            shortlist = await fetch_free_top_weekly(limit=discover_limit)
        except Exception as exc:
            log.warning(
                "free_pool.discover_failed err=%s exc_type=%s",
                exc,
                exc.__class__.__name__,
            )
            return None

        if not shortlist:
            log.warning("free_pool.discover_empty")
            return None

        rank: RankResult = await rank_pool(
            shortlist,
            trials_per_probe=trials_per_probe,
        )

        # Single source of truth for the per-round structured log.
        log.info(
            "free_pool.swap candidates=%d qualified=%d ranked=%s discarded=%s",
            rank.candidates_seen,
            rank.qualified_count,
            rank.slugs,
            [d["slug"] for d in rank.discarded],
        )

        if rank.qualified_count < _MIN_QUALIFIED:
            count = await _record_underqualified(redis_client)
            if count >= _UNDERQUALIFIED_THRESHOLD:
                _alert_sentry(count, rank.qualified_count)
                # Reset so the alert doesn't fire on every tick
                # afterwards -- the next bad streak re-trips at 3.
                await _reset_underqualified(redis_client)
            log.warning(
                "free_pool.underqualified qualified=%d threshold=%d streak=%d",
                rank.qualified_count,
                _MIN_QUALIFIED,
                count,
            )
            return None

        payload = _build_payload(
            rank,
            computed_at=now or datetime.now(UTC),
        )
        await _atomic_swap(redis_client, payload)
        await _reset_underqualified(redis_client)
        return payload
    finally:
        await _release_lock(redis_client)


def register_free_pool_job(scheduler: Any) -> Any:
    """Wire :func:`run_free_pool_swap` into ``scheduler``.

    Uses :class:`apscheduler.triggers.interval.IntervalTrigger` with
    ``hours=3, jitter=600`` so multiple replicas spread their tick
    across a 10-minute window -- the SETNX lock still guarantees
    exclusivity, but jitter keeps the OR catalog endpoint from being
    hit by N replicas simultaneously on cold boot.

    Args:
        scheduler: :class:`apscheduler.schedulers.asyncio.AsyncIOScheduler`
            (or compatible).

    Returns:
        The ``Job`` returned by ``add_job``.
    """
    from apscheduler.triggers.interval import IntervalTrigger

    return scheduler.add_job(
        run_free_pool_swap,
        trigger=IntervalTrigger(hours=3, jitter=600),
        id="free_pool_worker",
        replace_existing=True,
        coalesce=True,
        max_instances=1,
        # Free-pool refresh is best-effort; a 30-min misfire grace is
        # plenty -- a slip beyond that just falls back to the
        # hardcoded chain via the existing TTL expiry.
        misfire_grace_time=1800,
    )


__all__ = (
    "POOL_CACHE_KEY",
    "POOL_TTL_SECONDS",
    "UNDERQUALIFIED_KEY",
    "register_free_pool_job",
    "run_free_pool_swap",
)
