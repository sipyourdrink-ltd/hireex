"""Unit tests for the §3.2 priority function and §8 relevance helpers."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import math
from typing import Any
from uuid import uuid4

from core.agents.config import AgentConfig, AgentScheduler
from core.agents.priority import (
    bm25_lite_query_overlap,
    company_relevance_bump,
    compute_priority,
    estimated_cost,
    posting_cadence_boost,
)
from core.agents.tasks import Task, TaskKind


@dataclass(slots=True)
class _StubCompany:
    """Ad-hoc stand-in for :class:`AgentCompany` with only the name fields."""

    name_canonical: str = ""
    domain: str = ""


@dataclass(slots=True)
class _StubPosting:
    """Ad-hoc stand-in for :class:`AgentJobPosting` with only role_title."""

    role_title: str = ""


# --------------------------------------------------------------------------- #
# BM25-lite.
# --------------------------------------------------------------------------- #


def test_bm25_lite_returns_1_on_target_title_hit() -> None:
    """Token overlap with a target title → full weight."""
    assert (
        bm25_lite_query_overlap(
            "Applied AI Engineer",
            profile_target_titles=["AI Engineer"],
            profile_core_stack=["python"],
        )
        == 1.0
    )


def test_bm25_lite_returns_half_on_no_overlap() -> None:
    """Zero-overlap query → halved weight."""
    assert (
        bm25_lite_query_overlap(
            "PHP Developer",
            profile_target_titles=["AI Engineer"],
            profile_core_stack=["python", "pytorch"],
        )
        == 0.5
    )


def test_bm25_lite_returns_1_on_two_core_stack_tokens() -> None:
    """Two core-stack tokens in the query → full weight."""
    assert (
        bm25_lite_query_overlap(
            "Senior Python + PyTorch Engineer",
            profile_target_titles=["ML Engineer"],
            profile_core_stack=["python", "pytorch", "cuda"],
        )
        == 1.0
    )


def test_bm25_lite_handles_empty_query() -> None:
    """Empty query text → half weight (no overlap possible)."""
    assert (
        bm25_lite_query_overlap(
            "",
            ["AI Engineer"],
            ["python"],
        )
        == 0.5
    )


def test_bm25_lite_case_insensitive() -> None:
    """Case differences do not break the overlap check."""
    assert (
        bm25_lite_query_overlap(
            "PYTHON Backend Engineer",
            profile_target_titles=["Backend Engineer"],
            profile_core_stack=["Python"],
        )
        == 1.0
    )


# --------------------------------------------------------------------------- #
# Company / posting boosts.
# --------------------------------------------------------------------------- #


def test_company_relevance_bump_on_sector_hit() -> None:
    """Company name intersects ``target_sectors`` → +0.1 bump."""
    company = _StubCompany(name_canonical="Anthropic", domain="anthropic.com")
    profile: dict[str, Any] = {"frontier_labs": ["Anthropic", "OpenAI"]}
    assert company_relevance_bump(company, profile) == 0.1


def test_company_relevance_bump_zero_on_miss() -> None:
    """No overlap → 0.0."""
    company = _StubCompany(name_canonical="Acme Widgets", domain="acme.com")
    profile: dict[str, Any] = {"target_sectors": ["robotics"]}
    assert company_relevance_bump(company, profile) == 0.0


def test_company_relevance_bump_no_profile() -> None:
    """``None`` profile → 0.0."""
    company = _StubCompany(name_canonical="Anthropic", domain="anthropic.com")
    assert company_relevance_bump(company, None) == 0.0


def test_posting_cadence_boost_on_title_match() -> None:
    """Target-title match shortens the verify cadence to daily."""
    posting = _StubPosting(role_title="Senior AI Engineer")
    profile: dict[str, Any] = {"target_titles": ["AI Engineer"]}
    assert posting_cadence_boost(posting, profile) == timedelta(days=1)


def test_posting_cadence_boost_zero_on_miss() -> None:
    """No title match → no cadence override."""
    posting = _StubPosting(role_title="Frontend Designer")
    profile: dict[str, Any] = {"target_titles": ["AI Engineer"]}
    assert posting_cadence_boost(posting, profile) == timedelta(0)


# --------------------------------------------------------------------------- #
# estimated_cost.
# --------------------------------------------------------------------------- #


def test_verify_jobposting_is_free() -> None:
    """``verify_jobposting`` carries zero cost."""
    assert estimated_cost(TaskKind.VERIFY_JOBPOSTING) == 0


def test_poll_ats_costs_one() -> None:
    """Per §3.2, poll_ats is the cheapest cascade hop."""
    assert estimated_cost(TaskKind.POLL_ATS) == 1


def test_fire_query_costs_five() -> None:
    """``fire_query`` is penalised more than direct ATS polls."""
    assert estimated_cost(TaskKind.FIRE_QUERY) == 5


def test_probe_careers_page_variant_costs() -> None:
    """Path B=1, Path C=2, Path D=10 per §3.2."""
    assert (
        estimated_cost(
            TaskKind.PROBE_CAREERS_PAGE,
            {"variant": "b"},
        )
        == 1
    )
    assert (
        estimated_cost(
            TaskKind.PROBE_CAREERS_PAGE,
            {"variant": "c"},
        )
        == 2
    )
    assert (
        estimated_cost(
            TaskKind.PROBE_CAREERS_PAGE,
            {"variant": "d"},
        )
        == 10
    )


def test_probe_careers_page_defaults_to_cheapest() -> None:
    """Missing ``variant`` metadata → cheapest variant (B=1)."""
    assert estimated_cost(TaskKind.PROBE_CAREERS_PAGE) == 1


def test_resolve_signal_variant_costs() -> None:
    """Deterministic=0, LLM=8 per §3.2."""
    assert (
        estimated_cost(
            TaskKind.RESOLVE_SIGNAL_ENTITY,
            {"variant": "deterministic"},
        )
        == 0
    )
    assert (
        estimated_cost(
            TaskKind.RESOLVE_SIGNAL_ENTITY,
            {"variant": "llm"},
        )
        == 8
    )


def test_crawl_signal_channel_cost() -> None:
    """CRAWL_SIGNAL_CHANNEL is a cheap tick (cost=1)."""
    assert estimated_cost(TaskKind.CRAWL_SIGNAL_CHANNEL) == 1


# --------------------------------------------------------------------------- #
# compute_priority.
# --------------------------------------------------------------------------- #


def test_compute_priority_returns_finite_float() -> None:
    """Empty metadata → finite score with default weights."""
    cfg = AgentConfig()
    task = Task(
        priority=0.0,
        due_ts=datetime.now(tz=UTC),
        kind=TaskKind.POLL_ATS,
        target_id=uuid4(),
    )
    score = compute_priority(task, cfg.scheduler)
    assert math.isfinite(score)


def test_compute_priority_higher_for_higher_hiring_prob() -> None:
    """Higher hiring_probability raises the score."""
    cfg = AgentConfig()
    low = Task(
        priority=0.0,
        due_ts=datetime.now(tz=UTC),
        kind=TaskKind.POLL_ATS,
        target_id=uuid4(),
        metadata={"hiring_probability": 0.2},
    )
    high = Task(
        priority=0.0,
        due_ts=datetime.now(tz=UTC),
        kind=TaskKind.POLL_ATS,
        target_id=uuid4(),
        metadata={"hiring_probability": 0.9},
    )
    assert compute_priority(high, cfg.scheduler) > compute_priority(
        low,
        cfg.scheduler,
    )


def test_compute_priority_penalises_expensive_kinds() -> None:
    """Higher cost → lower score (same metadata otherwise)."""
    cfg = AgentConfig()
    cheap = Task(
        priority=0.0,
        due_ts=datetime.now(tz=UTC),
        kind=TaskKind.VERIFY_JOBPOSTING,
        target_id=uuid4(),
        metadata={"hiring_probability": 0.5, "signal_strength": 0.5},
    )
    pricey = Task(
        priority=0.0,
        due_ts=datetime.now(tz=UTC),
        kind=TaskKind.PROBE_CAREERS_PAGE,
        target_id=uuid4(),
        metadata={
            "hiring_probability": 0.5,
            "signal_strength": 0.5,
            "variant": "d",
        },
    )
    assert compute_priority(cheap, cfg.scheduler) > compute_priority(
        pricey,
        cfg.scheduler,
    )


def test_compute_priority_applies_relevance_multiplier() -> None:
    """``relevance_multiplier=0.5`` halves the score."""
    cfg = AgentConfig()
    full = Task(
        priority=0.0,
        due_ts=datetime.now(tz=UTC),
        kind=TaskKind.FIRE_QUERY,
        target_id=uuid4(),
        metadata={"hiring_probability": 0.5, "signal_strength": 0.5},
    )
    halved = Task(
        priority=0.0,
        due_ts=datetime.now(tz=UTC),
        kind=TaskKind.FIRE_QUERY,
        target_id=uuid4(),
        metadata={
            "hiring_probability": 0.5,
            "signal_strength": 0.5,
            "relevance_multiplier": 0.5,
        },
    )
    full_score = compute_priority(full, cfg.scheduler)
    halved_score = compute_priority(halved, cfg.scheduler)
    assert halved_score == full_score * 0.5


def test_compute_priority_uses_config_weights() -> None:
    """Mutating ``w_hiring_prob`` shifts the score."""
    default_weights = AgentScheduler()
    heavy = AgentScheduler(w_hiring_prob=20.0)
    task = Task(
        priority=0.0,
        due_ts=datetime.now(tz=UTC),
        kind=TaskKind.POLL_ATS,
        target_id=uuid4(),
        metadata={"hiring_probability": 0.9, "signal_strength": 0.5},
    )
    assert compute_priority(task, heavy) > compute_priority(
        task,
        default_weights,
    )


def test_seed_fire_query_clears_priority_floor() -> None:
    """Regression: a freshly-seeded FIRE_QUERY clears ``priority_floor``.

    Before the fix, ``compute_priority`` was pure-subtractive on a task
    with no freshness / signal / hiring / yield / staleness metadata so
    a seeded FIRE_QUERY (cost 5, w_cost 1.5 → 7.5 penalty) landed at
    ``-7.5`` and never left the heap. ``w_base`` now lifts every task
    above the floor before the cost penalty is applied.
    """
    cfg = AgentConfig()
    task = Task(
        priority=0.0,
        due_ts=datetime.now(tz=UTC),
        kind=TaskKind.FIRE_QUERY,
        target_id=uuid4(),
        metadata={
            "seed": True,
            "cost_decay": 1.0,
            "signal_strength": 0.7,
            "baseline_freshness": 1.0,
        },
    )
    assert compute_priority(task, cfg.scheduler) > cfg.scheduler.priority_floor


def test_baseline_freshness_fallback_applies_when_first_seen_missing() -> None:
    """``baseline_freshness`` feeds ``_freshness_weight`` with no first_seen_ts."""
    scheduler = AgentScheduler(w_base=0.0)
    stamped = Task(
        priority=0.0,
        due_ts=datetime.now(tz=UTC),
        kind=TaskKind.VERIFY_JOBPOSTING,
        target_id=uuid4(),
        metadata={"baseline_freshness": 1.0},
    )
    unstamped = Task(
        priority=0.0,
        due_ts=datetime.now(tz=UTC),
        kind=TaskKind.VERIFY_JOBPOSTING,
        target_id=uuid4(),
        metadata={"baseline_freshness": 0.0},
    )
    # Higher baseline → higher score when all else is equal.
    assert compute_priority(stamped, scheduler) > compute_priority(
        unstamped,
        scheduler,
    )
