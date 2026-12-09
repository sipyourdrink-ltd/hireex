"""Redis daily-cap counters (MT-08).

Key shape ``hireex:cap:{user_id}:{yyyy-mm-dd}:{metric}`` — the
``yyyy-mm-dd`` segment is computed in the user's timezone (stale or
absent → ``UTC``) so a Tokyo user's day rolls at their local
midnight, not server UTC.

Atomicity contract (per ticket rule 7):

    pipeline:
        INCR key
        EXPIRE key  ttl  (set on every call — cheap; equivalent to
                          "set TTL on first INCR" for our purposes
                          since EXPIRE is idempotent and refresh-safe).

The combined ``INCR + EXPIRE`` ships in a single ``redis.asyncio``
pipeline so the counter cannot leak past midnight. The first ``INCR``
sets the TTL; subsequent ones refresh it to the same wall-clock end-of-
day, which is acceptable: the next-day key is keyed on a different
``yyyy-mm-dd`` and therefore fresh.

Redis errors fail open (return ``0``) with a structured-log warning —
the cap models attempted expensive work; a degraded Redis must not
brick the whole API.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import logging
from typing import TYPE_CHECKING
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

if TYPE_CHECKING:
    import redis.asyncio as aioredis  # type: ignore[import-not-found]

log = logging.getLogger(__name__)

# Key prefix is the only knob worth pinning at module level — every
# layer (caps + sweepers + the Prefect cross-check from ticket §Risks)
# must agree on the same shape.
_KEY_PREFIX: str = "hireex:cap"

# Hard upper bound on the TTL we will ever push to Redis. Caps a worst-
# case mis-computed timezone (e.g. an `Etc/GMT-14` weirdness) at ~26 h.
_MAX_TTL_SECONDS: int = 26 * 3600


def _tzinfo_for(tz_name: str | None) -> ZoneInfo:
    """Return the ``ZoneInfo`` for ``tz_name``, falling back to UTC."""
    if not tz_name:
        return ZoneInfo("UTC")
    try:
        return ZoneInfo(tz_name)
    except ZoneInfoNotFoundError:
        log.warning("caps.unknown_timezone tz=%r — falling back to UTC", tz_name)
        return ZoneInfo("UTC")


def cap_key(user_id: UUID | str, metric: str, *, tz_name: str | None = None) -> str:
    """Compose the Redis key for ``(user_id, today_local, metric)``.

    Args:
        user_id:  ``users.id`` UUID (or its string repr).
        metric:   The fully-resolved metric (post-``resolve_cap_metric``).
        tz_name:  IANA TZ name from ``users.timezone``; ``None`` → UTC.

    Returns:
        ``hireex:cap:{user_id}:{yyyy-mm-dd}:{metric}``.
    """
    tz = _tzinfo_for(tz_name)
    today = datetime.now(tz).date().isoformat()
    return f"{_KEY_PREFIX}:{user_id}:{today}:{metric}"


def seconds_until_midnight(tz_name: str | None = None) -> int:
    """Seconds until the next local midnight in ``tz_name`` (or UTC)."""
    tz = _tzinfo_for(tz_name)
    now = datetime.now(tz)
    tomorrow = (now + timedelta(days=1)).date()
    midnight = datetime.combine(tomorrow, datetime.min.time(), tzinfo=tz)
    delta = int((midnight - now).total_seconds())
    return max(1, min(delta, _MAX_TTL_SECONDS))


async def incr_today(
    client: aioredis.Redis,
    user_id: UUID | str,
    metric: str,
    *,
    tz_name: str | None = None,
) -> int:
    """Atomic ``INCR`` + ``EXPIRE`` for today's cap key.

    Uses a Redis pipeline so the two commands ship together. ``EXPIRE``
    is a no-op idempotent refresh on subsequent calls; the first
    ``INCR`` stamps the TTL, so the counter never leaks past local
    midnight.

    Args:
        client:   Connected ``redis.asyncio.Redis`` instance.
        user_id:  User UUID (or its str form).
        metric:   Already-resolved metric key.
        tz_name:  IANA TZ name; default UTC.

    Returns:
        The post-INCR value (1, 2, …). On Redis errors returns ``0`` so
        callers fail open — better to leak one expensive request than
        to brick the API on a transient Redis hiccup.
    """
    key = cap_key(user_id, metric, tz_name=tz_name)
    ttl = seconds_until_midnight(tz_name)
    try:
        # ``redis.asyncio`` pipelines auto-execute on ``__aexit__``;
        # ``transaction=False`` is fine here because INCR + EXPIRE are
        # both idempotent w.r.t. concurrent writes (INCR is the
        # atomicity primitive; EXPIRE only refreshes the same TTL).
        async with client.pipeline(transaction=False) as pipe:
            pipe.incr(key)
            pipe.expire(key, ttl)
            results = await pipe.execute()
    except Exception as exc:  # caps are best-effort — fail open, never raise
        log.warning(
            "caps.incr_failed user_id=%s metric=%s err=%s",
            user_id,
            metric,
            exc,
        )
        return 0
    # ``results`` is ``[int, bool]``; the INCR result is index 0.
    return int(results[0])


async def get_today(
    client: aioredis.Redis,
    user_id: UUID | str,
    metric: str,
    *,
    tz_name: str | None = None,
) -> int:
    """Read the current counter without incrementing.

    Used by ``GET /auth/session`` to surface ``caps_remaining`` on the
    client. Redis errors return ``0`` (fail-open / no-cap-known).
    """
    key = cap_key(user_id, metric, tz_name=tz_name)
    try:
        raw = await client.get(key)
    except Exception as exc:
        log.warning(
            "caps.get_failed user_id=%s metric=%s err=%s",
            user_id,
            metric,
            exc,
        )
        return 0
    if raw is None:
        return 0
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode()
    try:
        return int(raw)
    except (TypeError, ValueError):
        return 0


__all__ = ["cap_key", "get_today", "incr_today", "seconds_until_midnight"]
