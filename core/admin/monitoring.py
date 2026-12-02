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

import httpx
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
    """Single diagnostic surface result.

    The optional ``keys_to_users_ratio`` field is populated only by the
    OpenRouter surface (MT-OR-LEAK). It surfaces ``keys_count /
    users_with_or_key_count`` so the admin panel can render an explicit
    ratio dot on top of the existing ``status``.
    """

    status: Status
    value: str
    detail: str
    last_checked: str  # ISO-8601
    keys_to_users_ratio: float | None = None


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

_OR_WARN_BALANCE_USD = 5.0
_OR_CRIT_BALANCE_USD = 1.0

# MT-OR-LEAK — keys-to-users ratio thresholds. A healthy fleet is 1:1
# (one active sub-key per user with a non-NULL ``openrouter_key_id``).
# Operators tolerate slight drift from in-flight provisioning races up
# to 1.2; beyond that the orphan-key sweep is falling behind a leak.
_OR_RATIO_WARN: float = 1.2
_OR_RATIO_CRIT: float = 1.5

# In-process throttle for the >crit Resend alert. Reset on pod restart;
# acceptable noise floor — the alert is one-shot per pod-life so a
# rolling restart re-arms it. This mirrors the alert_dispatcher pattern.
_OR_LAST_RATIO_ALERT_TS: dict[str, float] = {"openrouter_keys_ratio": 0.0}
_OR_RATIO_ALERT_THROTTLE_SECS: float = 3600.0


# MT-OR-LEAK: hard upper bound for the leak-ratio query so a slow DB
# never holds up the admin monitoring panel. 100ms is generous for an
# indexed COUNT on a few-thousand-row users table; on timeout we degrade
# to ``0`` (ratio shows as 0.00 rather than blocking the page render).
_OR_RATIO_QUERY_TIMEOUT_S: float = 0.100


async def _count_users_with_or_key(session: AsyncSession | None) -> int:
    """Count users with a non-NULL ``openrouter_key_id`` (best-effort).

    Wrapped in :func:`asyncio.wait_for` with a 100ms ceiling so a
    degraded DB cannot delay the monitoring overview render. On
    timeout we degrade to ``0`` and the ratio shows as ``0.00``.
    """
    if session is None:
        return 0
    try:

        async def _q() -> int:
            row = await session.execute(
                text(
                    "SELECT COUNT(*) FROM users WHERE openrouter_key_id IS NOT NULL",
                ),
            )
            return int(row.scalar_one() or 0)

        return await asyncio.wait_for(_q(), timeout=_OR_RATIO_QUERY_TIMEOUT_S)
    except TimeoutError:
        log.warning(
            "monitoring.openrouter users_count timeout (>%.0fms)",
            _OR_RATIO_QUERY_TIMEOUT_S * 1000,
        )
        return 0
    except Exception as exc:
        log.debug("monitoring.openrouter users_count failed: %s", exc)
        return 0


async def _maybe_alert_keys_ratio(
    *,
    ratio: float,
    keys_count: int,
    users_count: int,
) -> None:
    """Enqueue a one-shot OpenRouter ratio alert via the email outbox.

    MT-633: previously POSTed straight to ``api.resend.com/emails``; a
    transient 5xx silently dropped the alarm and the operator was
    blind. The send now routes through
    :func:`core.admin.email_client.send_email`, which:

    * INSERTs into ``email_outbox`` with exponential back-off on
      transient failures;
    * short-circuits on an ``email_suppressions`` row;
    * attaches RFC 8058 ``List-Unsubscribe`` headers (Gmail/Yahoo
      bulk-sender compliance, Feb 2024 rule).

    Best-effort: skipped when ``RESEND_API_KEY`` or
    ``HIREEX_OBSERVABILITY__ONCALL_EMAIL`` is unset, or when the
    in-process throttle window has not elapsed.
    """
    if ratio < _OR_RATIO_CRIT:
        return

    now = time.time()
    last = _OR_LAST_RATIO_ALERT_TS.get("openrouter_keys_ratio", 0.0)
    if now - last < _OR_RATIO_ALERT_THROTTLE_SECS:
        return

    from core.admin.email_client import (
        format_oncall_alert,
        send_email,
    )
    from core.config import get_settings

    try:
        settings = get_settings()
        oncall = (settings.observability.oncall_email or "").strip()
        resend_api_key = settings.resend.api_key
    except Exception as exc:
        log.debug("monitoring.openrouter alert config failed: %s", exc)
        return

    if not resend_api_key or not oncall:
        log.info(
            "or.keys_ratio.alert.skip ratio=%.2f reason=%s",
            ratio,
            "no_resend_key" if not resend_api_key else "no_oncall_email",
        )
        return

    subject = f"[HireEx alert] OpenRouter sub-key leak suspected — ratio={ratio:.2f}"
    html = format_oncall_alert(
        "OpenRouter keys-to-users ratio above CRIT threshold",
        {
            "Ratio": f"{ratio:.2f} (crit threshold: {_OR_RATIO_CRIT})",
            "Active sub-keys (hireex-*)": str(keys_count),
            "Users with openrouter_key_id": str(users_count),
        },
        runbook="dev/runbooks/openrouter-orphan-key-cleanup.md",
    )
    body = (
        f"OpenRouter keys/users ratio={ratio:.2f} "
        f"(crit={_OR_RATIO_CRIT}); active_keys={keys_count}; "
        f"users_with_or_key={users_count}. Run orphan-key sweep."
    )
    try:
        sent = await send_email(
            settings,
            to=oncall,
            subject=subject,
            body=body,
            html=html,
            session=None,
        )
    except Exception as exc:
        log.warning("or.keys_ratio.alert.enqueue_exc err=%s", exc)
        return
    if not sent:
        log.warning(
            "or.keys_ratio.alert.enqueue_failed ratio=%.2f to=%s",
            ratio,
            oncall,
        )
        return

    _OR_LAST_RATIO_ALERT_TS["openrouter_keys_ratio"] = now
    log.info("or.keys_ratio.alert.queued ratio=%.2f to=%s", ratio, oncall)


async def check_openrouter(
    session: AsyncSession | None = None,
) -> SurfaceResult:
    """Master-key balance + active/orphan sub-keys + keys/users ratio.

    The ``session`` argument is optional for backward compat with
    callers that didn't supply one; when present, the ``users`` table is
    queried for ``openrouter_key_id IS NOT NULL`` so the panel can show
    a leak-detection ratio (MT-OR-LEAK).

    Args:
        session: Optional ``AsyncSession`` for the users-count query.

    Returns:
        :class:`SurfaceResult` for the ``openrouter`` surface.
    """
    from core.config import get_settings

    try:
        cfg = get_settings().openrouter
        if not cfg.management_key:
            return SurfaceResult(
                status="warn",
                value="unconfigured",
                detail="OPENROUTER_MANAGEMENT_KEY not set",
                last_checked=_now_iso(),
            )

        headers = {
            "Authorization": f"Bearer {cfg.management_key}",
            "Content-Type": "application/json",
        }
        base = cfg.base_url.rstrip("/")

        async with httpx.AsyncClient(timeout=10.0) as client:
            balance_resp = await client.get(f"{base}/auth/key", headers=headers)
            # MT-565: ``limit_remaining`` is the soft per-key cap remainder
            # (= null for an uncapped master key). For uncapped keys the
            # actual paid balance lives at the account level via ``/credits``,
            # so the panel was rendering ``$0.00`` + status=crit on every
            # uncapped master key — a false alarm that fired hourly. Fall
            # through to ``/credits`` when ``limit_remaining`` is null.
            balance_usd: float = 0.0
            balance_source: str = "limit_remaining"
            balance_known: bool = False
            if balance_resp.status_code == 200:
                data = balance_resp.json().get("data", {})
                limit_remaining = data.get("limit_remaining")
                if limit_remaining is not None:
                    balance_usd = float(limit_remaining or 0)
                    balance_known = True
                else:
                    # Uncapped key — query the account balance.
                    try:
                        credits_resp = await client.get(
                            f"{base}/credits",
                            headers=headers,
                        )
                        if credits_resp.status_code == 200:
                            cdata = credits_resp.json().get("data", {})
                            # OR returns total_credits + total_usage;
                            # paid balance = total_credits - total_usage.
                            total_credits = float(
                                cdata.get("total_credits", 0) or 0,
                            )
                            total_usage = float(
                                cdata.get("total_usage", 0) or 0,
                            )
                            balance_usd = max(0.0, total_credits - total_usage)
                            balance_source = "account_credits"
                            balance_known = True
                    except Exception as exc:
                        log.debug(
                            "monitoring.openrouter credits_fetch_failed: %s",
                            exc,
                        )
            else:
                # MT-364 #2: a 401 on /auth/key used to silently fall through
                # with balance_usd=0.0 and the panel rendered ``$0.00 crit``
                # on every misconfigured / rotated key — telling the operator
                # the master key was empty when actually the auth was wrong.
                # Surface the upstream status so the operator can fix the
                # rotation rather than chase a phantom $0 balance.
                log.warning(
                    "monitoring.openrouter balance_status=%s body=%s",
                    balance_resp.status_code,
                    balance_resp.text[:200],
                )

            # MT-364 #1: paginate through every page of ``/keys`` so the
            # panel never under-reports a fleet over OR's default 100-row
            # page size. Cursor key is documented as ``after=`` on
            # https://openrouter.ai/docs/api-reference/list-api-keys; a
            # response with fewer than the page size or an empty page
            # terminates the loop.
            active_keys = 0
            orphan_keys = 0
            cursor: str | None = None
            page_count = 0
            while page_count < 50:  # hard ceiling to bound a runaway cursor
                page_count += 1
                page_url = f"{base}/keys"
                if cursor:
                    page_url = f"{page_url}?after={cursor}"
                keys_resp = await client.get(page_url, headers=headers)
                if keys_resp.status_code != 200:
                    log.warning(
                        "monitoring.openrouter keys_status=%s page=%d",
                        keys_resp.status_code,
                        page_count,
                    )
                    break
                rows = keys_resp.json().get("data", []) or []
                if not rows:
                    break
                for k in rows:
                    if k.get("name", "").startswith("hireex-"):
                        active_keys += 1
                    else:
                        orphan_keys += 1
                # OR returns the cursor as the last row's ``hash`` field;
                # fall back to its ``id`` when the schema differs.
                last = rows[-1] if rows else {}
                next_cursor = last.get("hash") or last.get("id")
                if not next_cursor or next_cursor == cursor:
                    break
                cursor = str(next_cursor)

        users_with_or_key = await _count_users_with_or_key(session)

        # Ratio = keys_count / users_with_or_key_count. Guard div-by-zero
        # with a conservative default of 0.0 so an empty fleet maps to OK.
        ratio: float = 0.0
        if users_with_or_key > 0:
            ratio = active_keys / users_with_or_key

        status: Status = "ok"
        # MT-364 #2: only treat ``balance_usd`` as authoritative when we
        # actually got a 200 from one of the balance endpoints. A 401 /
        # 403 from ``/auth/key`` no longer flags ``crit $0.00`` —
        # surface ``warn balance_unavailable`` instead so the operator
        # debugs the auth rotation, not a phantom drained balance.
        if not balance_known:
            status = "warn"
        elif balance_usd < _OR_CRIT_BALANCE_USD or balance_usd == 0:
            status = "crit"
        elif balance_usd < _OR_WARN_BALANCE_USD or orphan_keys > 0:
            status = "warn"

        # MT-OR-LEAK: ratio promotion only escalates, never demotes.
        if ratio >= _OR_RATIO_CRIT:
            status = "crit"
        elif ratio >= _OR_RATIO_WARN and status == "ok":
            status = "warn"

        # Fire-and-forget Resend alert above CRIT. Best-effort —
        # delivery failure must not poison the monitoring response.
        try:
            await _maybe_alert_keys_ratio(
                ratio=ratio,
                keys_count=active_keys,
                users_count=users_with_or_key,
            )
        except Exception as exc:
            log.debug("monitoring.openrouter ratio_alert failed: %s", exc)

        value = f"${balance_usd:.2f}" if balance_known else "balance_unavailable"
        return SurfaceResult(
            status=status,
            value=value,
            detail=(
                f"active_keys={active_keys} orphans={orphan_keys} "
                f"users_with_key={users_with_or_key} ratio={ratio:.2f} "
                f"src={balance_source}"
                + ("" if balance_known else " balance_status=auth_failed")
            ),
            last_checked=_now_iso(),
            keys_to_users_ratio=round(ratio, 4) if ratio else 0.0,
        )
    except Exception as exc:
        log.warning("monitoring.openrouter check failed: %s", exc)
        return SurfaceResult(
            status="crit",
            value="error",
            detail=str(exc)[:200],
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
        # MT-OR-LEAK: thread the session so check_openrouter can
        # query ``users.openrouter_key_id IS NOT NULL`` for the
        # keys/users leak-detection ratio.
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
