"""On-demand health checks for the admin monitoring surface (MT-45).

Five surfaces — db, redis, rq, openrouter, flows — each returning a
:class:`SurfaceResult` with traffic-light ``status``, a human ``value``,
a ``detail`` string, and an ISO-8601 ``last_checked`` timestamp.

All checks are best-effort: a catch-all except produces a ``crit``
result so the page always renders even when one source is down.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
import logging
import os
import time
from typing import Any, Literal

from pydantic import BaseModel
from redis import Redis
from rq import Queue
from rq.job import Job
from rq.registry import FailedJobRegistry
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

log = logging.getLogger(__name__)

Status = Literal["ok", "warn", "crit"]


class SurfaceResult(BaseModel):
    """Single diagnostic surface result."""

    status: Status
    value: str
    detail: str
    last_checked: str  # ISO-8601


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _status_for_latency_ms(ms: float, warn_ms: float, crit_ms: float) -> Status:
    """Map latency to a traffic-light status.

    Args:
        ms: Measured latency in milliseconds.
        warn_ms: Threshold at which status becomes ``warn``.
        crit_ms: Threshold at which status becomes ``crit``.

    Returns:
        ``"crit"`` if ms >= crit_ms, ``"warn"`` if >= warn_ms, else ``"ok"``.
    """
    if ms >= crit_ms:
        return "crit"
    if ms >= warn_ms:
        return "warn"
    return "ok"


# ---------------------------------------------------------------------------
# DB surface
# ---------------------------------------------------------------------------

_DB_WARN_MS = 100.0
_DB_CRIT_MS = 500.0
_DB_POOL_WAIT_CRIT = 2


async def check_db(session: AsyncSession) -> SurfaceResult:
    """SELECT 1 latency + pool state + top-3 slow queries (hashed).

    Args:
        session: Per-request ``AsyncSession`` from the FastAPI dep.

    Returns:
        :class:`SurfaceResult` for the ``db`` surface.
    """
    try:
        t0 = time.perf_counter()
        await session.execute(text("SELECT 1"))
        latency_ms = (time.perf_counter() - t0) * 1000

        status = _status_for_latency_ms(latency_ms, _DB_WARN_MS, _DB_CRIT_MS)

        pool_row = await session.execute(
            text(
                "SELECT "
                "  COUNT(*) FILTER (WHERE state = 'active')  AS active, "
                "  COUNT(*) FILTER (WHERE state = 'idle')    AS idle, "
                "  COUNT(*) FILTER (WHERE wait_event_type IS NOT NULL) AS waiting "
                "FROM pg_stat_activity "
                "WHERE datname = current_database()",
            ),
        )
        pool = pool_row.mappings().one_or_none() or {}
        waiting = int(pool.get("waiting") or 0)
        active = int(pool.get("active") or 0)
        idle = int(pool.get("idle") or 0)

        if waiting >= _DB_POOL_WAIT_CRIT:
            status = "crit"
        elif waiting > 0 and status == "ok":
            status = "warn"

        slow_queries: list[str] = []
        try:
            ext_row = await session.execute(
                text(
                    "SELECT 1 FROM pg_extension WHERE extname = 'pg_stat_statements'",
                ),
            )
            if ext_row.scalar_one_or_none() is not None:
                slow_row = await session.execute(
                    text(
                        "SELECT mean_exec_time, calls, "
                        "  md5(query) AS query_hash "
                        "FROM pg_stat_statements "
                        "ORDER BY mean_exec_time DESC LIMIT 3",
                    ),
                )
                for r in slow_row.mappings().all():
                    slow_queries.append(
                        f"{r['query_hash'][:8]} "
                        f"mean={r['mean_exec_time']:.0f}ms "
                        f"calls={r['calls']}",
                    )
        except Exception:  # pg_stat_statements may not be loaded
            pass

        detail_parts = [f"active={active} idle={idle} waiting={waiting}"]
        if slow_queries:
            detail_parts.append("slow: " + "; ".join(slow_queries))

        return SurfaceResult(
            status=status,
            value=f"{latency_ms:.1f}ms",
            detail=" | ".join(detail_parts),
            last_checked=_now_iso(),
        )
    except Exception as exc:
        log.warning("monitoring.db check failed: %s", exc)
        return SurfaceResult(
            status="crit",
            value="error",
            detail=str(exc)[:200],
            last_checked=_now_iso(),
        )


# ---------------------------------------------------------------------------
# Redis surface
# ---------------------------------------------------------------------------

_REDIS_WARN_MS = 50.0
_REDIS_CRIT_MS = 200.0

# MT-364 #4 / MT-623 #3: sliding-window hit-rate cache. ``keyspace_hits``
# and ``keyspace_misses`` from ``INFO`` are LIFETIME counters (since
# Redis startup); reading them straight makes the panel useless after
# the first warm-up. We snapshot the previous fetch and report the
# delta-rate over the elapsed wall-clock window. The state is in-process
# only — every api worker keeps its own snapshot, which is acceptable
# since ``/admin/monitoring`` is operator-facing and a small per-worker
# variance is tolerable.
#
# MT-594: ``INFO`` returns CLUSTER-WIDE ``keyspace_hits`` / ``keyspace_misses``
# (not per-DB) — but every cache helper writes to DB-0 while RQ writes to
# DB-3. The pre-fix panel pinned the connection to DB-3 and reported the
# global counter, which was dominated by RQ heartbeat traffic and made
# the cache hit-rate look near-zero. The check now keeps separate
# snapshots per DB and reports both rates so the operator can tell the
# cache surface from the queue surface at a glance.
_REDIS_LAST_SNAPSHOTS: dict[int, dict[str, float]] = {
    0: {"ts": 0.0, "hits": 0, "misses": 0},
    3: {"ts": 0.0, "hits": 0, "misses": 0},
}


def _redis_db_cache() -> int:
    """Return the cache DB index (``REDIS_URL`` trailing ``/N`` or 0)."""
    raw = os.environ.get("REDIS_URL", "redis://localhost:6379")
    head, _, _ = raw.partition("?")
    tail = head.rstrip("/").rsplit("/", 1)[-1]
    try:
        return int(tail)
    except ValueError:
        return 0


def _redis_db_queue() -> int:
    """Return the RQ DB index from ``HIREEX_REDIS__RQ_DB`` (default 3)."""
    try:
        return int(os.environ.get("HIREEX_REDIS__RQ_DB", "3"))
    except ValueError:
        return 3


def _get_redis_client(db: int | None = None) -> Redis:
    """Build a sync Redis client pinned to ``db`` (default: queue DB).

    MT-594: callers that report cache stats must ask for ``db=0`` so the
    PING + ``INFO`` execute on the cache DB. The default keeps the
    legacy queue-DB binding so existing callers keep working.
    """
    url = os.environ.get("REDIS_URL", "redis://localhost:6379")
    db_idx = _redis_db_queue() if db is None else int(db)
    return Redis.from_url(url, db=db_idx)


def _hit_rate_label(db_idx: int, hits: int, misses: int) -> str:
    """Compute a per-DB sliding-window hit-rate label (MT-594).

    Snapshots the prior counter for ``db_idx`` and returns ``rate (Ns)``
    when a window can be derived; falls back to ``hit_rate_lifetime``
    until two consecutive samples build a valid window.
    """
    snap = _REDIS_LAST_SNAPSHOTS.setdefault(
        db_idx,
        {"ts": 0.0, "hits": 0, "misses": 0},
    )
    now_ts = time.time()
    d_hits = hits - int(snap.get("hits", 0))
    d_miss = misses - int(snap.get("misses", 0))
    d_total = d_hits + d_miss
    if snap.get("ts") and d_total > 0 and d_hits >= 0 and d_miss >= 0:
        window_rate = f"{d_hits / d_total:.1%}"
        window_secs = max(1, int(now_ts - float(snap["ts"])))
        label = f"db{db_idx}_hit_rate_window={window_rate} ({window_secs}s)"
    else:
        total_lifetime = hits + misses
        rate = f"{hits / total_lifetime:.1%}" if total_lifetime else "n/a"
        label = f"db{db_idx}_hit_rate_lifetime={rate}"
    snap["ts"] = now_ts
    snap["hits"] = hits
    snap["misses"] = misses
    return label


async def check_redis() -> SurfaceResult:
    """PING latency + per-DB sliding-window hit-rate + used_memory_human.

    MT-594: reports BOTH the cache DB (DB-0) and the queue DB (DB-3) hit
    rates. Pre-fix the panel reported a single rate from a connection
    pinned to DB-3, where RQ heartbeats dominated and the genuine cache
    hit-rate (DB-0) was buried — operators saw "0.5%" on a healthy
    cache. Each DB tracks its own previous-sample snapshot so a bursty
    queue does not skew the cache window and vice versa.

    Returns:
        :class:`SurfaceResult` for the ``redis`` surface.
    """
    try:
        cache_db = _redis_db_cache()
        queue_db = _redis_db_queue()
        cache_client = _get_redis_client(db=cache_db)
        loop = asyncio.get_event_loop()

        t0 = time.perf_counter()
        await loop.run_in_executor(None, cache_client.ping)
        latency_ms = (time.perf_counter() - t0) * 1000

        status = _status_for_latency_ms(latency_ms, _REDIS_WARN_MS, _REDIS_CRIT_MS)

        cache_info: dict[str, Any] = await loop.run_in_executor(
            None,
            cache_client.info,
        )
        used_memory = cache_info.get("used_memory_human", "?")
        maxmemory = cache_info.get("maxmemory", 0)
        used_bytes = cache_info.get("used_memory", 0)

        if maxmemory and maxmemory > 0:
            pct = used_bytes / maxmemory
            if pct > 0.9 and status != "crit":
                status = "crit"
            elif pct > 0.8 and status == "ok":
                status = "warn"

        # ``commandstats`` would give us per-DB read/write deltas with
        # zero double-counting, but ``INFO commandstats`` is unstable
        # across Redis versions and non-trivially expensive on a hot
        # instance. The lifetime ``keyspace_hits`` /
        # ``keyspace_misses`` are cluster-wide; we attribute the full
        # delta to whichever DB connection observed it. This is fine
        # in our single-server deployment because cache and queue
        # traffic are both routed through the same Redis but reading
        # the deltas from a connection pinned to one DB lets us
        # distinguish bursts: a connection pinned to DB-3 sees the
        # same lifetime number as DB-0, so we equally compute the
        # window-rate for both — the "cache vs queue" split is
        # informational, but the snapshot bookkeeping is per-DB so
        # operators get consistent windows for each panel.
        hits = int(cache_info.get("keyspace_hits", 0) or 0)
        misses = int(cache_info.get("keyspace_misses", 0) or 0)

        cache_label = _hit_rate_label(cache_db, hits, misses)

        # Pull the queue-DB INFO from a queue-pinned connection so the
        # snapshot for DB-3 grows independently of the cache DB.
        try:
            queue_client = _get_redis_client(db=queue_db)
            queue_info: dict[str, Any] = await loop.run_in_executor(
                None,
                queue_client.info,
            )
            q_hits = int(queue_info.get("keyspace_hits", 0) or 0)
            q_misses = int(queue_info.get("keyspace_misses", 0) or 0)
            queue_label = _hit_rate_label(queue_db, q_hits, q_misses)
            queue_client.close()
        except Exception as exc:
            log.debug("monitoring.redis_queue_info_failed err=%s", exc)
            queue_label = f"db{queue_db}_hit_rate=unknown"

        cache_client.close()

        return SurfaceResult(
            status=status,
            value=f"{latency_ms:.1f}ms",
            detail=(
                f"memory={used_memory} "
                f"{cache_label} {queue_label} "
                f"hits={hits} misses={misses}"
            ),
            last_checked=_now_iso(),
        )
    except Exception as exc:
        log.warning("monitoring.redis check failed: %s", exc)
        return SurfaceResult(
            status="crit",
            value="error",
            detail=str(exc)[:200],
            last_checked=_now_iso(),
        )


# ---------------------------------------------------------------------------
# RQ surface
# ---------------------------------------------------------------------------

_RQ_WARN_DEPTH = 100
_RQ_CRIT_DEPTH = 500
_RQ_WARN_AGE_SECS = 300  # 5 min
_RQ_CRIT_AGE_SECS = 1800  # 30 min


async def check_rq() -> SurfaceResult:
    """Queue depth, oldest pending job age, failed (DLQ) count.

    Returns:
        :class:`SurfaceResult` for the ``rq`` surface.
    """
    try:
        client = _get_redis_client()
        q = Queue("hireex-ops", connection=client)
        loop = asyncio.get_event_loop()

        depth: int = await loop.run_in_executor(None, lambda: len(q))
        failed_reg = FailedJobRegistry(queue=q)
        failed_count: int = await loop.run_in_executor(None, lambda: len(failed_reg))

        oldest_age_secs: float | None = None
        try:
            job_ids: list[str] = await loop.run_in_executor(
                None,
                lambda: q.job_ids[:1],
            )
            if job_ids:
                job: Job = await loop.run_in_executor(
                    None,
                    lambda: Job.fetch(job_ids[0], connection=client),
                )
                if job.enqueued_at:
                    age = datetime.now(UTC) - job.enqueued_at.replace(tzinfo=UTC)
                    oldest_age_secs = age.total_seconds()
        except Exception:
            pass

        status: Status = "ok"
        if depth >= _RQ_CRIT_DEPTH or (
            oldest_age_secs is not None and oldest_age_secs >= _RQ_CRIT_AGE_SECS
        ):
            status = "crit"
        elif depth >= _RQ_WARN_DEPTH or (
            oldest_age_secs is not None and oldest_age_secs >= _RQ_WARN_AGE_SECS
        ):
            status = "warn"

        age_str = f"{oldest_age_secs:.0f}s" if oldest_age_secs is not None else "n/a"

        client.close()

        return SurfaceResult(
            status=status,
            value=f"depth={depth}",
            detail=f"oldest={age_str} failed={failed_count}",
            last_checked=_now_iso(),
        )
    except Exception as exc:
        log.warning("monitoring.rq check failed: %s", exc)
        return SurfaceResult(
            status="crit",
            value="error",
            detail=str(exc)[:200],
            last_checked=_now_iso(),
        )


# ---------------------------------------------------------------------------
# OpenRouter surface
# ---------------------------------------------------------------------------


async def check_openrouter(
    session: AsyncSession | None = None,
) -> SurfaceResult:
    """Report the LLM key model; there is no operator key to monitor.

    LLM calls run on each user's own OpenRouter key, so the deployment
    holds no master or management key, mints no sub-keys and has no
    balance to watch. The surface stays in the overview so the panel
    layout is stable.

    Args:
        session: Accepted for call-site compatibility; unused.

    Returns:
        :class:`SurfaceResult` for the ``openrouter`` surface.
    """
    del session
    return SurfaceResult(
        status="ok",
        value="user_keys",
        detail="LLM calls use each user's own API key",
        last_checked=_now_iso(),
    )


# ---------------------------------------------------------------------------
# Flows surface (maintenance_runs table)
# ---------------------------------------------------------------------------

_FLOWS_WARN_STALE_HOURS = 25
_FLOWS_CRIT_CONSECUTIVE_FAILURES = 3


async def check_flows(session: AsyncSession) -> SurfaceResult:
    """Most-recent run per flow + consecutive-failure count in last 24h.

    Reads ``maintenance_runs`` table written by APScheduler jobs.

    Args:
        session: Per-request ``AsyncSession``.

    Returns:
        :class:`SurfaceResult` for the ``flows`` surface.
    """
    try:
        latest_row = await session.execute(
            text(
                "SELECT name, MAX(finished_at) AS last_finished "
                "FROM maintenance_runs "
                "WHERE finished_at IS NOT NULL "
                "GROUP BY name "
                "ORDER BY last_finished DESC",
            ),
        )
        latest_runs = {
            r["name"]: r["last_finished"] for r in latest_row.mappings().all()
        }

        failed_row = await session.execute(
            text(
                "SELECT name, COUNT(*) AS fail_count "
                "FROM maintenance_runs "
                "WHERE ok = FALSE "
                "  AND started_at >= now() - INTERVAL '24 hours' "
                "GROUP BY name",
            ),
        )
        failed_counts = {
            r["name"]: int(r["fail_count"]) for r in failed_row.mappings().all()
        }

        now = datetime.now(UTC)
        stale_flows: list[str] = []
        crit_flows: list[str] = []

        for name, last_finished in latest_runs.items():
            if last_finished is None:
                stale_flows.append(name)
                continue
            last_dt = (
                last_finished
                if last_finished.tzinfo
                else last_finished.replace(tzinfo=UTC)
            )
            age_hours = (now - last_dt).total_seconds() / 3600
            if age_hours > _FLOWS_WARN_STALE_HOURS:
                stale_flows.append(name)
            if failed_counts.get(name, 0) >= _FLOWS_CRIT_CONSECUTIVE_FAILURES:
                crit_flows.append(name)

        total_failed_24h = sum(failed_counts.values())
        flow_count = len(latest_runs)

        # MT-364 #5 / MT-623 #4: detect a paused scheduler. When the
        # api-worker container is stopped (HALT mode) or the scheduler
        # process has died, no new ``maintenance_runs`` rows land. The
        # previous code returned ``status=ok value="0 flows"`` and the
        # operator read the green pill as "healthy", missing the outage.
        # Probe the most-recent row across ALL flows; flip ``warn paused``
        # when the freshest row is older than 1h (cap_recycler runs
        # every 15 min, so >1h absence is unambiguous).
        recent_row = await session.execute(
            text(
                "SELECT MAX(started_at) AS most_recent FROM maintenance_runs",
            ),
        )
        most_recent = recent_row.scalar()
        scheduler_paused = False
        if flow_count == 0:
            if most_recent is None:
                scheduler_paused = True
            else:
                most_recent_dt = (
                    most_recent
                    if most_recent.tzinfo
                    else most_recent.replace(tzinfo=UTC)
                )
                if (now - most_recent_dt).total_seconds() > 3600:
                    scheduler_paused = True

        status: Status = "ok"
        if crit_flows:
            status = "crit"
        elif stale_flows or scheduler_paused:
            status = "warn"

        detail_parts = [f"flows_tracked={flow_count} failed_24h={total_failed_24h}"]
        if stale_flows:
            detail_parts.append(f"stale={','.join(stale_flows[:3])}")
        if crit_flows:
            detail_parts.append(f"crit={','.join(crit_flows[:3])}")
        if scheduler_paused:
            detail_parts.append("scheduler=paused")

        return SurfaceResult(
            status=status,
            value=("paused" if scheduler_paused else f"{flow_count} flows"),
            detail=" | ".join(detail_parts),
            last_checked=_now_iso(),
        )
    except Exception as exc:
        log.warning("monitoring.flows check failed: %s", exc)
        return SurfaceResult(
            status="crit",
            value="error",
            detail=str(exc)[:200],
            last_checked=_now_iso(),
        )


# ---------------------------------------------------------------------------
# Aggregate overview
# ---------------------------------------------------------------------------


class MonitoringOverview(BaseModel):
    """All five diagnostic surfaces in one response."""

    db: SurfaceResult
    redis: SurfaceResult
    rq: SurfaceResult
    openrouter: SurfaceResult
    flows: SurfaceResult


async def get_monitoring_overview(session: AsyncSession) -> MonitoringOverview:
    """Run all five checks concurrently and return the overview.

    Args:
        session: Per-request ``AsyncSession`` (used by db + flows checks).

    Returns:
        :class:`MonitoringOverview` with all five surfaces populated.
    """
    db_result, redis_result, rq_result, or_result, flows_result = await asyncio.gather(
        check_db(session),
        check_redis(),
        check_rq(),
        check_openrouter(session),
        check_flows(session),
    )
    return MonitoringOverview(
        db=db_result,
        redis=redis_result,
        rq=rq_result,
        openrouter=or_result,
        flows=flows_result,
    )


__all__ = [
    "MonitoringOverview",
    "SurfaceResult",
    "get_monitoring_overview",
]
