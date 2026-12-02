"""API-side enqueue helper for the curated runner registry (MT-11).

:func:`dispatch` is the single entry point any API route uses to push a
job onto the worker queue. It:

1. Resolves the registry name through :func:`core.runners.job_registry.resolve`
   (raising on unknown names — no free callables on the queue).
2. Inserts an ``agent_runs`` row in ``status='queued'`` so the SSE list
   endpoint and the cancel path have a stable id immediately.
3. Hands the job to RQ with a stable ``job_id`` derived from the run id
   (so retries / introspection are deterministic).

Plan + cap gating lives in :mod:`api.deps.plans` (MT-08). The route
declares ``Depends(require_plan(...))`` + ``Depends(consume_cap(...))``
on the start endpoint; this module is the *post-gate* hop. Re-running
the gates here would double-charge the daily counter — so we don't.

Idempotency: on ``agent.run_user_tick``, refuse to enqueue when the user
already has a non-terminal run (``queued`` or ``running``). Returns the
existing run_id instead of creating a duplicate. Other registry names
allow concurrent runs (each one-shot stands alone).

MT-154 — plan-priority queue routing. Plus / Pro users land on
``hireex-paid`` and are drained first by the worker; everyone else
(Free, unknown plan) lands on ``hireex-free``. The lookup hits a
60 s Redis cache so the dispatch hot path stays sub-millisecond; the
LS webhook calls :func:`invalidate_plan_cache` on tier change so a
new upgrade picks up the right queue immediately.
"""

from __future__ import annotations

import contextlib
import logging
import time
from typing import Any
from uuid import UUID, uuid4

from redis import Redis
from rq import Queue
from sqlalchemy import text
from sqlmodel import Session

from core.runners.agent_runner import (
    _redis_db,
    _redis_url,
    _rq_redis_url,
    _sync_engine,
)
from core.runners.job_registry import resolve

logger = logging.getLogger(__name__)


# Queue names pinned per MT-154: paid plans drain first, free-tier
# behind. The legacy single ``hireex-ops`` queue is retained as
# ``RQ_QUEUE_NAME`` so existing imports keep resolving — it now aliases
# the free queue (the single-tenant CLI path historically dispatched on
# this name and is functionally equivalent to a free user there).
PAID_QUEUE_NAME: str = "hireex-paid"
FREE_QUEUE_NAME: str = "hireex-free"
QUEUES_BY_PRIORITY: tuple[str, ...] = (PAID_QUEUE_NAME, FREE_QUEUE_NAME)
RQ_QUEUE_NAME: str = FREE_QUEUE_NAME  # back-compat alias


# Names whose pending-run count is enforced to exactly 1 per user. The
# tick loop is long-lived; a second concurrent enqueue is almost always
# a misclick — return the existing run instead of stacking ticks.
_SINGLETON_NAMES: frozenset[str] = frozenset({"agent.run_user_tick"})

# Default RQ timeouts. The 4 h job timeout is the
# ``HIREEX_AGENT__MAX_RUN_SECONDS`` default; result + failure TTLs let
# the operator inspect outcomes for a day / week respectively before RQ
# garbage-collects. MT-154: free-tier jobs cap at 30 min so a runaway
# free tick cannot starve a paid customer for hours.
_DEFAULT_JOB_TIMEOUT: int = 14400
_FREE_JOB_TIMEOUT: int = 1800
_RESULT_TTL_SECONDS: int = 86400
_FAILURE_TTL_SECONDS: int = 604800

# MT-154: 60 s Redis cache for the plan lookup so the dispatch hot path
# does not hammer Postgres. LS webhook invalidates on tier change.
_PLAN_CACHE_TTL_SECONDS: int = 60
_PAID_PLANS: frozenset[str] = frozenset({"plus", "pro"})

# MT-595: single-flight gate around the plan-cache cold miss. Lock TTL
# (30 s) is the upper bound on how long a stuck leader can block peers;
# pollers fall through to their own DB read after 1 s so a deadlocked
# leader never starves the next dispatch more than a second.
_PLAN_LOCK_TTL_SECONDS: int = 30
_PLAN_LOCK_POLL_TIMEOUT: float = 1.0
_PLAN_LOCK_POLL_INTERVAL: float = 0.05


class DispatchError(RuntimeError):
    """Raised on any enqueue failure that is not a plan/cap gate."""


def _make_rq_queue(name: str = FREE_QUEUE_NAME) -> Queue:
    """Return the RQ queue ``name`` (DB-3 by default).

    Uses the canonical :func:`_rq_redis_url` so the worker drains the
    exact same DB this enqueues onto (MT-150). The argument defaults
    to the free-tier queue so existing call sites that did not
    discriminate by plan still work; MT-154's paid path passes the
    paid queue name explicitly.
    """
    conn = Redis.from_url(_rq_redis_url())
    return Queue(name, connection=conn)


def _resolve_queue(plan: str) -> str:
    """Pick the right queue name for ``plan`` (MT-154).

    Plus and Pro users land on the paid queue; everyone else (Free,
    unknown, malformed) lands on the free queue. This is a one-way
    deterministic map — the worker drains paid first, then free.
    """
    return PAID_QUEUE_NAME if plan in _PAID_PLANS else FREE_QUEUE_NAME


def _plan_cache_redis_url() -> str:
    """Return the cache-DB Redis URL for the plan-cache (MT-594).

    MT-594 split-brain fix: pre-fix, the plan-cache lived on DB-3 (the
    RQ queue's DB) while every other piece of cache state lived on DB-0
    — invalidation was a two-DB story for the LS webhook and the
    operator dashboard reported the wrong hit-rate. Now the plan-cache
    sits on the same DB as the rest of the cache namespace.

    Strips any trailing ``/<db>`` from the raw URL so the cache DB is
    always ``/0``, matching ``REDIS_URL`` in the api / web compose
    services.
    """
    import re

    raw = _redis_url()
    head, _, qs = raw.partition("?")
    head = re.sub(r"/(?:\d+/?)?$", "", head)
    suffix = f"?{qs}" if qs else ""
    return f"{head}/0{suffix}"


def _lookup_plan(session: Session, user_id: UUID) -> str:
    """Return the user's current plan slug, with a 60 s Redis cache.

    The hot path (one Redis GET) avoids hitting Postgres on every
    enqueue. On any cache fault we fall back to the DB read; on a DB
    miss we return ``"free"`` as the safe default (a free user may
    legitimately exist without a plan column, but we never want to
    grant paid priority to an unknown user).

    MT-594: cache key now lives on DB-0 (the canonical cache DB) — see
    :func:`_plan_cache_redis_url` for the rationale.

    MT-595: cold-cache miss is single-flighted via ``SET NX EX`` so a
    burst of N dispatches on the same user runs ONE Postgres read; the
    rest poll Redis up to ``_PLAN_LOCK_POLL_TIMEOUT`` seconds for the
    leader's write before degrading to their own DB read.
    """
    cache_key = f"user:plan:{user_id}"
    lock_key = f"{cache_key}:lock"

    def _read_cache(c: Redis) -> str | None:
        cached = c.get(cache_key)
        if cached is None:
            return None
        value = cached.decode() if isinstance(cached, bytes) else str(cached)
        return value or None

    client: Redis | None
    try:
        client = Redis.from_url(_plan_cache_redis_url())
        hit = _read_cache(client)
        if hit:
            return hit
    except Exception:
        client = None

    # Single-flight gate: only the leader hits Postgres on a cold key.
    acquired = False
    if client is not None:
        try:
            acquired = bool(
                client.set(lock_key, "1", ex=_PLAN_LOCK_TTL_SECONDS, nx=True),
            )
        except Exception:
            acquired = False

    if client is not None and not acquired:
        deadline = time.monotonic() + _PLAN_LOCK_POLL_TIMEOUT
        while time.monotonic() < deadline:
            time.sleep(_PLAN_LOCK_POLL_INTERVAL)
            try:
                hit = _read_cache(client)
            except Exception:
                break
            if hit:
                return hit

    try:
        row = session.execute(
            text("SELECT plan FROM users WHERE id = :uid"),
            {"uid": str(user_id)},
        ).first()
        plan = str(row[0]) if row and row[0] else "free"
    except Exception:
        plan = "free"

    if client is not None:
        with contextlib.suppress(Exception):
            client.set(cache_key, plan, ex=_PLAN_CACHE_TTL_SECONDS)
        if acquired:
            with contextlib.suppress(Exception):
                client.delete(lock_key)
    return plan


def invalidate_plan_cache(user_id: UUID | str) -> None:
    """Drop the cached plan slug for ``user_id`` (MT-154).

    Called from the LS webhook handler whenever the user's tier changes
    so the next dispatch picks up the new plan immediately, instead of
    waiting up to 60 s for the cache to expire naturally.

    MT-594: invalidation targets the cache DB (DB-0); pre-fix the LS
    webhook cleared a key on DB-3 while the lookup wrote to whichever DB
    the import path resolved first.
    """
    uid = user_id if isinstance(user_id, UUID) else UUID(str(user_id))
    try:
        client = Redis.from_url(_plan_cache_redis_url())
        client.delete(f"user:plan:{uid}")
    except Exception:
        logger.debug("dispatch.plan_cache_delete_failed user_id=%s", uid)


def _existing_active_run_id(session: Session, user_id: UUID, name: str) -> UUID | None:
    """Return the id of a non-terminal run for ``(user_id, name)`` if any."""
    row = session.execute(
        text(
            "SELECT id FROM agent_runs "
            "WHERE user_id = :uid AND registry_name = :name "
            "AND status IN ('queued', 'running') "
            "ORDER BY created_at DESC LIMIT 1",
        ),
        {"uid": str(user_id), "name": name},
    ).first()
    if row is None:
        return None
    raw = row[0]
    return raw if isinstance(raw, UUID) else UUID(str(raw))


def _insert_run_row(
    session: Session,
    run_id: UUID,
    user_id: UUID,
    name: str,
) -> None:
    """Insert the ``agent_runs`` row in ``queued`` state."""
    session.execute(
        text(
            "INSERT INTO agent_runs (id, user_id, registry_name, status) "
            "VALUES (:id, :uid, :name, 'queued')",
        ),
        {"id": str(run_id), "uid": str(user_id), "name": name},
    )


def dispatch(
    name: str,
    user_id: UUID | str,
    args: dict[str, Any] | None = None,
) -> str:
    """Enqueue a curated job by name. Returns the new ``agent_runs.id``.

    Args:
        name: Registry name. Must be a key in
            :data:`core.runners.job_registry.JOBS`.
        user_id: The owning user. Stored on the run row + forwarded to
            the job body so the worker can scope state by tenant.
        args: Optional job-body kwargs. Forwarded verbatim under the
            ``args`` keyword on the registered callable; never used to
            select the callable.

    Returns:
        The ``agent_runs.id`` (UUID string). Idempotent for
        :data:`_SINGLETON_NAMES`: returns the existing active run id
        when one is in flight.

    Raises:
        ValueError: ``name`` is not registered.
        DispatchError: The enqueue failed (transient Redis or DB error).

    The plan-gate (``require_plan``) + cap (``consume_cap``) live on the
    route as ``Depends(...)`` factories from :mod:`api.deps.plans`. They
    run BEFORE this function — re-running them here would double-charge
    the daily counter and break the route's gate / 402 / 429 contract.

    MT-154: the user's plan is read inside the same DB session as the
    run-row insert, then mapped to the paid / free queue. Free-tier
    jobs cap at 30 min wall-clock so a runaway free tick cannot starve
    paid customers waiting for the worker.
    """
    fn = resolve(name)  # raises ValueError on unknown name
    uid = user_id if isinstance(user_id, UUID) else UUID(str(user_id))

    engine = _sync_engine()
    with Session(engine) as session:
        # Idempotency: singleton names short-circuit on existing run.
        if name in _SINGLETON_NAMES:
            existing = _existing_active_run_id(session, uid, name)
            if existing is not None:
                logger.info(
                    "dispatch.idempotent_hit user_id=%s name=%s run_id=%s",
                    uid,
                    name,
                    existing,
                )
                return str(existing)

        run_id = uuid4()
        _insert_run_row(session, run_id, uid, name)
        # MT-154: resolve the user's plan inside the same session so
        # the row insert and the queue routing agree on one view of
        # ``users``. Cached for 60 s in Redis; LS webhook invalidates.
        plan = _lookup_plan(session, uid)
        session.commit()

    queue_name = _resolve_queue(plan)
    job_timeout = (
        _DEFAULT_JOB_TIMEOUT if queue_name == PAID_QUEUE_NAME else _FREE_JOB_TIMEOUT
    )

    # Enqueue AFTER the row is committed so a worker that picks the job
    # up first cannot ``UPDATE`` a row that does not yet exist.
    try:
        queue = _make_rq_queue(queue_name)
        queue.enqueue(
            fn,
            kwargs={
                "user_id": str(uid),
                "run_id": str(run_id),
                "args": args or {},
            },
            job_id=str(run_id),
            job_timeout=job_timeout,
            result_ttl=_RESULT_TTL_SECONDS,
            failure_ttl=_FAILURE_TTL_SECONDS,
        )
        logger.info(
            "dispatch.enqueue_ok user_id=%s name=%s run_id=%s plan=%s queue=%s",
            uid,
            name,
            run_id,
            plan,
            queue_name,
        )
    except Exception as exc:
        # Roll the run row to ``failed`` so the SSE list endpoint shows
        # the user the enqueue failure rather than a phantom queued
        # row that no worker will ever pick up.
        logger.exception(
            "dispatch.enqueue_failed user_id=%s name=%s run_id=%s",
            uid,
            name,
            run_id,
        )
        try:
            with Session(engine) as session:
                session.execute(
                    text(
                        "UPDATE agent_runs SET status = 'failed', "
                        "finished_at = now(), exit_code = 1 "
                        "WHERE id = :id",
                    ),
                    {"id": str(run_id)},
                )
                session.commit()
        except Exception:
            logger.exception("dispatch.cleanup_failed run_id=%s", run_id)
        raise DispatchError(f"enqueue failed for {name!r}") from exc

    return str(run_id)


def signal_cancel(user_id: UUID | str, run_id: UUID | str) -> None:
    """Flip the DB cancel flag + publish on the pub/sub channel.

    The pub/sub publish is the fast signal (sub-second cancel latency
    in the runner). The DB flag is the persistent fallback for a redis
    flap. Best-effort: a partial failure (e.g. Redis down) leaves the
    DB flag set, which the runner will pick up within ~1 s.
    """
    uid = user_id if isinstance(user_id, UUID) else UUID(str(user_id))
    rid = run_id if isinstance(run_id, UUID) else UUID(str(run_id))

    engine = _sync_engine()
    with Session(engine) as session:
        session.execute(
            text(
                "UPDATE agent_runs SET cancel_signaled = TRUE "
                "WHERE id = :id AND status IN ('queued', 'running')",
            ),
            {"id": str(rid)},
        )
        session.commit()

    try:
        client = Redis.from_url(_redis_url(), db=_redis_db())
        client.publish(f"agent:cancel:{uid}", str(rid))
    except Exception:
        # Pub/sub is the fast path; DB flag is already flipped so the
        # runner will still cancel within ~1 s.
        logger.exception(
            "dispatch.signal_cancel.pubsub_failed user_id=%s run_id=%s",
            uid,
            rid,
        )


__all__ = [
    "FREE_QUEUE_NAME",
    "PAID_QUEUE_NAME",
    "QUEUES_BY_PRIORITY",
    "RQ_QUEUE_NAME",
    "DispatchError",
    "dispatch",
    "invalidate_plan_cache",
    "signal_cancel",
]
