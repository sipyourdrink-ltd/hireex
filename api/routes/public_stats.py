"""Public marketing stats — no auth required (MT-25).

Exposes a single endpoint used by the public pricing/login pages:

* ``GET /public/stats/signup-count-week`` — count of new users in the
  last 7 days, rounded to the nearest 10 when the raw count is < 50 to
  avoid awkward "1 person set up Hireex this week" phrasing. Cached 1 h
  in the shared :class:`api.cache.TTLCache`.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from api.cache import TTLCache
from api.dependencies import DBDep

router = APIRouter(prefix="/public/stats", tags=["public"])

# 1-hour TTL — this number changes slowly and is marketing copy, not
# a live metric. The endpoint is public so we keep the cache aggressive.
_SIGNUP_CACHE: TTLCache = TTLCache(ttl_seconds=3600)
_SIGNUP_CACHE_KEY = "signup_count_week"


class SignupCountWeekResponse(BaseModel):
    """Body of ``GET /public/stats/signup-count-week``."""

    count: int
    generated_at: str


def _round_for_display(n: int) -> int:
    """Round to nearest 10 when count is small to avoid embarrassing phrasing.

    Args:
        n: Raw signup count.

    Returns:
        Rounded count — nearest 10 when n < 50, verbatim otherwise.
    """
    if n < 50:
        return max(10, round(n / 10) * 10)
    return n


@router.get("/signup-count-week")
async def get_signup_count_week(
    session: Annotated[AsyncSession, DBDep],
) -> SignupCountWeekResponse:
    """Return the count of new users in the last 7 days.

    Public, no-auth endpoint. The raw DB count is rounded to the nearest
    10 when below 50 to avoid awkward low-count phrasing on the pricing
    page. Cached 1 hour; no personal data is exposed.

    Args:
        session: Per-request async DB session from :func:`api.dependencies.get_db`.

    Returns:
        ``{ count: <int>, generated_at: <iso8601> }``
    """
    cached, hit = _SIGNUP_CACHE.get(_SIGNUP_CACHE_KEY)
    if hit and isinstance(cached, dict):
        return SignupCountWeekResponse(**cached)

    now = datetime.now(tz=UTC)
    result = await session.execute(
        text(
            "SELECT COUNT(*) FROM users WHERE created_at > NOW() - '7 days'::interval",
        ),
    )
    raw = int(result.scalar() or 0)
    count = _round_for_display(raw)

    payload = SignupCountWeekResponse(
        count=count,
        generated_at=now.isoformat(),
    )
    _SIGNUP_CACHE.set(_SIGNUP_CACHE_KEY, payload.model_dump(mode="json"))
    return payload


__all__ = ["router"]
