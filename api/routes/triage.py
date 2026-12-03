"""Triage health surface (MT-803).

Two endpoints power the user-visible pipeline-health pill on ``/today``:

* ``GET /triage/pipeline-status`` — read-only snapshot the
  ``pipeline-status-pill`` polls every 30 s. Returns:

  * ``last_cycle_at`` — newest ``maintenance_runs`` row where
    ``name='ingest'`` (the supervisor-recorded ingest tick).
  * ``last_insert_at`` — newest ``job_listings.created_at`` so a
    cycle that ran but landed zero rows still reads as "amber".
  * ``new_today_count`` — count of ``job_scores`` rows the caller
    received since *their* local-time midnight (TZ taken from a
    ``tz`` query string; defaults to UTC). The caller is the only
    audience that sees this count, so we scope to ``user_id``.
  * ``per_source_24h`` — ``{source: count}`` dict over
    ``job_listings`` rows ingested in the rolling last 24 h.
  * ``health`` — ``green`` / ``amber`` / ``red`` per the green/amber
    /red rule below.

  The rule (frozen by the ticket):

  * green — last cycle ≤ 30 min AND last insert ≤ 2 h.
  * amber — last cycle ≤ 90 min (cycle ran recently even if no
    fresh rows landed).
  * red   — last cycle > 2 h (or no cycle at all).

  We compute the verdict server-side so the pill never has to
  reason about wall-clock skew.

* ``POST /triage/refresh`` — fire-and-forget enqueue of an
  immediate per-user discovery+ingest tick. Rate-limited per plan
  via a Redis daily counter on key
  ``triage:refresh:{user_id}:{YYYY-MM-DD}`` (UTC date — we don't
  need TZ-aware roll-over for the fairness budget). Free 1/day,
  Plus 5/day, Pro unlimited. Over-cap returns 429 with
  ``Retry-After`` set to seconds-until-UTC-midnight.

When ``_DISPATCH_AVAILABLE`` is False the route answers 503 before
it touches the daily quota.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
import logging
from typing import Annotated, Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from api.dependencies import DBDep
from api.deps import auth as _auth_deps
from api.deps.auth import get_current_user
from api.routes.posting_fields import (
    forbid_llm_during_impersonation as _fallback_forbid_llm,
)
from core.cache.redis_helper import cache as _redis_cache
from core.db.models import User
from core.discovery.dispatch import (
    DiscoveryQueueError,
    dispatch as _default_dispatch,
    dispatch_async,
)

forbid_llm_during_impersonation = getattr(
    _auth_deps,
    "forbid_llm_during_impersonation",
    _fallback_forbid_llm,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/triage", tags=["triage"])

# Public symbol kept for compatibility with monkeypatch-based tests.
dispatch = _default_dispatch

# Kill switch kept from the stub era: while False, every refresh answers
# 503 before the daily quota is consumed. The discovery dispatcher above
# provides the enqueue path, so it is on by default.
_DISPATCH_AVAILABLE: bool = True


# Health-rule thresholds (frozen by ticket §Acceptance §1).
_GREEN_CYCLE_MAX_SECONDS: int = 30 * 60
_GREEN_INSERT_MAX_SECONDS: int = 2 * 3600
_AMBER_CYCLE_MAX_SECONDS: int = 90 * 60
_RED_CYCLE_MIN_SECONDS: int = 2 * 3600

# Rate-limit caps per plan (frozen by ticket §Implement §2).
_REFRESH_CAPS: dict[str, int | None] = {
    "free": 1,
    "plus": 5,
    "pro": None,  # unlimited
}

# Job name routed to the worker: the per-user discovery+ingest loop
# (excluded-pending-rewrite: no runner executes it in this tree).
_REFRESH_JOB_NAME: str = "agent.run_user_tick"


class PipelineStatus(BaseModel):
    """Frozen response shape — see ticket §Server contract."""

    last_cycle_at: datetime | None = None
    last_insert_at: datetime | None = None
    new_today_count: int = 0
    per_source_24h: dict[str, int] = Field(default_factory=dict)
    health: str = "red"


class RefreshAccepted(BaseModel):
    """Body for the 202 envelope on ``POST /triage/refresh``."""

    run_id: str
    used: int
    cap: int | None
    enqueued_at: datetime


def _resolve_tz(raw: str | None) -> ZoneInfo:
    """Return a :class:`ZoneInfo` for ``raw`` or fall back to UTC.

    Args:
        raw: User-supplied IANA TZ name (e.g. ``Europe/London``).
            ``None`` or empty string returns UTC. Unknown names
            also fall back to UTC with a structured warning so the
            client never 500s on a paste error.
    """
    if not raw:
        return ZoneInfo("UTC")
    try:
        return ZoneInfo(raw)
    except ZoneInfoNotFoundError:
        logger.warning("triage.unknown_tz tz=%r — falling back to UTC", raw)
        return ZoneInfo("UTC")


def _today_midnight_utc(tz: ZoneInfo) -> datetime:
    """Return the user's local-today midnight as a UTC instant."""
    now_local = datetime.now(tz)
    midnight_local = datetime.combine(
        now_local.date(),
        datetime.min.time(),
        tzinfo=tz,
    )
    return midnight_local.astimezone(UTC)


def _classify_health(
    *,
    now: datetime,
    last_cycle_at: datetime | None,
    last_insert_at: datetime | None,
) -> str:
    """Apply the green/amber/red rule from the ticket.

    Args:
        now: Wall-clock reference; threaded so unit tests can pin it.
        last_cycle_at: Newest ``maintenance_runs`` row name='ingest'.
        last_insert_at: Newest ``job_listings.created_at``.

    Returns:
        ``"green"`` | ``"amber"`` | ``"red"``.
    """
    if last_cycle_at is None:
        return "red"
    cycle_age = (now - last_cycle_at).total_seconds()
    if cycle_age >= _RED_CYCLE_MIN_SECONDS:
        return "red"
    insert_age = (
        (now - last_insert_at).total_seconds()
        if last_insert_at is not None
        else float("inf")
    )
    if (
        cycle_age <= _GREEN_CYCLE_MAX_SECONDS
        and insert_age <= _GREEN_INSERT_MAX_SECONDS
    ):
        return "green"
    if cycle_age <= _AMBER_CYCLE_MAX_SECONDS:
        return "amber"
    # Cycle ran in the last 2 h but past the amber 90-min window —
    # treat as amber (still recent enough to be "refreshing-ish")
    # rather than green (which requires fresh inserts).
    return "amber"


async def _fetch_last_cycle_at(session: AsyncSession) -> datetime | None:
    """Newest ``maintenance_runs`` row where ``name='ingest'``."""
    try:
        row = await session.execute(
            text(
                "SELECT MAX(started_at) AS ts FROM maintenance_runs "
                "WHERE name = 'ingest'",
            ),
        )
    except Exception as exc:
        logger.info("triage.last_cycle_query_failed err=%s", exc)
        return None
    ts = row.scalar()
    if ts is None:
        return None
    return ts if ts.tzinfo else ts.replace(tzinfo=UTC)


async def _fetch_last_insert_at(session: AsyncSession) -> datetime | None:
    """Newest ``job_listings.created_at``."""
    try:
        row = await session.execute(
            text("SELECT MAX(created_at) AS ts FROM job_listings"),
        )
    except Exception as exc:
        logger.info("triage.last_insert_query_failed err=%s", exc)
        return None
    ts = row.scalar()
    if ts is None:
        return None
    return ts if ts.tzinfo else ts.replace(tzinfo=UTC)


async def _fetch_new_today_count(
    session: AsyncSession,
    *,
    user_id: str,
    since_utc: datetime,
) -> int:
    """Caller-scoped ``job_scores`` rows created since ``since_utc``."""
    try:
        row = await session.execute(
            text(
                "SELECT COUNT(*) AS n FROM job_scores "
                "WHERE user_id = :uid AND created_at >= :since",
            ),
            {"uid": user_id, "since": since_utc},
        )
    except Exception as exc:
        logger.info("triage.new_today_query_failed err=%s", exc)
        return 0
    return int(row.scalar() or 0)


async def _fetch_per_source_24h(session: AsyncSession) -> dict[str, int]:
    """Inserts grouped by source over the rolling last 24 h."""
    try:
        result = await session.execute(
            text(
                "SELECT source, COUNT(*) AS n FROM job_listings "
                "WHERE created_at >= now() - INTERVAL '24 hours' "
                "GROUP BY source ORDER BY source",
            ),
        )
    except Exception as exc:
        logger.info("triage.per_source_query_failed err=%s", exc)
        return {}
    return {
        str(r["source"]): int(r["n"])
        for r in result.mappings().all()
        if r["source"] is not None
    }


@router.get("/pipeline-status", response_model=PipelineStatus)
async def pipeline_status(
    user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, DBDep],
    tz: str | None = Query(
        default=None,
        description="IANA TZ name for 'today' window (e.g. Europe/London).",
        max_length=64,
    ),
) -> PipelineStatus:
    """Return the snapshot the pipeline-status-pill consumes.

    Args:
        user: Authenticated caller; ``new_today_count`` scopes to
            their ``job_scores`` rows so a tenant cannot count
            another tenant's deliveries.
        session: Per-request async session. Reads only — no writes.
        tz: Optional IANA TZ name. Unknown / missing → UTC.

    Returns:
        :class:`PipelineStatus` populated per the frozen contract.

    The four reads run concurrently so the pill stays under one
    DB round-trip end-to-end on a healthy box.
    """
    user_tz = _resolve_tz(tz)
    since_utc = _today_midnight_utc(user_tz)

    (
        last_cycle_at,
        last_insert_at,
        new_today_count,
        per_source_24h,
    ) = await asyncio.gather(
        _fetch_last_cycle_at(session),
        _fetch_last_insert_at(session),
        _fetch_new_today_count(
            session,
            user_id=str(user.id),
            since_utc=since_utc,
        ),
        _fetch_per_source_24h(session),
    )

    health = _classify_health(
        now=datetime.now(UTC),
        last_cycle_at=last_cycle_at,
        last_insert_at=last_insert_at,
    )

    return PipelineStatus(
        last_cycle_at=last_cycle_at,
        last_insert_at=last_insert_at,
        new_today_count=new_today_count,
        per_source_24h=per_source_24h,
        health=health,
    )


# --------------------------------------------------------------------------- #
# POST /triage/refresh — Redis-counted, plan-gated.
# --------------------------------------------------------------------------- #


def _refresh_counter_key(user_id: str, *, day: str) -> str:
    """Compose the Redis key for today's counter (UTC date)."""
    return f"triage:refresh:{user_id}:{day}"


def _seconds_until_utc_midnight(now: datetime) -> int:
    """Seconds remaining until the next UTC midnight (lower-bounded 1)."""
    tomorrow = (now + timedelta(days=1)).date()
    midnight = datetime.combine(tomorrow, datetime.min.time(), tzinfo=UTC)
    return max(1, int((midnight - now).total_seconds()))


async def _ensure_redis_client() -> Any | None:
    """Return the shared async Redis client or ``None`` (best-effort)."""
    if _redis_cache.client is None or not _redis_cache.connected:
        try:
            await _redis_cache.connect()
        except Exception:
            return None
    return _redis_cache.client


async def _consume_refresh_quota(
    user_id: str,
    *,
    cap: int | None,
    now: datetime,
) -> tuple[int, int]:
    """Atomic ``INCR + EXPIRE``; raise 429 when the cap is exceeded.

    Args:
        user_id: Caller UUID (string form).
        cap: Plan-resolved daily cap; ``None`` means unlimited.
        now: Wall-clock; threaded so tests pin midnight rollover.

    Returns:
        ``(used, retry_after)`` where ``retry_after`` is seconds
        until UTC midnight when the cap is breached, otherwise 0.

    Notes:
        Redis fails open — when the client is unavailable we let
        the request through with ``used=0``. Better to leak one
        refresh than to brick the pill on a transient Redis blip.
    """
    if cap is None:
        return 0, 0
    client = await _ensure_redis_client()
    if client is None:
        return 0, 0
    day = now.astimezone(UTC).date().isoformat()
    key = _refresh_counter_key(user_id, day=day)
    ttl = _seconds_until_utc_midnight(now)
    try:
        async with client.pipeline(transaction=False) as pipe:
            pipe.incr(key)
            pipe.expire(key, ttl)
            results = await pipe.execute()
    except Exception as exc:
        logger.warning(
            "triage.refresh_counter_failed user=%s err=%s",
            user_id,
            exc,
        )
        return 0, 0
    used = int(results[0]) if results else 0
    if used > cap:
        return used, ttl
    return used, 0


@router.post(
    "/refresh",
    response_model=RefreshAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    # The queued agent tick runs model calls on the user's own key.
    dependencies=[Depends(forbid_llm_during_impersonation)],
)
async def refresh(
    user: Annotated[User, Depends(get_current_user)],
    session: Annotated[AsyncSession, DBDep],
) -> RefreshAccepted:
    """Enqueue an immediate per-user ingest tick (rate-limited).

    Free users: 1/day. Plus: 5/day. Pro: unlimited. Over-cap
    returns 429 with ``Retry-After`` (seconds until UTC midnight)
    so the pill can show a "try again tomorrow" hint.

    While ``_DISPATCH_AVAILABLE`` is False the route returns 503
    before the quota check, so a refresh that cannot run does not
    spend the caller's daily budget.
    """
    if not _DISPATCH_AVAILABLE:
        logger.error(
            "triage.refresh_unavailable user=%s",
            user.id,
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="refresh enqueue failed",
        )
    plan = (user.plan or "free").lower()
    cap = _REFRESH_CAPS.get(plan, _REFRESH_CAPS["free"])
    now = datetime.now(UTC)
    used, retry_after = await _consume_refresh_quota(
        str(user.id),
        cap=cap,
        now=now,
    )
    if retry_after > 0:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={
                "error": "refresh_rate_limited",
                "cap": cap,
                "used": used,
                "plan": plan,
            },
            headers={"Retry-After": str(retry_after)},
        )

    try:
        if dispatch is _default_dispatch:
            # The request session carries the caller's RLS context
            # (stamped by ``get_current_user``); the discovery tables
            # force RLS, so the attempt is written through it.
            run_id = await dispatch_async(
                _REFRESH_JOB_NAME,
                user.id,
                None,
                session=session,
            )
        else:
            run_id = await asyncio.to_thread(
                dispatch,
                _REFRESH_JOB_NAME,
                user.id,
                None,
            )
    except DiscoveryQueueError as exc:
        logger.exception(
            "triage.refresh_enqueue_failed user=%s",
            user.id,
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="refresh enqueue failed",
        ) from exc

    return RefreshAccepted(
        run_id=run_id,
        used=used,
        cap=cap,
        enqueued_at=now,
    )


__all__ = ["PipelineStatus", "RefreshAccepted", "router"]
