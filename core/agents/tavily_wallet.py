"""Global Tavily wallet (MT-254).

The per-tick :class:`TickTavilyBudget` only caps a single coordinator's
in-flight calls. At 1k Pro tenants × 96 ticks/day × 20 calls/tick the
unbounded ceiling is ~1.92 M Tavily calls/day — well past the Pro tier
($30/mo for 4 k/day) and into runaway territory at $0.005/call list
price.

This module sits *above* the per-tick budget and enforces two limits in
Redis:

* A **global daily cap** (default ``4000``) shared across every
  coordinator — protects ops spend.
* A **per-user daily cap** (default ``50``) that prevents any single
  runaway coordinator from draining the global pool.

Implementation uses a single ``INCR``-with-``EXPIRE`` per call so the
wallet is durable across pod restarts and self-resets at midnight UTC
(daily TTL). The reset boundary is intentionally simple — the cost
model is per-day so a calendar-day wallet is easier to reason about
than a sliding window.

Best-effort by design: when Redis is unavailable the wallet allows the
call (degrades to the per-tick budget alone) — the agent must stay alive
even when the cache layer is degraded, and Tavily's own quota will
backstop runaway spend before it hits the wallet.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
import logging
import os
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from core.cache.redis_helper import RedisCache

logger = logging.getLogger(__name__)

_DEFAULT_GLOBAL_DAILY_CAP = 4000
_DEFAULT_USER_DAILY_CAP = 50

# MT-545: atomic two-counter gate — runs inside Redis so a transient
# error mid-script no longer leaves a phantom INCR on the per-user key.
# Returns ``[allowed, reason, global_used, user_used]``. ``user_used`` is
# ``-1`` when ``KEYS[2]`` is empty (anonymous caller / per-user gate
# disabled).
_WALLET_LUA = """
local user_cap = tonumber(ARGV[1])
local global_cap = tonumber(ARGV[2])
local ttl = tonumber(ARGV[3])

local g_used = redis.call('INCR', KEYS[1])
if g_used == 1 then redis.call('EXPIRE', KEYS[1], ttl) end
if global_cap > 0 and g_used > global_cap then
    redis.call('DECR', KEYS[1])
    return {0, 'global_budget_exhausted', g_used - 1, -1}
end

if KEYS[2] ~= '' and user_cap > 0 then
    local u_used = redis.call('INCR', KEYS[2])
    if u_used == 1 then redis.call('EXPIRE', KEYS[2], ttl) end
    if u_used > user_cap then
        redis.call('DECR', KEYS[1])
        redis.call('DECR', KEYS[2])
        return {0, 'user_budget_exhausted', g_used - 1, u_used - 1}
    end
    return {1, 'ok', g_used, u_used}
end

return {1, 'ok', g_used, -1}
"""


def _global_cap() -> int:
    raw = os.environ.get("HIREEX_TAVILY_GLOBAL_DAILY_CAP", "").strip()
    if not raw:
        return _DEFAULT_GLOBAL_DAILY_CAP
    try:
        return max(0, int(raw))
    except ValueError:
        return _DEFAULT_GLOBAL_DAILY_CAP


def _user_cap() -> int:
    raw = os.environ.get("HIREEX_TAVILY_USER_DAILY_CAP", "").strip()
    if not raw:
        return _DEFAULT_USER_DAILY_CAP
    try:
        return max(0, int(raw))
    except ValueError:
        return _DEFAULT_USER_DAILY_CAP


def _today_utc() -> str:
    """Return ``YYYY-MM-DD`` in UTC; the wallet bucket key suffix."""
    return datetime.now(UTC).strftime("%Y-%m-%d")


def _seconds_until_midnight_utc() -> int:
    """Return TTL (seconds) until the next UTC midnight, ≥ 60 floor."""
    now = datetime.now(UTC)
    now.replace(hour=0, minute=0, second=0, microsecond=0)
    # Roll forward one day; ``replace`` only resets time-of-day, so we
    # add 86_400 - elapsed-seconds-in-day to land exactly at next 00:00.
    elapsed = now.hour * 3600 + now.minute * 60 + now.second
    ttl = 86_400 - elapsed
    return max(60, int(ttl))


@dataclass(slots=True)
class WalletDecision:
    """Outcome of :func:`TavilyWallet.try_consume`.

    ``allowed`` reflects whether the caller should proceed with the
    Tavily call; ``reason`` carries a short tag for the audit log when
    the call was blocked. ``global_remaining`` / ``user_remaining``
    surface the post-decrement counters (best-effort) so the caller can
    log "1 of 4000 used" telemetry without a second round-trip.
    """

    allowed: bool
    reason: str
    global_remaining: int | None = None
    user_remaining: int | None = None


class TavilyWallet:
    """Global Redis-backed Tavily call wallet (MT-254).

    A single instance is process-wide; the coordinator imports the
    module-level :data:`tavily_wallet` singleton. Tests can construct
    their own instance with a stubbed cache.
    """

    __slots__ = ("_cache", "_global_cap", "_script", "_user_cap")

    def __init__(
        self,
        cache: RedisCache | None = None,
        *,
        global_cap: int | None = None,
        user_cap: int | None = None,
    ) -> None:
        # Local import to avoid a circular import at module load time
        # (``core.cache.redis_helper`` imports nothing heavy, but the
        # global cache singleton's connect() runs in the API lifespan).
        if cache is None:
            from core.cache.redis_helper import cache as _shared_cache

            cache = _shared_cache
        self._cache = cache
        self._global_cap = global_cap if global_cap is not None else _global_cap()
        self._user_cap = user_cap if user_cap is not None else _user_cap()
        # Lazily-registered Lua script; primed on first try_consume call.
        self._script = None

    @property
    def global_cap(self) -> int:
        return self._global_cap

    @property
    def user_cap(self) -> int:
        return self._user_cap

    async def try_consume(
        self,
        *,
        user_id: str | None,
    ) -> WalletDecision:
        """Reserve one Tavily call for ``user_id``; return the decision.

        MT-545: implemented as a single Redis-evaluated Lua script so the
        global + per-user INCRs and their cap rollbacks are atomic. The
        prior multi-step Python implementation could leak a "phantom"
        per-user INCR when Redis flapped between steps, locking tenants
        out for the rest of the day on calls that never actually fired.

        Best-effort: any Redis exception falls through to ``allowed=True``
        — the per-tick budget remains the safety floor, and the agent
        must stay alive even when the cache layer is degraded.
        """
        client = self._cache.client if self._cache.connected else None
        if client is None:
            return WalletDecision(allowed=True, reason="redis_unavailable")
        bucket = _today_utc()
        ttl = _seconds_until_midnight_utc()
        global_key = f"tavily_wallet:global:{bucket}"
        user_key = f"tavily_wallet:user:{user_id}:{bucket}" if user_id else ""

        try:
            if self._script is None:
                self._script = client.register_script(_WALLET_LUA)
            # Lua: KEYS=[global,user], ARGV=[user_cap, global_cap, ttl].
            raw = await self._script(
                keys=[global_key, user_key],
                args=[self._user_cap, self._global_cap, ttl],
            )
        except Exception as exc:
            logger.debug("tavily_wallet.lua_failed err=%s", exc)
            return WalletDecision(allowed=True, reason="redis_unavailable")

        # Lua return: [allowed, reason, global_used, user_used]. user_used
        # is -1 when the per-user gate is skipped.
        try:
            allowed = bool(int(raw[0]))
            reason = (
                raw[1].decode()
                if isinstance(raw[1], (bytes, bytearray))
                else str(raw[1])
            )
            g_used = int(raw[2])
            u_used = int(raw[3])
        except (TypeError, ValueError, IndexError) as exc:
            logger.warning(
                "tavily_wallet.unexpected_lua_reply raw=%r err=%s",
                raw,
                exc,
            )
            return WalletDecision(allowed=True, reason="redis_unavailable")

        global_remaining = (
            max(0, self._global_cap - g_used) if self._global_cap > 0 else None
        )
        user_remaining: int | None
        if user_key and self._user_cap > 0:
            user_remaining = max(0, self._user_cap - u_used) if u_used >= 0 else 0
        else:
            user_remaining = None
        if not allowed:
            # Reset the side that got rolled back so the surfaced
            # "remaining" is consistent with the failed reason.
            if reason == "global_budget_exhausted":
                global_remaining = 0
            elif reason == "user_budget_exhausted":
                user_remaining = 0
        return WalletDecision(
            allowed=allowed,
            reason=reason,
            global_remaining=global_remaining,
            user_remaining=user_remaining,
        )

    async def remaining(self) -> int | None:
        """Best-effort read of the global daily counter remaining.

        Returns ``None`` when Redis is unavailable so callers can render
        "—" instead of a misleading zero.
        """
        client = self._cache.client if self._cache.connected else None
        if client is None:
            return None
        try:
            raw = await client.get(f"tavily_wallet:global:{_today_utc()}")
            used = int(raw or 0)
        except Exception:
            return None
        return max(0, self._global_cap - used)


# Module-level singleton — shared across coordinators in a single
# process. Tests can rebind the slot or build a private instance.
tavily_wallet = TavilyWallet()


__all__ = ("TavilyWallet", "WalletDecision", "tavily_wallet")
