"""Per-tick / per-session budgets and Redis token-bucket rate limiting.

Implements the three independent budgets (wall, tokens, HTTP) checked by the
agent scheduler per §3.3 + §12 of the algorithm blueprint. On any ceiling hit
the offending task *kind* is paused for the rest of the tick; in-flight probes
always complete; remaining tasks stay on the heap for the next tick.

The Redis token-bucket (global + per-domain) gates every httpx call the
agent makes. Uses the existing ``redis.asyncio`` client exposed by
``core.cache.redis_helper.cache`` — no new pool.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import time
from typing import TYPE_CHECKING, Literal

import structlog

from core.agents.scheduler import TaskKind
from core.cache.redis_helper import cache as _cache

if TYPE_CHECKING:
    from redis.asyncio import Redis
    from redis.commands.core import AsyncScript

    from core.agents.config import AgentBudgets

log = structlog.get_logger(__name__)


# Lua script: atomic refill + take. Uses Redis's own TIME so all
# processes agree on the clock. ARGV[1] = capacity (int), ARGV[2] =
# refill_per_second (float). Stores ``tokens`` (float) and ``ts``
# (microseconds, int) on a hash. Returns 1 on take, 0 on empty bucket.
_TOKEN_BUCKET_LUA = """
local key = KEYS[1]
local capacity = tonumber(ARGV[1])
local refill_rate = tonumber(ARGV[2])
local ttl = tonumber(ARGV[3])

local time_result = redis.call('TIME')
local now_us = (tonumber(time_result[1]) * 1000000) + tonumber(time_result[2])

local tokens = tonumber(redis.call('HGET', key, 'tokens'))
local last_us = tonumber(redis.call('HGET', key, 'ts'))

if tokens == nil or last_us == nil then
  tokens = capacity
  last_us = now_us
else
  local elapsed = (now_us - last_us) / 1000000.0
  if elapsed > 0 then
    tokens = math.min(capacity, tokens + (elapsed * refill_rate))
    last_us = now_us
  end
end

local taken = 0
if tokens >= 1 then
  tokens = tokens - 1
  taken = 1
end

redis.call('HSET', key, 'tokens', tokens, 'ts', last_us)
redis.call('EXPIRE', key, ttl)

return taken
"""  # noqa: S105


class TokenBucket:
    """Async Redis token-bucket limiter.

    A single atomic Lua script performs refill + try-take on the server,
    so there is no race between read and mutation. Returns ``True`` when
    a token was taken, ``False`` on empty bucket.

    Degrades permissively (returns ``True``) when Redis is unreachable —
    the agent must keep running even if the cache layer is down,
    matching the pattern in ``core.cache.redis_helper.RedisCache``.

    Args:
        capacity: Default bucket capacity if the caller does not
            override per ``acquire`` call.
        refill_per_second: Default refill rate (tokens per second).
        client: Optional bound ``redis.asyncio.Redis`` client. When
            ``None``, ``acquire`` looks up ``core.cache.redis_helper.cache``
            at call time; if that also has no client, ``acquire`` returns
            ``True`` (permissive fallback).
    """

    def __init__(
        self,
        *,
        capacity: int,
        refill_per_second: float,
        client: Redis | None = None,
    ) -> None:
        self._capacity = int(max(1, capacity))
        self._refill_per_second = float(refill_per_second)
        self._client = client
        self._script: AsyncScript | None = None

    def _resolve_client(self) -> Redis | None:
        """Return the bound client or fall back to the global cache."""
        if self._client is not None:
            return self._client
        # Fall back to the shared RedisCache client. Connected or not,
        # returning the raw client lets ``acquire`` run the Lua script
        # and the outer ``except`` handles any transport fault.
        return _cache.client

    async def acquire(
        self,
        key: str,
        capacity: int | None = None,
        refill_per_second: float | None = None,
    ) -> bool:
        """Attempt to take one token atomically from ``key``.

        Args:
            key: Full Redis key; caller owns the prefix scheme.
            capacity: Override for this call; defaults to constructor
                value.
            refill_per_second: Override for this call; defaults to
                constructor value.

        Returns:
            ``True`` when a token was taken (or Redis is unavailable);
            ``False`` when the bucket is empty.
        """
        cap = int(max(1, capacity)) if capacity is not None else self._capacity
        rate = (
            float(refill_per_second)
            if refill_per_second is not None
            else self._refill_per_second
        )
        ttl = int(max(60, (cap / rate) * 2)) if rate > 0 else 60

        client = self._resolve_client()
        if client is None:
            log.debug("token_bucket.no_client", key=key)
            return True

        try:
            if self._script is None:
                self._script = client.register_script(_TOKEN_BUCKET_LUA)
            result = await self._script(keys=[key], args=[cap, rate, ttl])
            return int(result) == 1
        except Exception:
            # Permissive on any Redis fault — the budget layer is the
            # hard gate; the bucket is a best-effort smoother.
            log.warning("token_bucket.redis_error", key=key, exc_info=True)
            return True


# Backwards-compat alias — ``core/agents/__init__.py`` still re-exports
# ``RedisTokenBucket`` from the A-03 scaffold. A-14 reconciles the
# surface; this keeps both names live in the meantime.
RedisTokenBucket = TokenBucket


@dataclass
class TickBudget:
    """Three independent budgets + per-kind pauses for one scheduler tick.

    Constructed by :func:`make_tick_budget` at tick start. The scheduler
    calls ``allow(kind)`` before popping a task, ``charge_tokens(n,
    kind=...)`` after an LLM call returns, and ``charge_http(host=...)``
    before every ``httpx`` request. Between ticks the coordinator calls
    ``resume_all()`` to clear per-kind pauses.

    MT-593: ``user_id`` is the owning tenant for the bucket keys —
    tenant A's burst on ``careers.brkthr.com`` no longer drains tenant
    B's per-domain bucket. ``None`` keeps the legacy unscoped key shape
    so single-tenant tests / boot probes still work.

    Not thread-safe — the whole agent is single-event-loop per
    coding_rules. Async-safe under ``asyncio.gather`` because every
    mutating method takes ``self._lock`` (``asyncio.Lock``) and the
    check-then-mutate pair is performed under the lock.
    """

    wall_deadline_ts: float
    tokens_remaining: int
    http_remaining: int
    paused_kinds: set[TaskKind] = field(default_factory=set)
    bucket: TokenBucket | None = None
    per_domain_qps: float = 1.0
    global_qps: float = 20.0
    user_id: str | None = None
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    def time_remaining(self) -> float:
        """Return seconds until wall deadline; negative when exceeded."""
        return self.wall_deadline_ts - time.monotonic()

    def allow(self, kind: TaskKind) -> bool:
        """Composite gate: not paused and all three budgets positive."""
        return (
            kind not in self.paused_kinds
            and self.time_remaining() > 0
            and self.tokens_remaining > 0
            and self.http_remaining > 0
        )

    def allow_any_kind(self) -> bool:
        """Return ``True`` if at least one ``TaskKind`` is still allowed."""
        if self.time_remaining() <= 0:
            return False
        if self.tokens_remaining <= 0 or self.http_remaining <= 0:
            return False
        return any(k not in self.paused_kinds for k in TaskKind)

    async def charge_tokens(self, n: int, *, kind: TaskKind) -> bool:
        """Decrement ``n`` tokens if possible; else pause ``kind``.

        Atomic under ``self._lock``: either the full ``n`` is charged
        and ``True`` is returned, or nothing is charged, ``kind`` is
        added to ``paused_kinds``, and ``False`` is returned.
        """
        async with self._lock:
            if self.tokens_remaining - n < 0:
                self._pause_kind_locked(
                    kind,
                    reason="token_ceiling",
                    requested=n,
                )
                return False
            self.tokens_remaining -= n
            log.debug(
                "budget.charge_tokens",
                kind=kind.value,
                n=n,
                remaining=self.tokens_remaining,
            )
            return True

    async def charge_http(
        self,
        *,
        host: str,
        bucket: TokenBucket | None = None,
    ) -> bool:
        """Decrement HTTP counter + acquire global and per-domain buckets.

        Order: decrement local counter → acquire global bucket →
        acquire domain bucket. Any failure restores the counter under
        the same lock so the budget is never left half-charged. Bucket
        denial is rate-limit smoothing, not a ceiling hit — no kind is
        paused on bucket denial.

        MT-593: bucket keys are now tenant-scoped — pre-fix, a single
        tenant's burst on ``careers.brkthr.com`` drained the per-domain
        bucket and silently degraded every other tenant's coordinator on
        the same domain. ``self.user_id`` is None for the legacy
        single-tenant boot path, which keeps the unscoped keys for
        back-compat (and a global fairness check across tenants).
        """
        bkt = bucket if bucket is not None else self.bucket
        async with self._lock:
            if self.http_remaining <= 0:
                return False
            self.http_remaining -= 1

        if bkt is None:
            log.debug("budget.charge_http", host=host, remaining=self.http_remaining)
            return True

        global_cap = int(max(1, self.global_qps))
        domain_cap = int(max(1, self.per_domain_qps))
        # MT-593: per-tenant bucket prefix. Falls back to the legacy
        # global keys when no user_id is bound (legacy single-tenant).
        if self.user_id:
            global_key = f"agent:ratelimit:user:{self.user_id}:global"
            domain_key = f"agent:ratelimit:user:{self.user_id}:domain:{host}"
        else:
            global_key = "agent:ratelimit:global"
            domain_key = f"agent:ratelimit:domain:{host}"
        try:
            global_ok = await bkt.acquire(
                global_key,
                capacity=global_cap,
                refill_per_second=self.global_qps,
            )
            if not global_ok:
                async with self._lock:
                    self.http_remaining += 1
                return False
            domain_ok = await bkt.acquire(
                domain_key,
                capacity=domain_cap,
                refill_per_second=self.per_domain_qps,
            )
            if not domain_ok:
                async with self._lock:
                    self.http_remaining += 1
                return False
        except Exception:
            # Bucket layer is best-effort; swallow and keep the
            # counter decrement so the HTTP ceiling still enforces.
            log.warning(
                "budget.charge_http.bucket_error",
                host=host,
                exc_info=True,
            )

        log.debug("budget.charge_http", host=host, remaining=self.http_remaining)
        return True

    def pause_kind(self, kind: TaskKind, *, reason: str) -> None:
        """Mark ``kind`` paused for the rest of this tick."""
        if kind in self.paused_kinds:
            return
        self.paused_kinds.add(kind)
        log.info(
            "budget.pause_kind",
            kind=kind.value,
            reason=reason,
            tokens_left=self.tokens_remaining,
            http_left=self.http_remaining,
            wall_left=self.time_remaining(),
        )

    def _pause_kind_locked(
        self,
        kind: TaskKind,
        *,
        reason: str,
        requested: int | None = None,
    ) -> None:
        """Pause variant called from inside ``self._lock``."""
        if kind in self.paused_kinds:
            return
        self.paused_kinds.add(kind)
        log.info(
            "budget.pause_kind",
            kind=kind.value,
            reason=reason,
            requested=requested,
            tokens_left=self.tokens_remaining,
            http_left=self.http_remaining,
            wall_left=self.time_remaining(),
        )

    def resume_all(self) -> None:
        """Clear all per-kind pauses. Called by coordinator between ticks."""
        self.paused_kinds.clear()


def make_tick_budget(
    mode: Literal["daemon", "session"],
    config: AgentBudgets,
    *,
    redis_client: Redis | None = None,
    user_id: str | None = None,
) -> TickBudget:
    """Build a :class:`TickBudget` for ``mode`` from live ``config``.

    ``redis_client`` is optional so tests can pass a ``fakeredis`` handle
    or ``None``. Production callers (A-14 coordinator) pass
    ``cache.client`` from ``core.cache.redis_helper``. Reads the config
    freshly on every call so live TOML reloads take effect on the next
    tick without process restart.

    MT-593: ``user_id`` (when supplied by the coordinator) namespaces
    the per-domain + global token-bucket keys so one tenant's burst
    cannot starve another tenant's bucket on the same domain.
    """
    if mode == "daemon":
        wall_s = config.tick_wall_seconds
        tok = config.tick_token_ceiling
        http = config.tick_http_ceiling
    else:
        wall_s = config.session_wall_seconds
        tok = config.session_token_ceiling
        http = config.session_http_ceiling

    bucket = TokenBucket(
        capacity=int(max(1, config.global_qps)),
        refill_per_second=config.global_qps,
        client=redis_client,
    )
    return TickBudget(
        wall_deadline_ts=time.monotonic() + wall_s,
        tokens_remaining=tok,
        http_remaining=http,
        bucket=bucket,
        per_domain_qps=config.per_domain_qps,
        global_qps=config.global_qps,
        user_id=user_id,
    )


__all__ = (
    "RedisTokenBucket",
    "TickBudget",
    "TokenBucket",
    "make_tick_budget",
)
