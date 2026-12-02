"""Auto-pipeline supervisor — admin-only ingest + score loop.

Toggle via the ``HIREEX_AUTO_PIPELINE`` env var (``1``/``true``/``yes`` to
enable). When active, the FastAPI lifespan spins up one background task per
managed proc that:

1. If the proc is ``idle`` or ``exited`` → start it with its default args.
2. Wait (polling every 10 s) until the proc exits.
3. Sleep for ``interval`` seconds.
4. Loop.

Idempotent by design: ingest dedups on ``dedup_hash`` (T-310) and updates
``last_seen`` only on revisit; scoring skips rows where ``unified_score IS
NOT NULL`` (T-311). So running this continuously does not burn OpenRouter
tokens on already-scored data — each score cycle is a no-op unless new rows
landed.

Ingest default: 30 minutes between cycles. Score default: 5 minutes (cheap,
most cycles no-op).

Users can still start/stop from the web UI — the supervisor simply restarts
the proc after the user's next-cycle interval.

MT-231 — leader election (replica-safe)
---------------------------------------
On a 1-replica deploy (today's default) the supervisor task wins the
``pg_try_advisory_lock(hashtext('supervisor:'+name))`` immediately and
runs the cycle. On N-replica deploys exactly ONE replica acquires the
lock per tick; the other replicas log ``supervisor.skip
leader_elsewhere`` and sleep until the next tick without spawning a
duplicate proc. The lock is released via ``pg_advisory_unlock`` when
the cycle ends; if the session itself dies Postgres reaps the lock on
connection close so a rolling restart can never strand a stuck leader.

This is a no-op on 1-replica: the same Python process always wins the
lock so behaviour is unchanged. When a 2nd replica ships, the lock
prevents two ingest subprocesses from racing the same admin queries.

MT-250 SCOPE
------------
This supervisor runs the ``ingest`` proc with the **default** user
(admin) and is therefore an admin-only loop today. The previous public
labelling implied a multi-tenant fan-out which never landed; renaming
the affordance to "Admin pipeline" eliminates the implicit promise.
The full per-user fan-out lives in MT-251 (deferred — see
``dev/tickets/deferred/``); that work depends on MT-122 + MT-252 + a
new RQ-backed scheduler and is multi-week, so we explicitly box it out
of this wave.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
import logging
import os
import time
from typing import Any, Final

from sqlalchemy.exc import PendingRollbackError

from core.proc_manager import ProcName, get_manager

logger = logging.getLogger(__name__)


# Defaults; overridable via env.
_DEFAULT_INTERVALS: Final[dict[ProcName, int]] = {
    "ingest": 1800,  # 30 minutes
    "score": 300,  # 5 minutes
}

_TRUTHY: Final[frozenset[str]] = frozenset({"1", "true", "yes", "on"})

# Anti-spin-crash: if a proc exits non-zero in under this many seconds we
# treat it as a fast-fail and double the sleep (capped) so a broken config
# or wedged LLM key does not ship thousands of pointless exit-1s to disk.
_FAST_FAIL_THRESHOLD_SECS: Final[float] = 10.0
_MAX_BACKOFF_SECS: Final[int] = 3600  # 1 h cap

# MT-806: per-tick fan-out cap for the score supervisor. The supervisor
# now runs ``score`` once per non-admin user with ``unscored > 0`` per
# tick, sequentially. This cap prevents one tick from spawning thousands
# of subprocesses if the user count balloons. Override via
# ``HIREEX_SUPERVISOR_USER_FANOUT_LIMIT`` (env). Defaults to 5 — enough
# for a private beta but tight enough that a runaway list cannot saturate
# the box. Full RQ-backed migration lives in MT-251.
_DEFAULT_USER_FANOUT_LIMIT: Final[int] = 5

# MT-571: a proc that exits non-zero AFTER the fast-fail threshold (e.g.
# 11s rc=1 — DB probe timeout, OR 5xx burst, post-init config error) was
# previously logged at INFO and the failure counter reset, so the proc
# silently respawned forever with no alert. Track slow-crashes in a
# separate counter that does NOT reset on duration; after this many
# consecutive non-zero cycles, write a maintenance_runs row so the
# alert dispatcher fires e-mail.
_SLOW_FAIL_ALERT_THRESHOLD: Final[int] = 3


def is_enabled() -> bool:
    """Return True when the auto-pipeline should run.

    Resolution order:
        1. ``user_settings.auto_pipeline`` — explicit bool written by the
           /settings UI wins over env. Lets the operator toggle
           auto-pipeline on/off without touching `.env` or restarting.
        2. ``HIREEX_AUTO_PIPELINE`` env var — ops-level default (stack
           boot).
        3. Default ``False`` so a fresh install does not auto-fire any
           LLM calls.

    Called on every supervisor tick so a toggle in /settings stops the
    loop on the next cycle without a restart.
    """
    try:
        from core.settings_store import load_user_settings  # local import

        settings = load_user_settings()
        if isinstance(settings, dict) and "auto_pipeline" in settings:
            return bool(settings.get("auto_pipeline"))
    except Exception:
        pass
    return os.environ.get("HIREEX_AUTO_PIPELINE", "").strip().lower() in _TRUTHY


def _interval_for(name: ProcName) -> int:
    """Interval between proc cycles; ``HIREEX_AUTO_<NAME>_INTERVAL`` overrides."""
    key = f"HIREEX_AUTO_{name.upper()}_INTERVAL"
    raw = os.environ.get(key, "").strip()
    if not raw:
        return _DEFAULT_INTERVALS[name]
    try:
        v = int(raw)
    except ValueError:
        logger.warning("auto-pipeline: bad %s=%r; using default", key, raw)
        return _DEFAULT_INTERVALS[name]
    return max(30, v)  # enforce a 30s floor


async def _reset_pool_on_blip(reason: str) -> None:
    """Best-effort dispose of the SQLAlchemy engine pool after a DB blip.

    MT-800 FIX B: when ``_leader_lock`` raises with a poisoned-
    transaction signature (``InvalidRequestError`` "Can't reconnect
    until invalid transaction is rolled back"), the pgbouncer/SQLAlchemy
    connection that held the broken txn stays parked in the pool; the
    next checkout hands the same broken connection back and every
    subsequent cycle re-warns + dies the same way. ``engine.dispose()``
    invalidates every pooled connection so the next checkout opens a
    fresh socket from a clean state.

    Logged at INFO with the trigger reason so operators can correlate
    the dispose to the upstream warning. Failures here are swallowed —
    the engine may not be booted at all (cold tests) and the supervisor
    must keep ticking regardless.

    Args:
        reason: Short tag for the log line so the dispose is greppable.
    """
    try:
        from core.db.engine import get_engine

        engine = await get_engine()
    except Exception as exc:
        logger.debug(
            "supervisor.pool_reset_skip reason=%s err=%s",
            reason,
            exc,
        )
        return
    try:
        await engine.dispose()
        logger.info("supervisor.pool_reset_done reason=%s", reason)
    except Exception as exc:
        logger.warning(
            "supervisor.pool_reset_failed reason=%s err=%s",
            reason,
            exc,
        )


@asynccontextmanager
async def _leader_lock(name: ProcName) -> AsyncIterator[bool]:
    """Yield ``True`` iff this replica is the active leader for ``name``.

    MT-231 — replica-safe leader election. Wraps the cycle in a
    ``pg_try_advisory_lock(hashtext('supervisor:'+name))`` so on N-
    replica deploys only one replica acquires the lock per tick; the
    others see ``False`` and skip the cycle without firing a duplicate
    subprocess.

    The lock is released via ``pg_advisory_unlock`` in the ``finally``
    branch; if the session itself dies (network blip, process crash)
    Postgres reaps the lock when the connection closes so a rolling
    restart can never strand a stuck leader.

    1-replica behaviour: the lone API process always wins immediately
    so the wrapper is a no-op cost (one extra round-trip per cycle
    start, sub-ms). Tests can monkeypatch this helper to bypass the
    DB round-trip when no Postgres is available.

    On any DB error (engine not yet booted, transient connection blip)
    we fail OPEN and yield ``True`` — the supervisor must keep running
    on 1-replica when Postgres is briefly unavailable; a leader-
    election glitch on N-replica means at most two cycles run for the
    duration of the blip, which is harmless given the idempotent
    ingest / score design.

    MT-800 FIX B: on the fail-open path we ALSO dispose the engine
    pool when the error matches the broken-transaction signature
    (``Can't reconnect until invalid transaction is rolled back``) so
    the next iteration doesn't re-check out the same poisoned
    connection. Without this dispose the supervisor logged the warning
    every cycle and ingest never produced a row for 5 days.
    """
    try:
        from core.db.engine import get_session  # local — cycle safe
    except Exception as exc:
        logger.debug("supervisor.leader_lock_import_failed err=%s", exc)
        yield True
        return

    lock_key = f"supervisor:{name}"
    yielded = False
    try:
        async with get_session() as session:
            from sqlalchemy import text

            res = await session.execute(
                text("SELECT pg_try_advisory_lock(hashtext(:k)) AS got"),
                {"k": lock_key},
            )
            got = bool(res.scalar() or False)
            try:
                yielded = True
                yield got
            finally:
                if got:
                    try:
                        await session.execute(
                            text(
                                "SELECT pg_advisory_unlock(hashtext(:k))",
                            ),
                            {"k": lock_key},
                        )
                    except Exception as exc:
                        logger.debug(
                            "supervisor.unlock_failed name=%s err=%s",
                            name,
                            exc,
                        )
    except Exception as exc:
        # MT-800 FIX B: poisoned-transaction errors leave the pool
        # connection unusable. Dispose the engine so the NEXT cycle
        # opens a fresh socket — without this, ingest went silent for
        # 5 days in prod. Reset on BOTH pre- and post-yield paths;
        # PendingRollbackError on session.commit() during cleanup is
        # the same blip and needs the same recovery.
        msg = str(exc).lower()
        if (
            "invalid transaction" in msg
            or "can't reconnect" in msg
            or "rolled back" in msg
            or "pendingrollbackerror" in msg
            or isinstance(exc, PendingRollbackError)
        ):
            await _reset_pool_on_blip(reason=f"leader_lock_{name}")

        # Asynccontextmanager protocol: yield exactly once. If the
        # exception was raised AFTER the yield (i.e. during session
        # cleanup or unlock), we MUST re-raise — yielding again
        # triggers `RuntimeError("generator didn't stop")` and the
        # entire supervisor loop bleeds 30s on every tick. The outer
        # `_supervise` guard already handles this case (logs
        # "outer-loop blip", sleeps, continues).
        if yielded:
            logger.warning(
                "supervisor.leader_lock_post_yield_blip name=%s err=%s "
                "— pool reset, outer guard will retry next tick",
                name,
                exc,
            )
            raise

        logger.warning(
            "supervisor.leader_lock_failed name=%s err=%s — running cycle",
            name,
            exc,
        )
        # Fail open: 1-replica must keep running on a transient DB
        # error; N-replica accepts a brief duplicate-cycle window
        # because both ingest + score are idempotent (T-310/T-311).
        yield True


def _user_fanout_limit() -> int:
    """Return the per-tick cap on score-fan-out user count (MT-806).

    Reads ``HIREEX_SUPERVISOR_USER_FANOUT_LIMIT`` and clamps to at least
    1 so a misconfigured ``0`` cannot disable fan-out silently. Defaults
    to :data:`_DEFAULT_USER_FANOUT_LIMIT` when unset / unparseable.
    """
    raw = os.environ.get("HIREEX_SUPERVISOR_USER_FANOUT_LIMIT", "").strip()
    if not raw:
        return _DEFAULT_USER_FANOUT_LIMIT
    try:
        v = int(raw)
    except ValueError:
        logger.warning(
            "supervisor.user_fanout_limit_invalid raw=%r — using default",
            raw,
        )
        return _DEFAULT_USER_FANOUT_LIMIT
    return max(1, v)


async def _load_score_targets(limit: int) -> list[tuple[str, int]]:
    """Return ``[(user_id, unscored_count), ...]`` capped at ``limit``.

    MT-806: cheap version of MT-251. Selects every NON-admin, non-deleted
    user that has at least one ``job_listings`` row without a
    corresponding ``job_scores`` row, ordered by oldest activity first
    so dormant queues still get touched. Empty list → no fan-out work
    this tick.

    Predicate breakdown:
      * ``deleted_at IS NULL`` — RGDP-tombstoned users.
      * ``is_admin = FALSE AND is_ultra_admin = FALSE`` — admins are
        control personas, not tenants.
      * ``EXISTS`` join against ``job_listings``/``job_scores`` so the
        outer scan ignores users with empty queues; the LIMIT inside
        the EXISTS keeps each probe cheap.

    DB blip → empty list (logged at warning). The supervisor falls
    through to the next tick rather than crashing the cycle.
    """
    try:
        from sqlalchemy import text

        from core.db.engine import get_session

        async with get_session() as session:
            result = await session.execute(
                text(
                    """
                    SELECT u.id::text AS uid,
                           (
                               SELECT COUNT(*)
                                 FROM job_listings jl
                                 LEFT JOIN job_scores js
                                        ON js.job_id = jl.id
                                       AND js.user_id = u.id
                                WHERE js.id IS NULL
                           )::int AS unscored
                      FROM users u
                     WHERE u.deleted_at IS NULL
                       AND u.is_admin = FALSE
                       AND u.is_ultra_admin = FALSE
                     ORDER BY COALESCE(u.last_active_at, u.created_at) ASC
                     LIMIT :lim
                    """,
                ),
                {"lim": int(limit) * 4},  # over-fetch, then filter
            )
            rows = result.mappings().all()
    except Exception:
        logger.warning(
            "supervisor.load_score_targets_failed — fan-out skipped",
            exc_info=True,
        )
        return []
    targets = [
        (str(row["uid"]), int(row["unscored"]))
        for row in rows
        if int(row["unscored"]) > 0
    ]
    return targets[:limit]


async def _run_score_for_user(
    mgr: Any,
    user_id: str,
    *,
    inner_poll_cap_s: float,
) -> int | None:
    """Spawn one score cycle for ``user_id`` and wait for exit.

    Mirrors the ingest cycle's start/wait pattern but threads
    ``--user-id`` so the subprocess loads the correct profile and
    targets that tenant's unscored queue. The default ``score`` args
    (batch + concurrency) are preserved.

    Returns the proc's ``exit_code`` (or ``-1`` if the inner-poll cap
    was hit, treated as a slow failure by the caller).
    """
    base_args = list(mgr.default_args("score"))
    args = [*base_args, "--user-id", user_id]
    mgr.start("score", args=args)
    poll_started = time.monotonic()
    while True:
        await asyncio.sleep(10)
        s = mgr.status("score")
        if s.state in ("idle", "exited"):
            return s.exit_code
        if time.monotonic() - poll_started > inner_poll_cap_s:
            logger.warning(
                "supervisor.score_user_inner_poll_cap_hit user_id=%s cap=%ds",
                user_id,
                inner_poll_cap_s,
            )
            return -1


async def _score_fanout_cycle(
    mgr: Any,
    *,
    inner_poll_cap_s: float,
) -> int | None:
    """Run one score-supervisor tick across non-admin users (MT-806).

    The cheap version of MT-251: load up to
    ``HIREEX_SUPERVISOR_USER_FANOUT_LIMIT`` non-admin users with
    ``unscored > 0``, sequentially run ``mgr.start("score", ...)``
    against each, wait for exit, then move on. No fan-out targets →
    log a debug line and return ``0`` so the cycle counts as a clean
    no-op (vs. the legacy admin no-op that already returned 0).

    Returns the worst-case exit code seen across the per-user runs:
    any non-zero rc bubbles up so the supervisor's slow-fail / fast-
    fail counters keep working unchanged.
    """
    limit = _user_fanout_limit()
    targets = await _load_score_targets(limit)
    if not targets:
        logger.debug("supervisor.score_fanout_empty — no work this tick")
        return 0
    logger.info(
        "supervisor.score_fanout_start n=%d limit=%d",
        len(targets),
        limit,
    )
    worst_rc: int | None = 0
    for user_id, unscored in targets:
        logger.info(
            "supervisor.score_fanout_user_start user_id=%s unscored=%d",
            user_id,
            unscored,
        )
        try:
            rc = await _run_score_for_user(
                mgr,
                user_id,
                inner_poll_cap_s=inner_poll_cap_s,
            )
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception(
                "supervisor.score_fanout_user_failed user_id=%s",
                user_id,
            )
            worst_rc = -1
            continue
        logger.info(
            "supervisor.score_fanout_user_exit user_id=%s rc=%s",
            user_id,
            rc,
        )
        if rc not in (None, 0):
            # Surface the first non-zero rc; subsequent users still
            # get a chance to run so a single user's quota error or
            # OR 5xx burst doesn't strand every other tenant.
            worst_rc = rc if isinstance(rc, int) else -1
    return worst_rc


async def _supervise(name: ProcName) -> None:
    """Forever: if proc is idle/exited, start it; wait for exit; sleep; loop.

    MT-250: this loop runs the proc for the **default user** (admin
    queries) only. Per-user fan-out is deferred (see MT-251) — the
    supervisor remains an admin-only affordance until that work lands.

    MT-231: each cycle takes a Postgres advisory lock so only one
    replica ever spawns a subprocess per tick; non-leader replicas
    skip with ``supervisor.skip leader_elsewhere`` and sleep until
    the next tick.

    On fast-fail (non-zero exit in under ``_FAST_FAIL_THRESHOLD_SECS``), back
    off exponentially up to ``_MAX_BACKOFF_SECS`` so a wedged config does not
    blast thousands of immediate relaunches into the log buffer.

    MT-800 FIX B — supervisor must NEVER exit on a non-CancelledError.
    The whole iteration body is wrapped in an outer try; any exception
    that escapes the inner handlers (e.g. SQLAlchemy raising during
    ``async with _leader_lock`` exit because the connection is parked in
    a broken transaction) is logged and we sleep ``base_interval`` then
    continue, so a leader-lock blip never strands the supervisor task
    in ``done`` state. The lifespan watchdog still respawns the task if
    something does manage to crash it, but with this guard it should
    never need to.
    """
    mgr = get_manager()
    base_interval = _interval_for(name)
    logger.info(
        "auto-pipeline: starting supervisor name=%s interval=%ds",
        name,
        base_interval,
    )
    # Small stagger so ingest + score don't start on the exact same tick.
    await asyncio.sleep(3 if name == "ingest" else 10)
    consecutive_fast_fails = 0
    consecutive_failures = 0  # MT-571: total consecutive non-zero cycles
    alert_emitted = False  # MT-571: only one alert per slow-crash burst
    # MT-800 FIX B: cap the inner poll so a zombie subprocess (uncollected
    # SIGCHLD) cannot pin the supervisor in the inner loop forever. We
    # bail out at the supervisor's base interval + a 5x buffer; the next
    # cycle will re-evaluate state from scratch.
    inner_poll_cap_s = max(600, base_interval * 5)
    while True:
        try:
            # Live re-read: if the operator flipped auto_pipeline=false in
            # /settings, stop firing new cycles without a restart. We do NOT
            # kill an already-running proc — Stop button stays the explicit
            # escape hatch for that.
            if not is_enabled():
                await asyncio.sleep(30)
                continue
            cycle_start = time.monotonic()
            cycle_rc: int | None = None
            # MT-231: leader election. On 1-replica the lone process always
            # wins immediately. On N-replica only one wins per tick; others
            # skip with a structured log line and sleep one base interval
            # without bumping the failure counters.
            leader_skipped = False
            async with _leader_lock(name) as is_leader:
                if not is_leader:
                    logger.info(
                        "supervisor.skip leader_elsewhere name=%s next_tick_in=%ds",
                        name,
                        base_interval,
                    )
                    leader_skipped = True
                else:
                    run_id: int | None = None
                    try:
                        run_id = await _open_cycle_run(name)
                        # MT-806: ``score`` fans out to every non-admin
                        # active user with unscored>0, sequentially,
                        # capped per tick. Pre-MT-806 the supervisor
                        # ran ``score`` once with the default user
                        # (admin) — that user's queue is empty by
                        # design (admins are control personas, not
                        # tenants), so 100% of cycles were no-ops.
                        # ``ingest`` keeps the legacy single-run shape
                        # because the corpus is shared.
                        if name == "score":
                            cycle_rc = await _score_fanout_cycle(
                                mgr,
                                inner_poll_cap_s=inner_poll_cap_s,
                            )
                        else:
                            status = mgr.status(name)
                            if status.state in ("idle", "exited"):
                                logger.info(
                                    "auto-pipeline: ingest-start name=%s",
                                    name,
                                )
                                mgr.start(name)  # default args
                            # Poll until exit, with a hard cap so a
                            # zombie child can't pin the supervisor
                            # forever.
                            poll_started = time.monotonic()
                            while True:
                                await asyncio.sleep(10)
                                s = mgr.status(name)
                                if s.state in ("idle", "exited"):
                                    cycle_rc = s.exit_code
                                    break
                                if time.monotonic() - poll_started > inner_poll_cap_s:
                                    logger.warning(
                                        "auto-pipeline: %s "
                                        "inner_poll_cap_hit cap=%ds — "
                                        "abandoning cycle, will "
                                        "re-evaluate next tick",
                                        name,
                                        inner_poll_cap_s,
                                    )
                                    # Treat as a silent failure;
                                    # counters bump like a slow-fail
                                    # so alerts fire.
                                    cycle_rc = -1
                                    break
                    except asyncio.CancelledError:
                        logger.info(
                            "auto-pipeline: supervisor %s cancelled",
                            name,
                        )
                        raise
                    except Exception:
                        logger.exception(
                            "auto-pipeline: supervisor %s tick failed",
                            name,
                        )
                    finally:
                        if run_id is not None:
                            await _close_cycle_run(
                                run_id,
                                ok=cycle_rc in (None, 0),
                            )
            if leader_skipped:
                await asyncio.sleep(base_interval)
                continue

            cycle_dur = time.monotonic() - cycle_start
            # MT-571: any non-zero rc (regardless of duration) is a real
            # failure that the operator must see. Pre-fix only fast-fails
            # logged at WARNING; an 11s rc=1 sat at INFO + reset the failure
            # counter, so a flow that died silently every cycle never paged.
            is_failure = cycle_rc not in (None, 0)
            log_level = logging.WARNING if is_failure else logging.INFO
            logger.log(
                log_level,
                "auto-pipeline: %s-exit name=%s rc=%s duration=%.1fs",
                name,
                name,
                cycle_rc,
                cycle_dur,
            )

            interval = base_interval
            if is_failure and cycle_dur < _FAST_FAIL_THRESHOLD_SECS:
                consecutive_fast_fails += 1
                consecutive_failures += 1
                # Exponential backoff: base * 2^(n-1), capped.
                interval = min(
                    _MAX_BACKOFF_SECS,
                    base_interval * (2 ** (consecutive_fast_fails - 1)),
                )
                logger.warning(
                    "auto-pipeline: %s fast-fail #%d rc=%s — backing off to %ds",
                    name,
                    consecutive_fast_fails,
                    cycle_rc,
                    interval,
                )
            elif is_failure:
                # MT-571: slow-crash path. Reset fast-fail counter (the proc
                # is not spinning) but bump the consecutive_failures counter
                # so a sustained silent failure trips the alert.
                consecutive_fast_fails = 0
                consecutive_failures += 1
                logger.warning(
                    "auto-pipeline: %s slow-fail #%d rc=%s duration=%.1fs",
                    name,
                    consecutive_failures,
                    cycle_rc,
                    cycle_dur,
                )
            else:
                if consecutive_fast_fails or consecutive_failures:
                    logger.info(
                        "auto-pipeline: %s recovered after %d fast-fails / %d total",
                        name,
                        consecutive_fast_fails,
                        consecutive_failures,
                    )
                consecutive_fast_fails = 0
                consecutive_failures = 0
                alert_emitted = False

            # MT-571: after N consecutive non-zero cycles, write a
            # maintenance_runs row so MT-195's alert dispatcher fires
            # e-mail. One alert per burst (alert_emitted flips back on
            # recovery).
            if consecutive_failures >= _SLOW_FAIL_ALERT_THRESHOLD and not alert_emitted:
                alert_emitted = True
                await _record_supervisor_alert(
                    name=name,
                    consecutive_failures=consecutive_failures,
                    last_rc=cycle_rc,
                    last_duration_s=cycle_dur,
                )

            await asyncio.sleep(interval)
        except asyncio.CancelledError:
            # Lifespan teardown — propagate so ``stop_all`` joins.
            logger.info("auto-pipeline: supervisor %s cancelled", name)
            raise
        except Exception as exc:
            # MT-800 FIX B: anything that escapes the inner handlers
            # (e.g. SQLAlchemy raising during context-manager teardown,
            # an asyncio runtime error) MUST NOT kill the supervisor.
            # Log loud, dispose the pool in case the connection is
            # parked in a broken state, then sleep one base interval
            # and try again. The lifespan watchdog respawn is the
            # backstop; this guard is the primary defence.
            logger.exception(
                "auto-pipeline: supervisor %s outer-loop blip — "
                "continuing name=%s err=%r",
                name,
                name,
                exc,
            )
            await _reset_pool_on_blip(reason=f"outer_loop_{name}")
            try:
                await asyncio.sleep(base_interval)
            except asyncio.CancelledError:
                raise


# ---------------------------------------------------------------------
# MT-800 FIX B — cycle audit helpers (``maintenance_runs`` heart-beat).
# ---------------------------------------------------------------------
def _cycle_run_name(name: ProcName) -> str:
    """Return the ``maintenance_runs.name`` tag for a supervisor cycle.

    Stable string so the /admin/monitoring panel and any future alert
    rule can grep one identifier across logs and DB rows.
    """
    return f"auto_pipeline_{name}"


async def _open_cycle_run(name: ProcName) -> int | None:
    """Insert a fresh ``maintenance_runs`` row for the cycle; return id.

    Returns ``None`` on any failure — the supervisor MUST keep ticking
    even if the heart-beat write blips. The /admin/monitoring panel
    will simply show ``time_since_last_*_start`` climbing until DB
    recovers and the next cycle records a fresh row.
    """
    try:
        from sqlalchemy import text

        from core.db.engine import get_session

        async with get_session() as session:
            res = await session.execute(
                text(
                    "INSERT INTO maintenance_runs (name, started_at) "
                    "VALUES (:name, now()) RETURNING id",
                ),
                {"name": _cycle_run_name(name)},
            )
            row = res.first()
            return int(row[0]) if row else None
    except Exception:
        logger.exception(
            "auto-pipeline: %s cycle audit open failed",
            name,
        )
        return None


async def _close_cycle_run(run_id: int, *, ok: bool) -> None:
    """Stamp ``finished_at`` + ``ok`` on the cycle row from ``_open_cycle_run``."""
    try:
        from sqlalchemy import text

        from core.db.engine import get_session

        async with get_session() as session:
            await session.execute(
                text(
                    "UPDATE maintenance_runs "
                    "SET finished_at = now(), ok = :ok "
                    "WHERE id = :id",
                ),
                {"id": run_id, "ok": ok},
            )
    except Exception:
        logger.exception(
            "auto-pipeline: cycle audit close failed run_id=%s",
            run_id,
        )


async def _record_supervisor_alert(
    *,
    name: ProcName,
    consecutive_failures: int,
    last_rc: int | None,
    last_duration_s: float,
) -> None:
    """Write a ``maintenance_runs`` row tagging a sustained supervisor failure.

    Best-effort: a DB blip must not crash the supervisor loop itself.
    The alert dispatcher (MT-195) reads ``maintenance_runs`` on its
    cron tick and emails the operator on ``ok=false`` rows.
    """
    try:
        from sqlalchemy import text

        from core.db.engine import get_session

        async with get_session() as session:
            await session.execute(
                text(
                    """
                    INSERT INTO maintenance_runs (
                        name, ok, payload, created_at
                    ) VALUES (
                        :name, false, CAST(:payload AS JSONB), now()
                    )
                    """,
                ),
                {
                    "name": f"auto_pipeline_{name}",
                    "payload": (
                        f'{{"consecutive_failures": {consecutive_failures}, '
                        f'"last_rc": {last_rc if last_rc is not None else "null"}, '
                        f'"last_duration_s": {last_duration_s:.1f}}}'
                    ),
                },
            )
            await session.commit()
        logger.error(
            "auto-pipeline: %s ALERT consecutive_failures=%d rc=%s",
            name,
            consecutive_failures,
            last_rc,
        )
    except Exception:
        logger.exception(
            "auto-pipeline: %s alert write failed",
            name,
        )


# MT-800 FIX B — names the supervisor manages, kept in one place so
# ``start_all`` / the lifespan watchdog / future tests stay in sync.
SUPERVISOR_NAMES: Final[tuple[ProcName, ...]] = ("ingest", "score")


class SupervisorRegistry:
    """Tracks live supervisor tasks so the lifespan watchdog can respawn.

    MT-800 FIX B — production lost ingest for 5 days because the
    supervisor task crashed on a SQLAlchemy ``InvalidRequestError`` and
    FastAPI lifespan held a static ``list[Task]`` that nobody polled.
    The registry exposes:

    * ``replace_if_dead(name)`` — atomic compare-and-swap: if the
      registered task for ``name`` is ``done()``, replace it under the
      registry lock and return ``(new_task, age_s)``; otherwise return
      ``None``. The lock makes double-spawn from concurrent watchdog
      ticks impossible.
    * ``snapshot()`` — return ``(name, task)`` pairs so the watchdog
      can iterate without holding the lock.
    * ``all_tasks()`` — flat task list for the legacy ``stop_all``.
    """

    def __init__(self) -> None:
        self._tasks: dict[ProcName, asyncio.Task[None]] = {}
        self._spawned_at: dict[ProcName, float] = {}
        self._lock = asyncio.Lock()

    def _spawn(self, name: ProcName) -> asyncio.Task[None]:
        """Create the supervisor coroutine and stamp the spawn time."""
        task = asyncio.create_task(
            _supervise(name),
            name=f"auto-pipeline-{name}",
        )
        self._tasks[name] = task
        self._spawned_at[name] = time.monotonic()
        return task

    async def replace_if_dead(
        self,
        name: ProcName,
    ) -> tuple[asyncio.Task[None], float] | None:
        """Respawn the supervisor for ``name`` only if its task is done.

        Returns:
            ``(new_task, age_s)`` when a respawn happened, where
            ``age_s`` is the wall-clock seconds the dead task lived.
            ``None`` when the task is still alive.
        """
        async with self._lock:
            existing = self._tasks.get(name)
            if existing is None:
                new = self._spawn(name)
                return new, 0.0
            if not existing.done():
                return None
            spawned_at = self._spawned_at.get(name, time.monotonic())
            age_s = max(0.0, time.monotonic() - spawned_at)
            new = self._spawn(name)
            return new, age_s

    def snapshot(self) -> list[tuple[ProcName, asyncio.Task[None]]]:
        """Return a copy of (name, task) pairs — caller must NOT mutate."""
        return list(self._tasks.items())

    def all_tasks(self) -> list[asyncio.Task[None]]:
        """Return only the task objects (for ``stop_all``)."""
        return list(self._tasks.values())


def start_registry() -> SupervisorRegistry:
    """Spawn one supervisor task per ``SUPERVISOR_NAMES`` entry.

    The returned registry stays alive for the duration of the FastAPI
    lifespan; the watchdog polls it every 60s to respawn dead tasks
    (MT-800 FIX B).
    """
    reg = SupervisorRegistry()
    for name in SUPERVISOR_NAMES:
        reg._spawn(name)
    return reg


def start_all(
    *, loop: asyncio.AbstractEventLoop | None = None
) -> list[asyncio.Task[None]]:
    """Schedule a supervisor task per managed proc. Returns the task list.

    Back-compat shim — new callers should prefer ``start_registry``
    so the lifespan watchdog can respawn dead tasks (MT-800 FIX B).
    """
    del loop  # MT-800: registry uses ``asyncio.get_running_loop`` implicitly.
    reg = start_registry()
    return reg.all_tasks()


async def watchdog(
    registry: SupervisorRegistry,
    *,
    interval_s: float = 60.0,
) -> None:
    """Poll the registry every ``interval_s`` and respawn dead tasks.

    MT-800 FIX B — without this watchdog a supervisor that died
    silently (e.g. an ``InvalidRequestError`` escaping the helper's
    teardown) stayed dead until the next container restart, which in
    prod meant 5 days of zero ingest. The watchdog logs
    ``supervisor.task_dead_restarted name=X age_s=N`` whenever it has
    to fire and exits cleanly on cancellation.

    Args:
        registry: Live :class:`SupervisorRegistry` from ``start_registry``.
        interval_s: Poll cadence; defaults to 60s per the ticket spec.
    """
    while True:
        try:
            await asyncio.sleep(interval_s)
        except asyncio.CancelledError:
            raise
        try:
            for name, _task in registry.snapshot():
                replaced = await registry.replace_if_dead(name)
                if replaced is None:
                    continue
                _new, age_s = replaced
                logger.error(
                    "supervisor.task_dead_restarted name=%s age_s=%.0f",
                    name,
                    age_s,
                )
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("supervisor.watchdog_tick_failed")


async def stop_all(
    tasks: list[asyncio.Task[None]] | SupervisorRegistry,
) -> None:
    """Cancel supervisor tasks and swallow the cancellation.

    Accepts either the legacy ``list[Task]`` shape or a
    :class:`SupervisorRegistry` so the lifespan can hand the registry
    in directly without a manual ``.all_tasks()`` call.
    """
    if isinstance(tasks, SupervisorRegistry):
        tasks = tasks.all_tasks()
    for t in tasks:
        t.cancel()
    for t in tasks:
        with suppress(asyncio.CancelledError, Exception):
            await t
