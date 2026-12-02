"""RQ job bodies for the agent lifecycle (MT-11).

Each job takes ``user_id`` as its first kwarg and returns a POSIX-style
exit code (``0`` ok, ``1`` error, ``130`` cancelled). The bodies wrap
:class:`core.agents.coordinator.Coordinator` (built per-job inside the
worker, NOT process-globally) and poll a Redis pub/sub cancel channel
every 300 ms on key ``agent:cancel:{user_id}``.

Run lifecycle written into ``agent_runs``:

  ``queued`` (set by dispatch) → ``running`` (here) →
  ``succeeded`` | ``failed`` | ``cancelled`` (here, on exit).

The cancel mechanism is two-track for resilience:

1. Redis pub/sub on ``agent:cancel:{user_id}`` — instant signal,
   sub-second cancel latency.
2. ``agent_runs.cancel_signaled`` — the persistent flag. The polling
   loop checks the DB every ~1 s as a belt-and-braces guard against a
   transient Redis flap that drops the pub/sub message.

When MT-14 lands the user-aware coordinator, the ``_build_coordinator``
helper here can be replaced by a single ``Coordinator(user_id=...)``
constructor without changing any caller in this module.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
import json
import logging
import os
import time
import traceback
from typing import Any
from uuid import UUID

from redis import Redis
from sqlalchemy import text
from sqlmodel import Session, create_engine

logger = logging.getLogger(__name__)


# Cancel-poll cadence. Match the SSE log-stream tick so the operator's
# "stop" click takes effect inside one heartbeat at the worst.
_CANCEL_POLL_SECONDS: float = 0.3

# Belt-and-braces DB cancel-flag check cadence (in addition to pub/sub).
_DB_CANCEL_CHECK_SECONDS: float = 1.0

# MT-573: soft wall-clock cap on a single ``run_user_tick`` invocation.
# Pre-fix a wedged paid tick (slow LLM 5xx loop / hung httpx call /
# coordinator stuck inside a single tick) blocked the only paid worker
# for up to ``_DEFAULT_JOB_TIMEOUT`` (4 h) — every other paid user's
# tick sat queued behind it, defeating the whole point of the paid
# priority queue. The soft cap fires after this many seconds: we call
# ``coord.stop()`` and return ``"failed"`` so the worker frees up
# while the operator still has 30+ minutes of headroom before the
# hard RQ ``job_timeout`` reaps the whole job. 600s = 10 minutes.
_TICK_SOFT_TIMEOUT_SECONDS: float = 600.0
# Cadence at which we emit the wall-clock-breach WARNING after the soft
# cap fires — gives ops a structured signal before the hard timeout.
_TICK_BREACH_WARN_SECONDS: float = 60.0

# Cap on log_tail kept on the AgentRun row. 256 KiB is the value pinned
# by ticket §7; trim the head when we cross that.
_LOG_TAIL_KB: int = 256
_LOG_TAIL_BYTES: int = _LOG_TAIL_KB * 1024


# --------------------------------------------------------------------------- #
# Sync DB helpers — RQ workers run on a thread, not an event loop. The
# AgentRun row writes are short and benefit from sync execution.
# --------------------------------------------------------------------------- #


def _sync_db_url() -> str:
    """Resolve the sync Postgres URL for ``agent_runs`` writes.

    The async app uses ``postgresql+asyncpg://...``. Inside the RQ
    worker we want a sync engine, so swap the driver to ``psycopg2``
    when present, else plain ``postgresql://``. The DSN itself comes
    from ``DATABASE_URL`` first (matches docker-compose) then
    ``HIREEX_DB__URL``.
    """
    raw = os.environ.get("DATABASE_URL") or os.environ.get("HIREEX_DB__URL", "")
    if not raw:
        # Sensible local default that mirrors docker-compose.
        return "postgresql://hireex:hireex@localhost:5432/hireex"
    # Strip any async driver tag — the sync engine doesn't speak asyncpg.
    return raw.replace("+asyncpg", "").replace("+psycopg", "")


def _sync_engine() -> Any:
    """Lazy-construct the sync engine. Module-global cache is fine here:
    each RQ job runs in its own process or a worker-pinned thread; no
    cross-event-loop concerns the way the async path has."""
    global _ENGINE  # noqa: PLW0603 — intentional process-level cache
    try:
        return _ENGINE
    except NameError:
        _ENGINE = create_engine(_sync_db_url(), pool_pre_ping=True, future=True)
        return _ENGINE


def _redis_url() -> str:
    """Return the Redis URL for the runner's pub/sub + cap subsystem."""
    return os.environ.get("REDIS_URL", "redis://localhost:6379")


def _redis_db() -> int:
    """Return the RQ Redis DB number (DB-3 per pre-ticket §11.11)."""
    raw = os.environ.get("HIREEX_REDIS__RQ_DB", "3")
    try:
        return int(raw)
    except ValueError:
        return 3


def _rq_redis_url() -> str:
    """Return the canonical RQ Redis URL with DB-N forced into the path.

    Single source of truth shared by :mod:`core.runners.dispatch` (enqueue)
    and :mod:`core.runners.run_worker` (drain). Both sides MUST use this
    helper so the dispatcher and worker target the same Redis DB —
    otherwise enqueued jobs sit on one DB while the worker blocks on
    BLPOP against another. See MT-150.
    """
    import re

    raw = _redis_url()
    db = _redis_db()
    head, _, qs = raw.partition("?")
    # Strip a trailing /<digits>/?  OR  a bare trailing slash before
    # re-appending the canonical /<db> segment.
    head = re.sub(r"/(?:\d+/?)?$", "", head)
    suffix = f"?{qs}" if qs else ""
    return f"{head}/{db}{suffix}"


def _open_run_row(run_id: UUID) -> None:
    """Flip ``agent_runs.{status,started_at,pid}`` on job pick-up.

    The row was inserted as ``queued`` by ``dispatch.dispatch``; here we
    flip it to ``running`` and stamp the worker pid. ``UPDATE … WHERE
    status='queued'`` keeps the call idempotent in the unlikely event
    RQ retries the job after a crash mid-pickup.
    """
    engine = _sync_engine()
    with Session(engine) as session:
        session.execute(
            text(
                "UPDATE agent_runs SET status = 'running', "
                "started_at = now(), pid = :pid "
                "WHERE id = :id AND status = 'queued'",
            ),
            {"id": str(run_id), "pid": os.getpid()},
        )
        session.commit()


def _close_run_row(
    run_id: UUID,
    *,
    status: str,
    exit_code: int,
    log_tail: str | None = None,
) -> None:
    """Stamp the terminal columns on the ``agent_runs`` row.

    Called from every exit path — success, cancellation, or crash.
    Failure-to-write here is logged but never raised: the worker has
    already done its job and the API can fall back to the next-tick
    janitor (MT-08) to reconcile a stale ``running`` row.
    """
    engine = _sync_engine()
    tail = (log_tail or "")[-_LOG_TAIL_BYTES:] if log_tail is not None else None
    try:
        with Session(engine) as session:
            session.execute(
                text(
                    "UPDATE agent_runs "
                    "SET status = :status, finished_at = now(), "
                    "    exit_code = :exit_code, "
                    "    log_tail = COALESCE(:log_tail, log_tail) "
                    "WHERE id = :id",
                ),
                {
                    "id": str(run_id),
                    "status": status,
                    "exit_code": exit_code,
                    "log_tail": tail,
                },
            )
            session.commit()
    except Exception:
        logger.exception("agent_runner.close_run_row failed run_id=%s", run_id)


# ---------------------------------------------------------------------------
# MT-157: dead-letter capture. Inserts a ``agent_dead_letter`` row when a
# job body has exhausted its retry budget, so the operator keeps the
# stack trace + payload past RQ's 7-day failure-registry TTL.
# ---------------------------------------------------------------------------


def _record_dead_letter(
    *,
    run_id: UUID,
    user_id: UUID,
    registry_name: str,
    exc: BaseException,
    tb_text: str,
    payload: dict[str, Any] | None,
) -> None:
    """Insert one ``agent_dead_letter`` row. Best-effort; never raises."""
    engine = _sync_engine()
    body = (tb_text or "")[-_LOG_TAIL_BYTES:]
    repr_ = (f"{type(exc).__name__}: {exc}")[:512]
    safe_payload = json.dumps(payload or {}, default=str)
    try:
        with Session(engine) as session:
            session.execute(
                text(
                    "INSERT INTO agent_dead_letter "
                    "(run_id, user_id, registry_name, exc_repr, "
                    " traceback, payload) "
                    "VALUES (:rid, :uid, :name, :repr_, :tb, "
                    "        CAST(:payload AS JSONB))",
                ),
                {
                    "rid": str(run_id),
                    "uid": str(user_id),
                    "name": registry_name,
                    "repr_": repr_,
                    "tb": body,
                    "payload": safe_payload,
                },
            )
            session.commit()
    except Exception:
        logger.exception(
            "agent_runner.dead_letter_insert_failed run_id=%s",
            run_id,
        )


def _capture_traceback() -> str:
    """Return the current exception's formatted traceback (8 KiB cap)."""
    return traceback.format_exc()[-_LOG_TAIL_BYTES:]


def _read_cancel_flag(run_id: UUID) -> bool:
    """Return ``True`` when the DB-side cancel flag is flipped.

    The pub/sub channel is the fast path; this function is the slow
    fallback so a dropped pub/sub message still terminates the run.
    """
    engine = _sync_engine()
    try:
        with Session(engine) as session:
            row = session.execute(
                text(
                    "SELECT cancel_signaled FROM agent_runs WHERE id = :id",
                ),
                {"id": str(run_id)},
            ).first()
            return bool(row and row[0])
    except Exception:
        logger.exception("agent_runner.read_cancel_flag failed run_id=%s", run_id)
        return False


# --------------------------------------------------------------------------- #
# Cancel watcher — runs on its own asyncio task inside the job's loop.
# --------------------------------------------------------------------------- #


def _cancel_subscriber(user_id: UUID) -> Any:
    """Open a Redis pub/sub subscription on ``agent:cancel:{user_id}``.

    Returns the subscriber handle. Caller is responsible for ``close()``
    on the way out. ``ignore_subscribe_messages=True`` keeps
    ``get_message`` from yielding the initial subscribe ack.
    """
    client = Redis.from_url(_redis_url(), db=_redis_db())
    pubsub = client.pubsub(ignore_subscribe_messages=True)
    pubsub.subscribe(f"agent:cancel:{user_id}")
    return pubsub


def _build_cancel_check(
    pubsub: Any,
    run_id: UUID,
) -> Any:
    """Return a closure that returns ``True`` when cancel was signalled.

    The closure is poll-friendly: each call is non-blocking. Pub/sub is
    the fast path (sub-millisecond); the DB poll is the slow fallback
    (1 s cadence) so a transient Redis flap does not leak a runaway
    coordinator past ``/agent/stop``.
    """
    last_db_check: list[float] = [0.0]

    def _check() -> bool:
        try:
            msg = pubsub.get_message(timeout=0.0)
        except Exception:
            msg = None
        if msg and msg.get("type") == "message":
            return True
        now = time.monotonic()
        if now - last_db_check[0] > _DB_CANCEL_CHECK_SECONDS:
            last_db_check[0] = now
            if _read_cancel_flag(run_id):
                return True
        return False

    return _check


async def _drive_coordinator_with_cancel(
    coord: Any,
    cancel_check: Any,
    *,
    daemon: bool,
) -> str:
    """Drive the coordinator through ticks until cancel or completion.

    Args:
        coord: A built coordinator (see ``_build_coordinator``).
        cancel_check: Synchronous predicate; truthy when cancel was
            signalled. Polled every ``_CANCEL_POLL_SECONDS`` between
            ticks.
        daemon: When ``True``, loops on ``run_one_tick`` until cancel.
            When ``False``, runs a single tick and returns.

    Returns:
        ``"succeeded"``, ``"cancelled"``, or ``"failed"``.

    The function reuses the coordinator's existing ``stop()`` /
    ``run_one_tick()`` API — no new state on the coordinator itself.
    """
    # MT-573: enforce a soft wall-clock cap on the WHOLE invocation so
    # a single wedged tick cannot block every other paid user's run.
    # ``asyncio.wait_for`` is a no-op shim for the one-shot path
    # (the inner ``run_one_tick`` is the same call), and a real
    # ceiling on the daemon path.
    started_at = asyncio.get_event_loop().time()

    # One-shot path: a single tick, with a cancel pre-check.
    if not daemon:
        if cancel_check():
            return "cancelled"
        try:
            await asyncio.wait_for(
                coord.run_one_tick(),
                timeout=_TICK_SOFT_TIMEOUT_SECONDS,
            )
        except TimeoutError:
            logger.warning(
                "agent.tick.wall_clock_breach soft_timeout=%.0fs daemon=False",
                _TICK_SOFT_TIMEOUT_SECONDS,
            )
            try:
                await coord.stop()
            except Exception:
                logger.exception("agent_runner.stop_after_breach_failed")
            return "failed"
        return "succeeded"

    # Daemon path: tick loop with cancel polling between ticks.
    next_breach_warn_at = started_at + _TICK_SOFT_TIMEOUT_SECONDS
    while True:
        # MT-573: soft wall-clock cap. Breach trips a stop() + failed
        # so the worker frees up; a periodic WARNING ladder runs while
        # the breach persists so ops gets the signal before RQ's hard
        # job_timeout reaps the whole job.
        elapsed = asyncio.get_event_loop().time() - started_at
        if elapsed >= _TICK_SOFT_TIMEOUT_SECONDS:
            now = asyncio.get_event_loop().time()
            if now >= next_breach_warn_at:
                logger.warning(
                    "agent.tick.wall_clock_breach elapsed=%.0fs daemon=True",
                    elapsed,
                )
                next_breach_warn_at = now + _TICK_BREACH_WARN_SECONDS
            try:
                await coord.stop()
            except Exception:
                logger.exception("agent_runner.stop_after_breach_failed")
            return "failed"
        if cancel_check():
            await coord.stop()
            return "cancelled"
        # MT-573: bound the in-flight tick by the remaining wall-clock
        # budget so a single hung ``run_one_tick`` cannot hold the
        # worker past the soft cap. The outer breach-check above will
        # have already returned ``"failed"`` once we re-enter the loop;
        # this inner wait_for is the inside-tick belt-and-braces.
        remaining = max(
            1.0,
            _TICK_SOFT_TIMEOUT_SECONDS - (asyncio.get_event_loop().time() - started_at),
        )
        try:
            await asyncio.wait_for(coord.run_one_tick(), timeout=remaining)
        except TimeoutError:
            logger.warning(
                "agent.tick.wall_clock_breach inside_tick=True remaining=%.0fs",
                remaining,
            )
            try:
                await coord.stop()
            except Exception:
                logger.exception("agent_runner.stop_after_breach_failed")
            return "failed"
        except Exception:
            logger.exception("agent_runner.tick crash user-side")
            return "failed"
        # Sleep with cancel-poll cadence so cancellation latency is
        # bounded by ``_CANCEL_POLL_SECONDS`` even when ticks finish
        # back-to-back with no internal sleep.
        for _ in range(int(1.0 / _CANCEL_POLL_SECONDS)):
            if cancel_check():
                await coord.stop()
                return "cancelled"
            await asyncio.sleep(_CANCEL_POLL_SECONDS)


def _build_coordinator(user_id: UUID) -> Any:
    """Construct a per-user :class:`Coordinator` inside the worker.

    Mirrors the legacy ``api.routes.agent._build_coordinator`` factory
    but parameterises on ``user_id`` so a worker process holds no
    cross-tenant state. The build is deferred (function-scope imports)
    because pulling :mod:`core.agents.coordinator` at module-load
    triggers the full ``core.agents`` package init, which in turn
    imports :mod:`core.config` mid-bootstrap — see the routes module
    for the long-form note on the partial-init circular.
    """
    from core.agents.audit import hmac_secret_from_env
    from core.agents.audit_log import AuditLog
    from core.agents.coordinator import Coordinator
    from core.agents.scheduler import PriorityScheduler
    from core.agents.state import GraphState
    from core.config import get_settings_for_user
    from core.db.engine import get_session
    from core.llm.backends.openrouter import OpenRouterBackend

    settings = get_settings_for_user(str(user_id))
    config = settings.agent_config.model_copy(update={"enabled": True})
    # MT-28 (L4): thread the owning user into the OR backend so every
    # probe LLM call (boot_decomposition, classify_signal, relevance_gate,
    # extract_custom_html) bills the per-user sub-key cap. Pre-fix the
    # ctor fell through to ``load_user_settings()`` (admin defaults) and
    # the master key absorbed every probe call without per-tenant L4
    # bookkeeping. ``str(user_id)`` keeps the type the OR backend expects
    # (it accepts ``Any | None`` and stringifies for logging).
    backend = OpenRouterBackend(settings=settings, user_id=str(user_id))
    scheduler = PriorityScheduler(config=config)
    state = GraphState(session_factory=get_session)
    audit = AuditLog(session=None, secret=hmac_secret_from_env())
    return Coordinator(
        config=config,
        backend=backend,
        state=state,
        scheduler=scheduler,
        audit=audit,
        session_factory=get_session,
        # MT-254 / MT-255: thread the owning user through so the wallet
        # + reseed paths can scope themselves correctly.
        user_id=user_id,
    )


# --------------------------------------------------------------------------- #
# Public job bodies — registered in ``core.runners.job_registry``.
# --------------------------------------------------------------------------- #


def run_user_tick(
    *,
    user_id: str,
    run_id: str,
    args: dict[str, Any] | None = None,
) -> int:
    """Per-user agent tick. Long-lived; cancellable via Redis pub/sub.

    Args:
        user_id: The owning user (UUID string).
        run_id: The pre-allocated ``agent_runs.id`` (UUID string).
        args: Optional kwargs forwarded to the coordinator factory
            (reserved; unused in MT-11).

    Returns:
        POSIX exit code: ``0`` success, ``1`` failure, ``130``
        cancellation.

    MT-157: on any crash path the formatted traceback is written into
    ``agent_runs.log_tail`` so the operator can diagnose the failure
    after RQ's 7-day failure registry expires; an
    ``agent_dead_letter`` row is also inserted for persistent forensics.
    """
    payload = dict(args or {})
    uid = UUID(user_id)
    rid = UUID(run_id)
    _open_run_row(rid)
    pubsub = _cancel_subscriber(uid)
    cancel_check = _build_cancel_check(pubsub, rid)

    started = datetime.now(tz=UTC)
    log_tail = _format_log_header(uid, "agent.run_user_tick", started)
    try:
        coord = _build_coordinator(uid)
        verdict = asyncio.run(
            _drive_coordinator_with_cancel(coord, cancel_check, daemon=True),
        )
        if verdict == "cancelled":
            _close_run_row(rid, status="cancelled", exit_code=130, log_tail=log_tail)
            return 130
        if verdict == "failed":
            _close_run_row(rid, status="failed", exit_code=1, log_tail=log_tail)
            return 1
        _close_run_row(rid, status="succeeded", exit_code=0, log_tail=log_tail)
        return 0  # noqa: TRY300 — explicit return on the success branch
    except Exception as exc:
        # MT-157: capture the full traceback so the failure survives
        # past RQ's 7-day registry. Log_tail and dead_letter both carry
        # the same body so operators can correlate without joining.
        tb_text = _capture_traceback()
        logger.exception("agent_runner.run_user_tick crash run_id=%s", rid)
        crash_tail = (log_tail + "\n" + tb_text)[-_LOG_TAIL_BYTES:]
        _close_run_row(
            rid,
            status="failed",
            exit_code=1,
            log_tail=crash_tail,
        )
        _record_dead_letter(
            run_id=rid,
            user_id=uid,
            registry_name="agent.run_user_tick",
            exc=exc,
            tb_text=tb_text,
            payload=payload,
        )
        return 1
    finally:
        try:
            pubsub.close()
        except Exception:
            logger.debug("agent_runner.pubsub.close failed", exc_info=True)


def onboarding_first_run(
    *,
    user_id: str,
    run_id: str,
    args: dict[str, Any] | None = None,
) -> int:
    """MT-06 first-run kick-off (single-tick bridge).

    Bounded one-shot: runs the agent for exactly one tick to seed the
    user's signal tables on first sign-in. Bridges into the MT-06 score
    pipeline once the agent has produced its initial postings — the
    score pass itself rides on Prefect (``flows/score.py``), not on
    this job.
    """
    del args  # reserved
    uid = UUID(user_id)
    rid = UUID(run_id)
    _open_run_row(rid)
    pubsub = _cancel_subscriber(uid)
    cancel_check = _build_cancel_check(pubsub, rid)

    started = datetime.now(tz=UTC)
    log_tail = _format_log_header(uid, "onboarding.first_run", started)
    try:
        coord = _build_coordinator(uid)
        verdict = asyncio.run(
            _drive_coordinator_with_cancel(coord, cancel_check, daemon=False),
        )
        status = "cancelled" if verdict == "cancelled" else verdict
        exit_code = (
            130 if status == "cancelled" else (0 if status == "succeeded" else 1)
        )
        _close_run_row(rid, status=status, exit_code=exit_code, log_tail=log_tail)
        return exit_code  # noqa: TRY300 — explicit return on the success branch
    except Exception:
        logger.exception("agent_runner.onboarding_first_run crash run_id=%s", rid)
        _close_run_row(rid, status="failed", exit_code=1, log_tail=log_tail)
        return 1
    finally:
        try:
            pubsub.close()
        except Exception:
            logger.debug("agent_runner.pubsub.close failed", exc_info=True)


def fanout_score_for_user(
    *,
    user_id: str,
    run_id: str,
    args: dict[str, Any] | None = None,
) -> int:
    """MT-04 score fan-out skeleton — stamps the run, defers the work.

    The actual fan-out lives in :mod:`flows.agent_ingest` (Prefect).
    This job is the RQ-side hook that lets the API enqueue a per-user
    fan-out via the same dispatch contract as the agent lifecycle. The
    body is intentionally trivial in MT-11; MT-04's Prefect wiring will
    fill it out.

    Returns ``0`` so the dispatcher's success metrics aren't poisoned
    by this skeleton. When the Prefect bridge lands, the body becomes a
    ``deployment.run()`` against the active flow.
    """
    del args  # reserved for ``{job_ids: [...], threshold: 0.7}`` etc.
    uid = UUID(user_id)
    rid = UUID(run_id)
    _open_run_row(rid)

    started = datetime.now(tz=UTC)
    log_tail = (
        _format_log_header(uid, "score.fanout_for_user", started)
        + "\nMT-11 skeleton — Prefect bridge lands in MT-04."
    )
    _close_run_row(rid, status="succeeded", exit_code=0, log_tail=log_tail)
    return 0


def _format_log_header(user_id: UUID, job_name: str, started: datetime) -> str:
    """Compose the structured log header that lands in ``log_tail``."""
    return json.dumps(
        {
            "user_id": str(user_id),
            "job": job_name,
            "started_at": started.isoformat(),
            "pid": os.getpid(),
        },
        separators=(",", ":"),
    )


__all__ = [
    "fanout_score_for_user",
    "onboarding_first_run",
    "run_user_tick",
]
