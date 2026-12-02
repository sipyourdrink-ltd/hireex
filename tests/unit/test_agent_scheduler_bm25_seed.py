"""Unit tests for BM25-lite seeding on FIRE_QUERY (blueprint §8 / audit F8).

Agentic_systems.md §10 pattern selection + §83 compound-error math:
queries that don't match the profile drown the heap and burn budget
that should go to high-signal seeds. The §8 gate halves priority when
the query text overlaps neither ``target_titles`` nor ``core_stack``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from core.agents.config import AgentConfig
from core.agents.scheduler import PriorityScheduler


@dataclass
class _SeedQuery:
    text: str
    channel: str = "linkedin"
    intent: str = "primary target"


@dataclass
class _Plan:
    seed_companies: list[Any]
    seed_queries: list[Any]
    signal_channels: list[Any]


def _sched() -> PriorityScheduler:
    return PriorityScheduler(config=AgentConfig())


def test_seed_without_profile_leaves_multiplier_unity() -> None:
    """No profile → multiplier=1.0 on every FIRE_QUERY seed."""
    sched = _sched()
    plan = _Plan(
        seed_companies=[],
        seed_queries=[
            _SeedQuery(text="AI Engineer"),
            _SeedQuery(text="PHP Developer"),
        ],
        signal_channels=[],
    )
    sched.seed_from_plan(plan)
    muls = [t.metadata.get("relevance_multiplier") for t in sched._heap]
    assert muls == [1.0, 1.0]


def test_seed_with_profile_halves_off_target_queries() -> None:
    """Profile targeting AI Engineer → PHP Developer seed gets 0.5."""
    sched = _sched()
    plan = _Plan(
        seed_companies=[],
        seed_queries=[
            _SeedQuery(text="AI Engineer"),
            _SeedQuery(text="PHP Developer"),
        ],
        signal_channels=[],
    )
    profile = {
        "candidateProfile": {
            "target_titles": ["AI Engineer", "ML Engineer"],
            "core_stack": ["python", "pytorch"],
        },
    }
    sched.seed_from_plan(plan, profile=profile)
    by_text = {
        t.metadata.get("text"): t.metadata.get("relevance_multiplier")
        for t in sched._heap
    }
    assert by_text["AI Engineer"] == 1.0
    assert by_text["PHP Developer"] == 0.5


def test_seed_with_profile_handles_empty_target_titles() -> None:
    """Profile with empty target_titles+core_stack → all 1.0 (no gate)."""
    sched = _sched()
    plan = _Plan(
        seed_companies=[],
        seed_queries=[_SeedQuery(text="AI Engineer")],
        signal_channels=[],
    )
    sched.seed_from_plan(plan, profile={"candidateProfile": {}})
    assert sched._heap[0].metadata.get("relevance_multiplier") == 1.0


def test_seed_with_flat_profile_shape() -> None:
    """Supports both ``{"candidateProfile": {...}}`` and flat shapes."""
    sched = _sched()
    plan = _Plan(
        seed_companies=[],
        seed_queries=[_SeedQuery(text="AI Engineer")],
        signal_channels=[],
    )
    flat_profile = {
        "target_titles": ["AI Engineer"],
        "core_stack": ["python"],
    }
    sched.seed_from_plan(plan, profile=flat_profile)
    # Flat profile's target_titles covers this query — multiplier = 1.0.
    assert sched._heap[0].metadata.get("relevance_multiplier") == 1.0
