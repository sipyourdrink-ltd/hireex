"""Redis daily-cap counter TTL recycler (MT-13).

Sweeps ``hireex:cap:*`` and force-expires keys whose TTL has drifted
past the legitimate end-of-day-UTC + 1h window. Production keys land
with a TTL pegged to the user's local end-of-day (see
:func:`core.billing.caps.seconds_until_midnight`); a key that survives
past 26h has either lost its TTL or was set by a buggy code path. The
recycler force-expires it within 60 s.

Idempotent — running the recycler twice in a row is a no-op once the
first pass has fixed any orphans, since healthy keys carry a valid
short TTL.

Algorithm:

  1. ``SCAN MATCH hireex:cap:* COUNT 500`` (never ``KEYS`` — production-safe).
  2. For each key, ``TTL key``. If ``TTL == -1`` (no TTL) **or**
     ``TTL > 86400 + 3600`` (>27h) → ``EXPIRE key 60``.
  3. Counter ``rows_touched`` = number of keys force-expired.
"""

from __future__ import annotations

from dataclasses import dataclass
import logging
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import redis.asyncio as aioredis  # type: ignore[import-not-found]

log = logging.getLogger(__name__)

# Match shape: ``hireex:cap:{user_id}:{yyyy-mm-dd}:{metric}``.
_SCAN_MATCH: str = "hireex:cap:*"
_SCAN_COUNT: int = 500

# Hard ceiling on legitimate TTL — end-of-day-UTC (24h) + 1h slack.
_MAX_HEALTHY_TTL_SECONDS: int = 86_400 + 3_600

# Burn-in window for keys that overshoot the ceiling. 60s is short
# enough that the orphan disappears within a minute and long enough
# that an in-flight INCR + EXPIRE can still race-tie cleanly.
_FORCE_EXPIRE_SECONDS: int = 60


@dataclass(slots=True)
class CapRecycleStats:
    """Result of a single :func:`recycle_caps` pass."""

    keys_scanned: int = 0
    rows_touched: int = 0


async def recycle_caps(client: aioredis.Redis) -> CapRecycleStats:
    """Scan ``hireex:cap:*`` and force-expire keys with bad TTLs.

    Args:
        client: Connected ``redis.asyncio.Redis`` instance.

    Returns:
        :class:`CapRecycleStats` reporting the scan size and the count
        of force-expired keys.
    """
    stats = CapRecycleStats()
    async for raw_key in client.scan_iter(match=_SCAN_MATCH, count=_SCAN_COUNT):
        stats.keys_scanned += 1
        key = raw_key.decode() if isinstance(raw_key, (bytes, bytearray)) else raw_key
        try:
            ttl = await client.ttl(key)
        except Exception as exc:
            log.warning("caps.recycle.ttl_failed key=%s err=%s", key, exc)
            continue

        if ttl == -1 or ttl > _MAX_HEALTHY_TTL_SECONDS:
            log.warning(
                "caps.recycle.force_expire key=%s observed_ttl=%s",
                key,
                ttl,
            )
            try:
                await client.expire(key, _FORCE_EXPIRE_SECONDS)
                stats.rows_touched += 1
            except Exception as exc:
                log.warning(
                    "caps.recycle.expire_failed key=%s err=%s",
                    key,
                    exc,
                )
    log.info(
        "caps.recycle_done keys_scanned=%d rows_touched=%d",
        stats.keys_scanned,
        stats.rows_touched,
    )
    return stats


__all__ = ("CapRecycleStats", "recycle_caps")
