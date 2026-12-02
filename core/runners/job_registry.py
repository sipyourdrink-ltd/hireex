"""Curated job-name registry for the RQ-backed runner (MT-11).

NAMED CONTRACT: keys here are the only enqueue-able job names. Anything
not listed cannot reach the queue — :func:`resolve` raises
:class:`ValueError` on lookup miss, and :func:`core.runners.dispatch.dispatch`
goes through :func:`resolve` exclusively. There is no ``queue.enqueue``
of free callables anywhere in the codebase.

Boundary with Prefect:

* Prefect orchestrates ETL flows (``flows/ingest.py``, ``flows/score.py``,
  ``flows/agent_ingest.py``). Cron-style or fan-out batch ETL stays
  there.
* RQ owns the *lifecycle* — long-running per-user state (``agent.run_user_tick``)
  and ad-hoc one-shots (``onboarding.first_run``, ``score.fanout_for_user``).

Three names ship with this ticket; new entries land in the same file
behind a code review (snapshot test ``test_registry_keys_are_stable``
catches accidental additions).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping

from core.runners.agent_runner import (
    fanout_score_for_user,
    onboarding_first_run,
    run_user_tick,
)

# The curated map. Keys are stable string contracts callers depend on;
# values are the actual job bodies. The mapping is read-only at runtime
# (a ``MappingProxyType`` would be slightly more defensive, but a plain
# dict literal keeps the failure mode obvious — anyone mutating it in a
# review will get yelled at by ``test_registry_keys_are_stable``).
JOBS: Mapping[str, Callable[..., int]] = {
    "agent.run_user_tick": run_user_tick,
    "onboarding.first_run": onboarding_first_run,
    "score.fanout_for_user": fanout_score_for_user,
}


def resolve(name: str) -> Callable[..., int]:
    """Return the registered callable for ``name`` or raise.

    Args:
        name: The job name. Must be one of the keys in :data:`JOBS`.

    Returns:
        The registered job callable.

    Raises:
        ValueError: ``name`` is not a registered job. The error message
            includes the offending name so caller logs are useful.
    """
    try:
        return JOBS[name]
    except KeyError as exc:
        raise ValueError(f"unknown job: {name!r}") from exc


__all__ = ["JOBS", "resolve"]
