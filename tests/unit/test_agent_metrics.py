"""Unit tests for A-04 Prometheus counter/gauge registry.

Three assertions: counter/gauge objects exist under the exact names
pinned in the ticket; an ``.inc()`` call lands as a sample value in the
registry's text format; ``reset_registry_for_tests`` drops and rebuilds
cleanly so subsequent tests see zero.
"""

from __future__ import annotations

from prometheus_client import generate_latest
import pytest

from core.agents import metrics

# Every attribute the ticket requires at module level.
_EXPECTED_COUNTERS = (
    "agent_ticks_total",
    "agent_tokens_spent_total",
    "agent_http_calls_total",
    "agent_job_postings_new_total",
    "agent_job_postings_closed_total",
    "agent_signals_consumed_total",
    "agent_companies_promoted_total",
    "agent_queries_fired_total",
    "agent_probe_cache_hits_total",
    "agent_probe_cache_misses_total",
    "agent_probe_tier_failures_total",
)
_EXPECTED_GAUGES = (
    "agent_current_tick_wall_seconds",
    "agent_priority_queue_length",
    "agent_companies_tracked",
    "agent_companies_dormant",
)


@pytest.fixture(autouse=True)
def _fresh_registry() -> None:
    """Guarantee test isolation — each test starts with a clean registry."""
    metrics.reset_registry_for_tests()


def test_counters_exist() -> None:
    """Every ticket-mandated counter + gauge is present as a module attr."""
    for name in _EXPECTED_COUNTERS:
        assert getattr(metrics, name) is not None, f"missing counter {name}"
    for name in _EXPECTED_GAUGES:
        assert getattr(metrics, name) is not None, f"missing gauge {name}"


def test_increment_tokens_spent() -> None:
    """``agent_tokens_spent_total.labels(...).inc(500)`` lands as 500."""
    metrics.agent_tokens_spent_total.labels(
        probe_kind="extract_custom_html",
    ).inc(500)
    output = generate_latest(metrics.get_metrics_registry()).decode("utf-8")
    assert 'agent_tokens_spent_total{probe_kind="extract_custom_html"} 500.0' in output


def test_reset_helper_clears_counters() -> None:
    """``reset_registry_for_tests`` rebuilds counters with zero samples."""
    metrics.agent_ticks_total.labels(mode="daemon").inc()
    before = generate_latest(metrics.get_metrics_registry()).decode("utf-8")
    assert 'agent_ticks_total{mode="daemon"} 1.0' in before

    metrics.reset_registry_for_tests()

    after = generate_latest(metrics.get_metrics_registry()).decode("utf-8")
    # A fresh counter has no samples until a label tuple is observed, so
    # the previously-observed {mode="daemon"} child is gone.
    assert 'agent_ticks_total{mode="daemon"} 1.0' not in after
    # Touching labels again starts from zero, not one.
    metrics.agent_ticks_total.labels(mode="daemon").inc()
    repopulated = generate_latest(metrics.get_metrics_registry()).decode("utf-8")
    assert 'agent_ticks_total{mode="daemon"} 1.0' in repopulated
