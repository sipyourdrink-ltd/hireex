"""Unit tests for the curated runner registry (MT-11).

The registry is the security boundary: only NAMED entries can be enqueued.
Two invariants we lock down here:

1. Only the documented names resolve. Anything else raises ``ValueError``
   (no silent fall-through to ``getattr`` style dispatch).
2. The set of registered names is the closed set the ticket promised.
   A snapshot test fails the suite when an unreviewed addition lands.
"""

from __future__ import annotations

import pytest

from core.runners.job_registry import JOBS, resolve


def test_only_named_jobs_resolvable() -> None:
    """``resolve`` returns the registered callable for known names."""
    for name, fn in JOBS.items():
        assert resolve(name) is fn


def test_resolve_raises_on_unknown_name() -> None:
    """Unknown names raise ``ValueError`` — no fall-through to import paths."""
    with pytest.raises(ValueError, match="unknown job"):
        resolve("os.system")
    with pytest.raises(ValueError, match="unknown job"):
        resolve("agent.run_user_tick.evil_suffix")


def test_registry_keys_are_stable() -> None:
    """Snapshot test — new entries need a code review and a ticket."""
    expected = {
        "agent.run_user_tick",
        "onboarding.first_run",
        "score.fanout_for_user",
    }
    assert set(JOBS.keys()) == expected, (
        "Registry keys changed. If this is intentional, update the snapshot "
        "AND the ticket. Otherwise revert the addition."
    )


def test_registry_callables_are_in_agent_runner() -> None:
    """Every registered callable lives in :mod:`core.runners.agent_runner`."""
    for fn in JOBS.values():
        assert fn.__module__ == "core.runners.agent_runner", (
            f"Registered callable {fn.__qualname__} lives outside the "
            "agent_runner module — registry callables must be co-located."
        )
