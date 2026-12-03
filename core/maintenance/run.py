"""Stand-alone CLI entry-point for the maintenance package (MT-13).

Usage:

    python -m core.maintenance.run retention_sweep
    python -m core.maintenance.run verify_jobs_sweep
    python -m core.maintenance.run score_lock_sweep

Any task id of the periodic table (``core.discovery.periodic``) is
accepted, whatever ``HIREEX_DISABLE_MAINTENANCE_JOBS`` holds: the
opt-out governs the schedulers, not an explicit operator run.

Each invocation runs exactly one job under the same advisory-lock /
audit-row wrapper as the scheduler. Useful for ad-hoc operator
verification (see ``Verification`` section of the MT-13 ticket).

Returns exit code 0 on success, 2 on lock-held (a sibling replica was
the owner of the wall-second), 1 on any other failure.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys

from core.discovery.periodic import (
    PeriodicTask,
    load_periodic_tasks,
    run_periodic_task,
)


log = logging.getLogger("core.maintenance.run")


def _parse_argv(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m core.maintenance.run")
    valid = tuple(task["task_id"] for task in load_periodic_tasks())
    parser.add_argument("job", choices=valid)
    return parser.parse_args(argv)


def _find_task(name: str) -> PeriodicTask:
    for task in load_periodic_tasks():
        if task["task_id"] == name:
            return task
    msg = f"unknown job name: {name}"
    raise KeyError(msg)


async def _amain(task: PeriodicTask) -> int:
    """Run one job synchronously; return the process exit code.

    MT-156: must use ``get_maintenance_session`` (BYPASSRLS), NOT
    ``get_session`` (RLS-gated runtime role). Operator-facing CLI
    runbook reported ``rows_touched=0`` while real backlog rotted
    because RLS hid every row the operator did not own.
    """

    # role probe in get_maintenance_engine fires only on actual CLI use.
    from sqlalchemy import text

    from core.db.engine import get_maintenance_session

    task_id = task["task_id"]
    body_kwargs: dict[str, object] = {}
    if task_id == "cap_recycler":
        from core.cache.redis_helper import cache

        await cache.connect()
        if cache.client is None:
            log.error("cap_recycler.cli.no_redis_client")
            return 1
        body_kwargs["client"] = cache.client

    # Surface the connecting role at INFO so the operator sees the
    # BYPASSRLS confirmation at the head of every CLI run; mirrors the
    # boot-time guard in get_maintenance_engine (MT-151).
    try:
        async with get_maintenance_session() as probe:
            role = (await probe.execute(text("SELECT current_user"))).scalar()
        log.info("maint.cli.role=%s job=%s", role, task_id)
    except RuntimeError:
        # get_maintenance_engine raised loudly because the role is the
        # runtime one — propagate as exit 1 with the original message.
        log.exception("maintenance.run.bad_role name=%s", task_id)
        return 1

    try:
        result = await run_periodic_task(
            get_maintenance_session,
            task,
            **body_kwargs,
        )
    except Exception:
        log.exception("maintenance.run.failed name=%s", task_id)
        return 1
    if result is None:
        return 2  # lock-held — exit code 2 so callers can branch on it.
    return 0


def main(argv: list[str] | None = None) -> int:
    """Synchronous CLI shim."""
    logging.basicConfig(level=logging.INFO)
    args = _parse_argv(argv)
    task = _find_task(args.job)
    return asyncio.run(_amain(task))


if __name__ == "__main__":  # pragma: no cover — CLI entry-point
    sys.exit(main())
