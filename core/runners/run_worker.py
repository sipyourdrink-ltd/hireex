"""``api-worker`` process entry-point (MT-11) + maintenance scheduler boot (MT-13).

This module hosts BOTH the RQ ``Worker`` event-loop (owned by MT-11)
AND the in-process APScheduler that drives the maintenance crons
(owned by MT-13). They share a single process and a single redis
client so the deployment cost of "background job + cron" is one
container, not two.

MT-11 contract (current and forward-compatible):

* :func:`boot_rq_worker` constructs the RQ ``Worker`` and returns it.
  When MT-11 is not merged, this raises ``ModuleNotFoundError`` on the
  ``rq`` import; the maintenance path still boots so the scheduler is
  not blocked on MT-11 landing.

MT-13 contract (this ticket):

* :func:`boot_maintenance_scheduler` starts the APScheduler inside the
  same event loop and returns it.
* :func:`main` wires the two together: scheduler first (so health
  snapshots flow before the worker takes the first job), then the RQ
  ``Worker.work()``. SIGTERM → ``shutdown_scheduler(timeout=10)`` →
  worker exits.

MT-154: the worker now subscribes to BOTH the paid and free queues
in priority order. RQ's ``Worker(queues)`` polls the list left-to-right,
so paid jobs always drain before free-tier ticks.

Tests stub :func:`boot_rq_worker` so the maintenance path can run
without an actual RQ runtime. See
``tests/integration/test_scheduler_ticks.py``.
"""

from __future__ import annotations

import asyncio
from contextlib import suppress
import logging
import signal
from typing import Any

log = logging.getLogger(__name__)


async def _build_redis_client() -> Any:
    """Connect the shared Redis client used by both the worker and the recycler."""
    from core.cache.redis_helper import cache

    if not cache.connected:
        await cache.connect()
    return cache.client


def boot_maintenance_scheduler(redis_client: Any) -> Any:
    """Boot the in-process APScheduler with the five MT-13 jobs.

    Args:
        redis_client: connected ``redis.asyncio.Redis`` for the cap
            recycler. ``None`` is allowed and disables that one job.

    Returns:
        Running ``AsyncIOScheduler``.

    Notes:
        MT-24: the scheduler connects via ``get_maintenance_session``
        which opens connections as ``app_admin`` (``BYPASSRLS``). Every
        cron-driven sweep — retention, cap recycle, billing reconcile,
        monthly credit refill, health snapshot — walks every user's
        rows by design, so RLS bypass is the correct posture. Routes
        served by the API process keep using the runtime ``app_user``
        role and remain RLS-gated.
    """
    from core.db.engine import (
        get_maintenance_session,
    )
    from core.maintenance.scheduler import (
        start_scheduler,
    )

    return start_scheduler(
        session_factory=get_maintenance_session,
        redis_client=redis_client,
    )


def boot_rq_worker() -> Any:
    """Construct the RQ ``Worker`` (MT-11 + MT-154 contracts).

    RQ's ``Worker.__init__`` calls ``connection.client_setname()`` and
    ``connection.client_list()`` synchronously, so it requires a sync
    ``redis.Redis`` client — not ``redis.asyncio.Redis``. A fresh sync
    client is created here from the same ``REDIS_URL`` env-var used by
    the async cache layer; both can coexist against the same Redis instance.

    The actual ``Worker.work()`` invocation lives in :func:`main`. When
    MT-11's ``rq`` dep is not in the tree, this raises ``ModuleNotFoundError``
    — the maintenance path still boots in :func:`main` so cron flows
    even when the dispatcher hasn't shipped.

    The queue order MUST match :data:`core.runners.dispatch.QUEUES_BY_PRIORITY`
    (paid first, free behind); the Redis DB MUST match the dispatcher's
    DB. Both sides resolve through :func:`core.runners.agent_runner._rq_redis_url`
    so they cannot drift (MT-150).
    """
    import redis
    import rq

    from core.runners.agent_runner import _rq_redis_url
    from core.runners.dispatch import QUEUES_BY_PRIORITY

    redis_url = _rq_redis_url()
    sync_client = redis.Redis.from_url(redis_url)
    resolved_db = sync_client.connection_pool.connection_kwargs.get("db")
    log.info(
        "api-worker.rq_redis url=%s db=%s queues=%s",
        redis_url,
        resolved_db,
        QUEUES_BY_PRIORITY,
    )
    # MT-154: paid queue drains first, free queue behind. RQ's
    # ``Worker(queues)`` polls in list order — passing the tuple in
    # priority order is the only change needed for plan-aware routing.
    queues = [rq.Queue(name, connection=sync_client) for name in QUEUES_BY_PRIORITY]
    return rq.Worker(queues, connection=sync_client)


async def _amain() -> None:
    """Boot the maintenance scheduler, then run the RQ worker until SIGTERM."""
    redis_client = await _build_redis_client()
    sched = boot_maintenance_scheduler(redis_client)

    stop_event = asyncio.Event()

    def _on_signal(*_args: object) -> None:  # pragma: no cover — signal handler
        log.info("api-worker.signal received; shutting down")
        stop_event.set()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        with suppress(NotImplementedError):
            loop.add_signal_handler(sig, _on_signal)

    worker = None
    try:
        worker = boot_rq_worker()
        # MT-700-followup: ``Worker.work`` is sync; we run it in the
        # default executor so the asyncio loop stays responsive to
        # SIGTERM and APScheduler ticks. BUT — RQ's
        # ``_install_signal_handlers`` calls ``signal.signal(...)``
        # which only works on the main thread; from inside the
        # executor it raises ``ValueError: signal only works in main
        # thread`` and crashes every spawn → restart loop forever
        # (api-worker container in ``Restarting (0)`` state seen on
        # prod 2026-04-29). The asyncio-side signal handlers we
        # registered above already drive graceful shutdown via
        # ``stop_event``, so RQ's own handlers are redundant — null
        # them out before kicking ``work()`` so the executor path is
        # safe.
        worker._install_signal_handlers = lambda: None
        log.info("api-worker.started worker=%s", worker)
        worker_fut = loop.run_in_executor(None, worker.work)
        done, _ = await asyncio.wait(
            {worker_fut, asyncio.create_task(stop_event.wait())},
            return_when=asyncio.FIRST_COMPLETED,
        )
        for d in done:
            if d.exception():  # pragma: no cover — surfaced via log.
                log.exception("api-worker crashed", exc_info=d.exception())
    except ModuleNotFoundError as exc:
        log.warning(
            "api-worker.rq_unavailable detail=%s "
            "scheduler running solo until MT-11 lands",
            exc,
        )
        await stop_event.wait()
    finally:
        from core.maintenance.scheduler import (
            shutdown_scheduler,
        )

        shutdown_scheduler(sched, timeout=10)


def main() -> None:
    """Synchronous entry-point for the ``api-worker`` container."""
    logging.basicConfig(level=logging.INFO)
    asyncio.run(_amain())


if __name__ == "__main__":  # pragma: no cover — container entry-point
    main()
