"""FastAPI dep for the per-user daily counters.

:func:`consume_cap` returns a ``Depends``-callable that runs a
pipeline-atomic ``INCR + EXPIRE`` against the Redis daily counter and
answers ``429 Too Many Requests`` with a ``Retry-After`` header once the
caller is over the cap.

The caps come from :data:`core.limits.DAILY_CAPS`. They exist only for
capacity and abuse prevention and are the same for every user. Routes stay
thin; the check is a dep, not bespoke if-blocks.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Annotated

from fastapi import Depends, HTTPException, status

from api.deps.auth import get_current_user
from core.cache.redis_helper import cache as _redis_cache
from core.db.models import User
from core.limits import DAILY_CAPS, incr_today, seconds_until_midnight

# A FastAPI dep is a callable returning ``User`` (sync OR awaitable).
# We type-alias the factory return so call-sites can ``Depends(...)``
# the result without the noisy ``Annotated[User, Depends(...)]`` dance.
CapDep = Callable[..., Awaitable[User]]


async def _redis_client() -> object | None:
    """Return the shared async Redis client (best-effort).

    Lazily ``connect()``s on first use so test suites that never reach
    a cap check don't pay the connection cost. Returns ``None`` when
    Redis is unreachable — :func:`consume_cap` then fails open and
    logs a warning via :mod:`core.limits`.
    """
    if _redis_cache.client is None or not _redis_cache.connected:
        try:
            await _redis_cache.connect()
        except Exception:  # counters are best-effort — fail open
            return None
    return _redis_cache.client


def consume_cap(metric: str) -> CapDep:
    """Return a ``Depends``-callable enforcing the daily cap on ``metric``.

    Args:
        metric: A key of :data:`core.limits.DAILY_CAPS`. An unknown
            metric has no cap and passes through.

    Returns:
        Async dependency resolving to ``User`` on success.

    Raises (via the inner dep):
        HTTPException(429): When the post-INCR count exceeds the cap.
            Body: ``{"detail": {"metric", "cap", "used"}}``. Header:
            ``Retry-After: <seconds-until-local-midnight>``.

    Example:
        ``dependencies=[Depends(consume_cap("score.rescore"))]``
    """

    async def _dep(
        user: Annotated[User, Depends(get_current_user)],
    ) -> User:
        cap = DAILY_CAPS.get(metric)
        # No cap configured (unknown metric) → pass through.
        if cap is None:
            return user
        client = await _redis_client()
        if client is None:
            # Fail open — better to leak one expensive request than to
            # 500 the API on transient Redis. The counter catches up on
            # next-call recovery.
            return user
        # ``users.timezone`` does not exist on the User model; fall back
        # to UTC. ``getattr`` keeps this correct if the column is added.
        tz_name = getattr(user, "timezone", None)
        used = await incr_today(client, user.id, metric, tz_name=tz_name)
        if used > cap:
            retry_after = seconds_until_midnight(tz_name)
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail={"metric": metric, "cap": cap, "used": used},
                headers={"Retry-After": str(retry_after)},
            )
        return user

    return _dep


__all__ = ["consume_cap"]
