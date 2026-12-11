"""Structured per-process metrics stored in Redis (T-505 / MT-599).

State lives at ``hireex:proc:<name>:metrics`` (HASH for counters) and
``hireex:proc:<name>:latency_window`` (LIST for last 600 row-latency
samples in milliseconds). The endpoint reads the HASH; the scoring
worker writes via :func:`incr`, :func:`push_latency`, and
:func:`set_tokens_sample`.

MT-599: every writer + reader takes an optional ``user_id`` so the
counters are per-tenant. Pre-MT-599 a single ``<name>`` slot
aggregated every tenant's worker into one bucket — when one tenant's
runaway tick produced 10 K Tavily errors the panel said "Tavily is
down" even though every other tenant was fine. With ``user_id`` the
per-tenant key is ``hireex:proc:<name>:user:<uid>:metrics`` (and the
matching latency list at ``hireex:proc:<name>:user:<uid>:latency_window``);
the global rollup is computed at read-time by summing across the
``hireex:proc:<name>:user:*:metrics`` namespace, so the existing
admin widget keeps working without storing a separate aggregate key.
TTL on per-user keys is 24 h so a churning / idle tenant doesn't grow
the keyspace forever.

Key conventions are kept in lock-step with T-507 (which uses
``hireex:tool:<name>:metrics`` for tools):

* counters HASH fields:
  ``fetched``, ``scored``, ``duplicates``, ``off_topic``, ``failed``,
  ``cycles``, ``tokens_total``, ``retries``, ``errors``,
  ``tokens_total_at`` (unix ms, for deriving tokens/sec),
  ``tokens_total_sample`` (tokens_total snapshot at ``tokens_total_at``).
* ``started_at`` holds the epoch seconds the worker began; written once
  at :func:`reset`.

Every call is best-effort — a missing / slow Redis never blocks the
scoring path. Callers may invoke the sync ``reset_sync`` from non-async
contexts (``ProcManager.start``).
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from core.cache.redis_helper import cache as _cache

logger = logging.getLogger(__name__)

# Last 600 event samples are plenty for a 60 s rolling average at any
# realistic throughput (worst-case 10 req/s for 60 s == 600 samples).
LATENCY_WINDOW_MAX = 600

# MT-599: 24h TTL keeps per-tenant keys from growing the keyspace
# forever once a tenant goes idle / churns out. The ttl is refreshed
# on every write so an active tenant never ages out mid-session.
_PER_USER_TTL_SECONDS: int = 24 * 3600

# Strong refs to pending ``reset_sync`` tasks so the loop can't GC them
# mid-flight. Populated + drained inside ``reset_sync``; never grows
# without bound because ``add_done_callback`` pops each finished task.
_BACKGROUND_TASKS: set[asyncio.Task[None]] = set()


def counters_key(name: str, user_id: str | None = None) -> str:
    """Redis HASH key for the structured counters of proc ``name``.

    MT-599: when ``user_id`` is provided, the key is namespaced under
    ``user:<uid>`` so tenant counters don't collide. The non-user form
    remains for legacy single-tenant callers and is recomposed by the
    read path at rollup time.
    """
    if user_id:
        return f"hireex:proc:{name}:user:{user_id}:metrics"
    return f"hireex:proc:{name}:metrics"


def latency_key(name: str, user_id: str | None = None) -> str:
    """Redis LIST key for the rolling latency window of proc ``name``.

    MT-599: same per-user namespacing as :func:`counters_key`.
    """
    if user_id:
        return f"hireex:proc:{name}:user:{user_id}:latency_window"
    return f"hireex:proc:{name}:latency_window"


def _per_user_pattern(name: str) -> str:
    """Glob for SCAN-based rollup of per-user metrics (MT-599)."""
    return f"hireex:proc:{name}:user:*:metrics"


async def _get_client() -> Any | None:
    """Return the shared Redis client, connecting lazily if needed."""
    if _cache.client is None or not _cache.connected:
        try:
            await _cache.connect()
        except Exception as exc:  # connect is best-effort
            logger.debug("proc_metrics: redis connect failed (%s)", exc)
            return None
    return _cache.client if _cache.connected else None


async def reset(
    name: str,
    *,
    started_at: float | None = None,
    user_id: str | None = None,
) -> None:
    """Wipe the proc's counters + latency window and stamp ``started_at``.

    Called at worker start so every session reports session-scope totals.

    MT-599: ``user_id`` namespaces the keys per-tenant.
    """
    client = await _get_client()
    if client is None:
        return
    ts = float(started_at) if started_at is not None else time.time()
    ck = counters_key(name, user_id)
    lk = latency_key(name, user_id)
    try:
        # DEL is a single atomic call; wiping the hash + the list is two
        # round-trips. The small window in-between (hash gone, list lingering)
        # is acceptable — the worker hasn't written anything yet.
        await client.delete(ck, lk)
        await client.hset(
            ck,
            mapping={
                "started_at": str(ts),
                "tokens_total_at": str(int(ts * 1000)),
                "tokens_total_sample": "0",
            },
        )
        if user_id:
            # MT-599: refresh TTL on every reset so an active tenant
            # never ages out mid-session.
            await client.expire(ck, _PER_USER_TTL_SECONDS)
    except Exception as exc:  # metrics are best-effort
        logger.debug("proc_metrics.reset failed: %s", type(exc).__name__)


def reset_sync(
    name: str,
    *,
    started_at: float | None = None,
    user_id: str | None = None,
) -> None:
    """Fire-and-forget reset from a sync context (e.g. ``ProcManager.start``).

    Schedules :func:`reset` on the running loop when one exists; otherwise
    runs it on a fresh loop via :func:`asyncio.run`. Never raises.

    MT-599: ``user_id`` is forwarded so per-tenant keys can be reset.
    """
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        try:
            asyncio.run(reset(name, started_at=started_at, user_id=user_id))
        except Exception as exc:  # best-effort
            logger.debug("proc_metrics.reset_sync failed: %s", type(exc).__name__)
        return
    # Schedule as a background task on the running loop. We don't await —
    # ``ProcManager.start`` runs on the API event loop and must return the
    # Popen handle synchronously. Keep a reference on the loop so the
    # task isn't GC'd mid-flight.
    task = loop.create_task(
        reset(name, started_at=started_at, user_id=user_id),
    )
    _BACKGROUND_TASKS.add(task)
    task.add_done_callback(_BACKGROUND_TASKS.discard)


async def incr(
    name: str,
    field: str,
    amount: int = 1,
    *,
    user_id: str | None = None,
) -> None:
    """Atomic ``HINCRBY`` on the proc's counter hash.

    MT-599: ``user_id`` namespaces the increment per-tenant; refreshes
    the 24h TTL so active tenants never age out mid-session.
    """
    if amount == 0:
        return
    client = await _get_client()
    if client is None:
        return
    ck = counters_key(name, user_id)
    try:
        await client.hincrby(ck, field, amount)
        if user_id:
            await client.expire(ck, _PER_USER_TTL_SECONDS)
    except Exception as exc:  # metrics are best-effort
        logger.debug("proc_metrics.incr(%s, %s) failed: %s", name, field, exc)


async def push_latency(
    name: str,
    ms: int | float,
    *,
    user_id: str | None = None,
) -> None:
    """Push a single row-latency sample (ms) and trim to the last 600.

    MT-599: ``user_id`` namespaces the latency window per-tenant.
    """
    client = await _get_client()
    if client is None:
        return
    lk = latency_key(name, user_id)
    try:
        # LPUSH + LTRIM is a two-op window; accept the minor drift at
        # worker start (first few samples may briefly exceed the bound).
        await client.lpush(lk, str(int(ms)))
        await client.ltrim(lk, 0, LATENCY_WINDOW_MAX - 1)
        if user_id:
            await client.expire(lk, _PER_USER_TTL_SECONDS)
    except Exception as exc:  # metrics are best-effort
        logger.debug("proc_metrics.push_latency(%s) failed: %s", name, exc)


async def set_tokens_sample(
    name: str,
    tokens_total: int,
    *,
    user_id: str | None = None,
) -> None:
    """Capture a ``(tokens_total, timestamp_ms)`` sample for tokens/sec.

    We intentionally derive tokens/sec from two samples (``_sample`` and
    ``_at``) rather than a rolling window of every token delta: a single
    rate gauge over the last tick is both cheaper and smoother than a
    spiky per-event rate derived from the latency list.

    MT-599: ``user_id`` namespaces the sample per-tenant.
    """
    client = await _get_client()
    if client is None:
        return
    ck = counters_key(name, user_id)
    try:
        await client.hset(
            ck,
            mapping={
                "tokens_total_sample": str(int(tokens_total)),
                "tokens_total_at": str(int(time.time() * 1000)),
            },
        )
        if user_id:
            await client.expire(ck, _PER_USER_TTL_SECONDS)
    except Exception as exc:  # metrics are best-effort
        logger.debug("proc_metrics.set_tokens_sample(%s) failed: %s", name, exc)


def _to_int(raw: Any, default: int = 0) -> int:
    """Parse Redis bytes/str/None into an int, falling back to ``default``."""
    if raw is None:
        return default
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", errors="replace")
    try:
        return int(raw)
    except (TypeError, ValueError):
        try:
            return int(float(raw))
        except (TypeError, ValueError):
            return default


def _to_float(raw: Any, default: float | None = None) -> float | None:
    if raw is None:
        return default
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", errors="replace")
    try:
        return float(raw)
    except (TypeError, ValueError):
        return default


def _empty_snapshot(name: str) -> dict[str, Any]:
    """Shape returned when Redis is unreachable or the hash is missing."""
    return {
        "process": name,
        "started_at": None,
        "counters": {
            "fetched": 0,
            "scored": 0,
            "duplicates": 0,
            "off_topic": 0,
            "failed": 0,
            "cycles": 0,
        },
        "operational": {
            "tokens_total": 0,
            "tokens_per_sec_60s": 0.0,
            "retries": 0,
            "errors": 0,
            "avg_row_latency_ms_60s": 0,
        },
    }


async def snapshot(
    name: str,
    *,
    user_id: str | None = None,
) -> dict[str, Any]:
    """Read the current metrics for proc ``name`` as a structured dict.

    Returns :func:`_empty_snapshot` (all zeros, ``started_at=None``) when
    Redis is down or the hash has not been initialised yet, so the API
    surface stays the same across the proc lifecycle.

    MT-599: ``user_id`` reads the per-tenant key. Without ``user_id``,
    the read targets the legacy global key (kept for back-compat with
    older callers); operators wanting a "sum across tenants" rollup
    should call :func:`snapshot_global_rollup` instead.
    """
    client = await _get_client()
    if client is None:
        return _empty_snapshot(name)
    try:
        raw_counters: dict[Any, Any] = await client.hgetall(
            counters_key(name, user_id),
        )
        latency_raw: list[Any] = await client.lrange(
            latency_key(name, user_id),
            0,
            -1,
        )
    except Exception as exc:  # metrics are best-effort
        logger.debug("proc_metrics.snapshot failed: %s", type(exc).__name__)
        return _empty_snapshot(name)

    # Redis may return bytes keys depending on client config; normalise.
    counters: dict[str, Any] = {}
    for raw_k, raw_v in raw_counters.items():
        key = raw_k.decode() if isinstance(raw_k, (bytes, bytearray)) else str(raw_k)
        counters[key] = raw_v

    # No hash yet → pre-first-session; return all zeros.
    if not counters:
        return _empty_snapshot(name)

    started_at = _to_float(counters.get("started_at"))
    tokens_total = _to_int(counters.get("tokens_total"))

    # Derived tokens/sec from the two samples captured in set_tokens_sample.
    tokens_sample = _to_int(counters.get("tokens_total_sample"))
    tokens_at_ms = _to_int(counters.get("tokens_total_at"))
    tokens_per_sec = 0.0
    if tokens_at_ms > 0:
        now_ms = int(time.time() * 1000)
        # Cap the derivation window at 60 s so a long-idle proc reports 0,
        # not a stale spike from ten minutes ago.
        window_ms = max(1, min(60_000, now_ms - tokens_at_ms))
        delta = max(0, tokens_total - tokens_sample)
        tokens_per_sec = round((delta * 1000.0) / window_ms, 1)

    avg_latency_ms = 0
    if latency_raw:
        samples: list[int] = [_to_int(item) for item in latency_raw]
        if samples:
            avg_latency_ms = round(sum(samples) / len(samples))

    return {
        "process": name,
        "started_at": started_at,
        "counters": {
            "fetched": _to_int(counters.get("fetched")),
            "scored": _to_int(counters.get("scored")),
            "duplicates": _to_int(counters.get("duplicates")),
            "off_topic": _to_int(counters.get("off_topic")),
            "failed": _to_int(counters.get("failed")),
            "cycles": _to_int(counters.get("cycles")),
        },
        "operational": {
            "tokens_total": tokens_total,
            "tokens_per_sec_60s": tokens_per_sec,
            "retries": _to_int(counters.get("retries")),
            "errors": _to_int(counters.get("errors")),
            "avg_row_latency_ms_60s": avg_latency_ms,
        },
    }


async def snapshot_global_rollup(name: str) -> dict[str, Any]:
    """Sum every tenant's per-user counters into a global view (MT-599).

    The legacy global key is kept for back-compat (``user_id=None``
    writers still hit the un-suffixed key); this rollup walks every
    ``hireex:proc:<name>:user:*:metrics`` and returns a synthetic
    snapshot in the same shape as :func:`snapshot`. Operator dashboards
    that expect cluster-wide numbers can call this helper instead of
    reading a stored aggregate key.

    Latency averages are computed at the per-tenant scale (each
    tenant's window) and then averaged across tenants — the alternative
    (concatenating every tenant's window) blows past
    ``LATENCY_WINDOW_MAX`` and pulls the median toward whichever tenant
    is loudest. The dashboard only reads the count, so this is fine.

    Args:
        name: Proc name slug (e.g. ``"scoring"``).

    Returns:
        Dict in the same shape as :func:`snapshot`. ``started_at`` is
        the MIN of every per-tenant value (oldest active session).
    """
    client = await _get_client()
    if client is None:
        return _empty_snapshot(name)

    totals = _empty_snapshot(name)
    counters = totals["counters"]
    operational = totals["operational"]
    started_min: float | None = None
    avg_latencies: list[int] = []

    try:
        async for raw_key in client.scan_iter(
            match=_per_user_pattern(name),
            count=200,
        ):
            key = (
                raw_key.decode()
                if isinstance(raw_key, (bytes, bytearray))
                else str(raw_key)
            )
            try:
                raw_counters: dict[Any, Any] = await client.hgetall(key)
            except Exception:
                continue
            decoded: dict[str, Any] = {}
            for k, v in (raw_counters or {}).items():
                k_s = k.decode() if isinstance(k, (bytes, bytearray)) else str(k)
                decoded[k_s] = v
            if not decoded:
                continue

            for field in (
                "fetched",
                "scored",
                "duplicates",
                "off_topic",
                "failed",
                "cycles",
            ):
                counters[field] += _to_int(decoded.get(field))
            for field in ("tokens_total", "retries", "errors"):
                operational[field] += _to_int(decoded.get(field))

            tenant_started = _to_float(decoded.get("started_at"))
            if tenant_started is not None and (
                started_min is None or tenant_started < started_min
            ):
                started_min = tenant_started

            # Average per-tenant latencies (cheap derivation).
            list_key = key.replace(":metrics", ":latency_window")
            try:
                latency_raw = await client.lrange(list_key, 0, -1)
            except Exception:
                latency_raw = []
            samples = [_to_int(item) for item in latency_raw or []]
            if samples:
                avg_latencies.append(round(sum(samples) / len(samples)))
    except Exception as exc:
        logger.debug("proc_metrics.snapshot_global_rollup(%s) failed: %s", name, exc)

    operational["avg_row_latency_ms_60s"] = (
        round(sum(avg_latencies) / len(avg_latencies)) if avg_latencies else 0
    )
    totals["started_at"] = started_min
    return totals


__all__ = (
    "LATENCY_WINDOW_MAX",
    "counters_key",
    "incr",
    "latency_key",
    "push_latency",
    "reset",
    "reset_sync",
    "set_tokens_sample",
    "snapshot",
    "snapshot_global_rollup",
)
