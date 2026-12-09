"""Tool-call metrics decorator writing to a Redis hash (T-507, mirrors T-505).

Every instrumented async function increments a small set of counters on a
per-tool Redis hash (``hireex:tool:<name>:metrics``) so an operator can
answer "how many Tavily calls today? how many errors? p50 latency?"
without scraping Prometheus. The pattern mirrors T-505's
``hireex:proc:<name>:metrics`` hash — same namespace prefix, same
``last_called_at`` field, same 600-entry rolling latency window.

Zero-dependency on Prometheus (we already have Prometheus counters next
door in :mod:`core.agents.metrics`; this module is the operator-facing
"last N calls" surface, not the long-term timeseries). Every Redis
touch is best-effort: a missing / dead Redis degrades to a no-op so a
degraded cache can never take the tool path down.

Usage::

    @instrument("tavily.search")
    async def search(self, query: str, *, max_results: int = 10):
        ...

The decorator discovers the ``tokens_out`` hint from the return value
when it is a list (defaults to ``len(result)``); callers can override
the hint by returning a ``(value, tokens_out)`` tuple and decorating
with ``@instrument("name", tokens_out="explicit")``.

Hash fields written per call:

* ``calls``   — monotonic counter (HINCRBY 1)
* ``errors``  — monotonic counter, incremented on any raised exception
* ``tokens_out`` — monotonic counter (HINCRBY <hint>)
* ``last_called_at`` — ISO-8601 UTC timestamp
* ``latency_ms_p50`` — rolling median over the last 600 events
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
import contextlib
from datetime import UTC, datetime
from functools import wraps
import time
from typing import Any, ParamSpec, TypeVar

import structlog

from core.cache.redis_helper import cache as _cache

log = structlog.get_logger(__name__)

# Keep the window identical to T-505's ``hireex:proc:*:latency_window``
# (600 entries ~ last few minutes of steady traffic at ~1 qps) so
# operators who know one hash know both.
_LATENCY_WINDOW_SIZE: int = 600
_HASH_PREFIX: str = "hireex:tool"

# MT-599: 24h TTL on per-tenant keys so a churning / idle tenant doesn't
# grow the keyspace forever. Refreshed on every write so an active
# tenant never ages out mid-session.
_PER_USER_TTL_SECONDS: int = 24 * 3600

P = ParamSpec("P")
R = TypeVar("R")


def _metrics_hash_key(name: str, user_id: str | None = None) -> str:
    """Return the ``hireex:tool:<name>:metrics`` hash key.

    MT-599: when ``user_id`` is provided, the key is namespaced under
    ``user:<uid>`` so tenant counters don't collide. Without a user id,
    the legacy un-suffixed key is returned for back-compat.
    """
    if user_id:
        return f"{_HASH_PREFIX}:{name}:user:{user_id}:metrics"
    return f"{_HASH_PREFIX}:{name}:metrics"


def _latency_window_key(name: str, user_id: str | None = None) -> str:
    """Return the ``hireex:tool:<name>:latency_window`` list key.

    MT-599: same per-user namespacing as :func:`_metrics_hash_key`.
    """
    if user_id:
        return f"{_HASH_PREFIX}:{name}:user:{user_id}:latency_window"
    return f"{_HASH_PREFIX}:{name}:latency_window"


def _per_user_pattern(name: str) -> str:
    """Glob for SCAN-based rollup of per-user tool metrics (MT-599)."""
    return f"{_HASH_PREFIX}:{name}:user:*:metrics"


async def _write_success(
    tool_name: str,
    *,
    duration_ms: int,
    tokens_out: int,
    user_id: str | None = None,
) -> None:
    """Record a successful call; computes rolling p50 latency.

    Best-effort: any Redis fault is swallowed. The structured log mirror
    is left to the caller so each decorator wrap can label outcomes with
    its own tool name.

    MT-599: ``user_id`` namespaces the keys per-tenant; refreshes the
    24h TTL on every successful write.
    """
    client: Any = _cache.client
    if client is None:
        return
    hash_key = _metrics_hash_key(tool_name, user_id)
    window_key = _latency_window_key(tool_name, user_id)
    now_iso = datetime.now(tz=UTC).isoformat()
    try:
        await client.hincrby(hash_key, "calls", 1)
        if tokens_out > 0:
            await client.hincrby(hash_key, "tokens_out", tokens_out)
        await client.hset(hash_key, "last_called_at", now_iso)
        await client.lpush(window_key, str(duration_ms))
        await client.ltrim(window_key, 0, _LATENCY_WINDOW_SIZE - 1)
        p50 = await _compute_p50(client, window_key)
        if p50 is not None:
            await client.hset(hash_key, "latency_ms_p50", str(p50))
        if user_id:
            await client.expire(hash_key, _PER_USER_TTL_SECONDS)
            await client.expire(window_key, _PER_USER_TTL_SECONDS)
    except Exception as exc:
        log.debug(
            "agent.tool_metrics.write_success_failed",
            tool=tool_name,
            error=str(exc),
        )


async def _write_error(
    tool_name: str,
    *,
    user_id: str | None = None,
) -> None:
    """Record an error; every raise from the wrapped function hits here.

    MT-599: ``user_id`` namespaces the increment per-tenant.
    """
    client: Any = _cache.client
    if client is None:
        return
    hash_key = _metrics_hash_key(tool_name, user_id)
    try:
        await client.hincrby(hash_key, "errors", 1)
        await client.hset(
            hash_key,
            "last_error_at",
            datetime.now(tz=UTC).isoformat(),
        )
        if user_id:
            await client.expire(hash_key, _PER_USER_TTL_SECONDS)
    except Exception as exc:
        log.debug(
            "agent.tool_metrics.write_error_failed",
            tool=tool_name,
            error=str(exc),
        )


async def _compute_p50(client: Any, window_key: str) -> int | None:
    """Return the median of the current rolling window or ``None``."""
    try:
        raw = await client.lrange(window_key, 0, _LATENCY_WINDOW_SIZE - 1)
    except Exception:
        return None
    values: list[int] = []
    for entry in raw or []:
        try:
            values.append(
                int(entry.decode() if isinstance(entry, (bytes, bytearray)) else entry),
            )
        except (ValueError, TypeError):
            continue
    if not values:
        return None
    values.sort()
    return int(values[len(values) // 2])


def _count_tokens_out(result: Any) -> int:
    """Guess a ``tokens_out`` hint from ``result``.

    Returns ``len(result)`` when result is a list/tuple/str — Tavily's
    ``.search`` returns a list[WebSearchResult], and the caller cares
    about how many rows the call produced, not a byte count.
    """
    if result is None:
        return 0
    if isinstance(result, (list, tuple, str, bytes, dict, set)):
        try:
            return len(result)
        except TypeError:
            return 0
    return 0


def instrument(
    tool_name: str,
) -> Callable[[Callable[P, Awaitable[R]]], Callable[P, Awaitable[R]]]:
    """Decorate an async function so each call updates ``hireex:tool:<name>:metrics``.

    Args:
        tool_name: Short tool label (e.g. ``"tavily.search"``). Used as
            the Redis hash key suffix and the structlog event label.

    Returns:
        A decorator that wraps an async function; the wrapped function's
        signature and return type are preserved.
    """

    def _decorator(
        func: Callable[P, Awaitable[R]],
    ) -> Callable[P, Awaitable[R]]:
        @wraps(func)
        async def _wrapped(*args: P.args, **kwargs: P.kwargs) -> R:
            started = time.perf_counter()
            try:
                result = await func(*args, **kwargs)
            except Exception:
                await _write_error(tool_name)
                raise
            duration_ms = int((time.perf_counter() - started) * 1000)
            tokens_out = _count_tokens_out(result)
            await _write_success(
                tool_name,
                duration_ms=duration_ms,
                tokens_out=tokens_out,
            )
            return result

        return _wrapped

    return _decorator


async def read_metrics(
    tool_name: str,
    *,
    user_id: str | None = None,
) -> dict[str, Any]:
    """Return the current ``hireex:tool:<name>:metrics`` hash as a dict.

    Every field is decoded; numeric fields (``calls``, ``errors``,
    ``tokens_out``, ``latency_ms_p50``) are coerced to ``int``. Returns
    an empty dict when Redis is unavailable or the hash is missing.
    Used by the ``/agent/tools/<name>/metrics`` route.

    MT-599: ``user_id`` reads the per-tenant key. For a sum-across-tenants
    rollup, call :func:`read_metrics_global_rollup`.
    """
    client: Any = _cache.client
    if client is None:
        return {}
    try:
        raw = await client.hgetall(_metrics_hash_key(tool_name, user_id))
    except Exception as exc:
        log.debug(
            "agent.tool_metrics.read_failed",
            tool=tool_name,
            error=str(exc),
        )
        return {}
    out: dict[str, Any] = {}
    for key, value in (raw or {}).items():
        k = key.decode() if isinstance(key, (bytes, bytearray)) else str(key)
        v = value.decode() if isinstance(value, (bytes, bytearray)) else str(value)
        if k in {"calls", "errors", "tokens_out", "latency_ms_p50"}:
            try:
                out[k] = int(v)
            except ValueError:
                out[k] = 0
        else:
            out[k] = v
    return out


async def read_metrics_global_rollup(tool_name: str) -> dict[str, Any]:
    """Sum every tenant's per-user counters into a global view (MT-599).

    Walks ``hireex:tool:<name>:user:*:metrics`` via SCAN and adds the
    numeric fields. ``last_called_at`` / ``last_error_at`` use the MAX
    across tenants (the most recent activity); ``latency_ms_p50`` is
    averaged across tenants because we don't store enough state to
    re-derive a true global p50.

    Args:
        tool_name: Tool slug (e.g. ``"tavily.search"``).

    Returns:
        Dict in the same shape as :func:`read_metrics`. Empty dict when
        Redis is unavailable or no per-tenant rows exist.
    """
    client: Any = _cache.client
    if client is None:
        return {}
    totals: dict[str, Any] = {
        "calls": 0,
        "errors": 0,
        "tokens_out": 0,
    }
    p50s: list[int] = []
    last_called: str | None = None
    last_error: str | None = None
    try:
        async for raw_key in client.scan_iter(
            match=_per_user_pattern(tool_name),
            count=200,
        ):
            try:
                raw = await client.hgetall(raw_key)
            except Exception:
                continue
            decoded: dict[str, Any] = {}
            for k, v in (raw or {}).items():
                k_s = k.decode() if isinstance(k, (bytes, bytearray)) else str(k)
                v_s = v.decode() if isinstance(v, (bytes, bytearray)) else str(v)
                decoded[k_s] = v_s
            if not decoded:
                continue
            for field in ("calls", "errors", "tokens_out"):
                with contextlib.suppress(ValueError):
                    totals[field] += int(decoded.get(field, 0) or 0)
            try:
                p50_val = int(decoded.get("latency_ms_p50") or 0)
                if p50_val > 0:
                    p50s.append(p50_val)
            except ValueError:
                pass
            for field, dest in (
                ("last_called_at", "last_called"),
                ("last_error_at", "last_error"),
            ):
                ts = decoded.get(field)
                if ts:
                    if dest == "last_called" and (
                        last_called is None or ts > last_called
                    ):
                        last_called = ts
                    elif dest == "last_error" and (
                        last_error is None or ts > last_error
                    ):
                        last_error = ts
    except Exception as exc:
        log.debug(
            "agent.tool_metrics.rollup_failed",
            tool=tool_name,
            error=str(exc),
        )
        return {}
    if p50s:
        totals["latency_ms_p50"] = round(sum(p50s) / len(p50s))
    if last_called:
        totals["last_called_at"] = last_called
    if last_error:
        totals["last_error_at"] = last_error
    return totals


async def reset_metrics(
    tool_name: str,
    *,
    user_id: str | None = None,
) -> None:
    """Drop the metrics hash + latency window for ``tool_name``.

    Used by tests and operator "reset counters" actions. No-ops when
    Redis is unavailable.

    MT-599: ``user_id`` resets the per-tenant key.
    """
    client: Any = _cache.client
    if client is None:
        return
    try:
        await client.delete(
            _metrics_hash_key(tool_name, user_id),
            _latency_window_key(tool_name, user_id),
        )
    except Exception as exc:
        log.debug(
            "agent.tool_metrics.reset_failed",
            tool=tool_name,
            error=str(exc),
        )


__all__ = (
    "instrument",
    "read_metrics",
    "read_metrics_global_rollup",
    "reset_metrics",
)
