"""Unit tests for the deterministic self-verification pass.

Agentic_systems.md §362 calls for a "did I do the right thing?" check
after every agent decision. We do it deterministic (no LLM) so the
check has zero compound-error impact.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from core.agents.self_verify import (
    summarise_violations,
    verify_tick_boundary,
)
from core.agents.tasks import TaskKind


@dataclass
class _FakeBudget:
    """Minimal stand-in for :class:`TickBudget` — only paused_kinds used."""

    paused_kinds: set[TaskKind] = field(default_factory=set)


_BASE_COUNTERS: dict[str, int] = {
    "tasks_completed": 3,
    "new_postings": 1,
    "verified_postings": 1,
    "closed_postings": 0,
    "signals_consumed": 2,
}


def test_happy_path_no_violations() -> None:
    """Sane inputs → ``ok=True`` with no violations."""
    report = verify_tick_boundary(
        counters=_BASE_COUNTERS,
        tokens_spent=42,
        http_calls=5,
        token_ceiling=5000,
        http_ceiling=500,
        stopped_reason="normal",
        budget=_FakeBudget(),
    )
    assert report.ok is True
    assert report.violations == ()


def test_negative_counter_flagged() -> None:
    """Negative counter → counter_shape violation."""
    counters = dict(_BASE_COUNTERS)
    counters["new_postings"] = -1
    report = verify_tick_boundary(
        counters=counters,
        tokens_spent=0,
        http_calls=0,
        token_ceiling=100,
        http_ceiling=100,
        stopped_reason="normal",
    )
    assert report.ok is False
    checks = {c for c, _ in report.violations}
    assert "counter_shape" in checks


def test_conservation_violation() -> None:
    """accounted > 2 * tasks_completed flags the conservation rule."""
    counters = {
        "tasks_completed": 1,
        "new_postings": 5,
        "verified_postings": 0,
        "closed_postings": 0,
        "signals_consumed": 0,
    }
    report = verify_tick_boundary(
        counters=counters,
        tokens_spent=0,
        http_calls=0,
        token_ceiling=100,
        http_ceiling=100,
        stopped_reason="normal",
    )
    assert report.ok is False
    assert any(c == "conservation" for c, _ in report.violations)


def test_token_overspend_flagged() -> None:
    """Exceeding the token ceiling fires token_overspend."""
    report = verify_tick_boundary(
        counters=_BASE_COUNTERS,
        tokens_spent=1000,
        http_calls=0,
        token_ceiling=100,
        http_ceiling=100,
        stopped_reason="normal",
    )
    assert report.ok is False
    assert any(c == "token_overspend" for c, _ in report.violations)


def test_http_overspend_flagged() -> None:
    """Exceeding the HTTP ceiling fires http_overspend."""
    report = verify_tick_boundary(
        counters=_BASE_COUNTERS,
        tokens_spent=0,
        http_calls=600,
        token_ceiling=100,
        http_ceiling=500,
        stopped_reason="normal",
    )
    assert report.ok is False
    assert any(c == "http_overspend" for c, _ in report.violations)


def test_bad_stopped_reason_flagged() -> None:
    """Unknown stop reason fires stopped_reason violation."""
    report = verify_tick_boundary(
        counters=_BASE_COUNTERS,
        tokens_spent=0,
        http_calls=0,
        token_ceiling=100,
        http_ceiling=100,
        stopped_reason="runaway",
    )
    assert report.ok is False
    assert any(c == "stopped_reason" for c, _ in report.violations)


def test_every_stop_reason_passes() -> None:
    """All seven legal stop reasons produce a clean report."""
    legal = {
        "normal",
        "budget_wall",
        "budget_tokens",
        "budget_http",
        "priority_floor",
        "stop_called",
    }
    for reason in legal:
        report = verify_tick_boundary(
            counters=_BASE_COUNTERS,
            tokens_spent=0,
            http_calls=0,
            token_ceiling=100,
            http_ceiling=100,
            stopped_reason=reason,
        )
        assert report.ok is True, f"reason={reason}"


def test_paused_kind_non_enum_flagged() -> None:
    """Bogus entry in paused_kinds fires the coherence check."""
    # Simulate a caller that stuffed a string in instead of a TaskKind.
    budget = _FakeBudget(paused_kinds={"not_a_kind"})  # type: ignore[arg-type]
    report = verify_tick_boundary(
        counters=_BASE_COUNTERS,
        tokens_spent=0,
        http_calls=0,
        token_ceiling=100,
        http_ceiling=100,
        stopped_reason="normal",
        budget=budget,
    )
    assert report.ok is False
    assert any(c == "paused_kinds" for c, _ in report.violations)


def test_summarise_violations_truncates() -> None:
    """Summary JSON caps entries at ``max_entries``."""
    vios: tuple[tuple[str, str], ...] = tuple(
        (f"check_{i}", f"detail_{i}") for i in range(10)
    )
    out = summarise_violations(vios, max_entries=3)
    assert out["count"] == 10
    assert out["truncated"] is True
    assert len(out["entries"]) == 3
