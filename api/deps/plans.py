"""FastAPI deps for plan + daily-cap gating (MT-08).

Two factories that return ``Depends``-callables:

* :func:`require_plan` — gate a route on a minimum plan slug. Returns
  ``402 Payment Required`` (NOT 403) when the caller is below the
  required tier. Body shape: ``{"detail": {"required_plan": str,
  "current_plan": str}}`` so the client can distinguish "needs upgrade"
  from "real auth failure" even if a proxy rewrites the status code.
* :func:`consume_cap` — pipeline-atomic ``INCR + EXPIRE`` against the
  Redis daily-cap counter. Returns ``429 Too Many Requests`` with a
  ``Retry-After`` header when the cap is exceeded.

The deps consume :mod:`core.billing.plans`, :mod:`core.billing.features`
and :mod:`core.billing.caps` so the *only* place gating decisions live
is the ``DEFAULT_PLANS`` + ``FEATURES`` constants. Per coding rule:
routes stay thin; gating is a dep, not bespoke if-blocks.

Replaces the empty ``require_plan`` stub in :mod:`api.deps.auth`.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Annotated

from fastapi import Depends, HTTPException, status

from api.deps.auth import get_current_user
from core.billing.caps import incr_today, seconds_until_midnight
from core.billing.features import FEATURES, resolve_cap_metric
from core.billing.plans import Plan, at_least
from core.cache.redis_helper import cache as _redis_cache
from core.db.models import User

# A FastAPI dep is a callable returning ``User`` (sync OR awaitable).
# We type-alias the factory return so call-sites can ``Depends(...)``
# the result without the noisy ``Annotated[User, Depends(...)]`` dance.
PlanDep = Callable[..., Awaitable[User]]


def require_plan(min_plan: Plan | str) -> PlanDep:
    """Return a ``Depends``-callable that gates by plan slug.

    Args:
        min_plan: The minimum plan slug (``Plan`` or raw string) needed
            to call the route. Lower tiers receive ``402``.

    Returns:
        An async dependency that resolves to the authenticated ``User``
        unchanged when the plan is sufficient.

    Raises (via the inner dep):
        HTTPException(402): Caller's plan is below ``min_plan``.

    Example:
        ``@router.post("/agent/start", dependencies=[Depends(require_plan("pro"))])``
    """
    required = Plan(min_plan) if not isinstance(min_plan, Plan) else min_plan

    async def _dep(
        user: Annotated[User, Depends(get_current_user)],
    ) -> User:
        if not at_least(user.plan, required):
            raise HTTPException(
                status_code=status.HTTP_402_PAYMENT_REQUIRED,
                detail={
                    "required_plan": required.value,
                    "current_plan": user.plan,
                },
            )
        return user

    return _dep


async def _redis_client() -> object | None:
    """Return the shared async Redis client (best-effort).

    Lazily ``connect()``s on first use so test suites that never reach
    a cap check don't pay the connection cost. Returns ``None`` when
    Redis is unreachable — :func:`consume_cap` then fails open and
    logs a warning via :mod:`core.billing.caps`.
    """
    if _redis_cache.client is None or not _redis_cache.connected:
        try:
            await _redis_cache.connect()
        except Exception:  # caps are best-effort — fail open
            return None
    return _redis_cache.client


def consume_cap(base_metric: str) -> PlanDep:
    """Return a ``Depends``-callable enforcing the daily cap on ``base_metric``.

    The metric is tier-resolved (``score.rescore`` + ``plus`` →
    ``score.rescore.plus``) before the lookup so the same call site
    naturally widens caps with the user's tier.

    Args:
        base_metric: The base feature_key (no ``.<plan>`` suffix).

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
        plan = Plan(user.plan)
        metric = resolve_cap_metric(base_metric, plan)
        row = FEATURES.get(metric, {})
        cap = row.get("daily_cap")
        # No cap configured (or unknown metric) → pass through.
        if cap is None:
            return user
        # Redis client lookup is lazy; ``user.timezone`` doesn't exist on
        # the User model in v1 (the ticket §10 migration adds it on a
        # later wave) — fall back to UTC. Override-safe: a future
        # ``users.timezone`` column will populate ``getattr`` cleanly.
        client = await _redis_client()
        if client is None:
            # Fail open — better to leak one expensive request than to
            # 500 the API on transient Redis. Caps will catch up on
            # next-call recovery.
            return user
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


__all__ = ["consume_cap", "require_plan"]
