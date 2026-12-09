"""Prometheus counters + gauges for the discovery agent (A-04).

Centralised :class:`CollectorRegistry` + eleven counters and four gauges
named in the A-04 ticket. ``prometheus_client`` is lazy-imported so this
module still loads in minimal environments that omit the dep; when
missing, every metric resolves to ``None``. The `/agent/metrics` route
(A-16) exposes :func:`get_metrics_registry` through a one-liner
``generate_latest(...)``.

Isolated registry (not the default global) keeps test runs idempotent:
``importlib.reload(metrics)`` does not trip the
``Duplicated timeseries`` guard.
"""

from __future__ import annotations

import sys
from typing import Any

# Lazy import keeps the module importable when prometheus_client is
# absent from the environment (e.g. a stripped test harness).
try:
    from prometheus_client import (  # type: ignore[import-not-found]
        CollectorRegistry,
        Counter,
        Gauge,
    )

    _AVAILABLE = True
except ImportError:  # pragma: no cover — prometheus_client is pinned in deps
    CollectorRegistry = Counter = Gauge = None  # type: ignore[assignment, misc]
    _AVAILABLE = False


# Names of every counter + gauge this module must expose. Referenced by
# :func:`_register_all` and :func:`reset_registry_for_tests` so the two
# stay in lock-step.
_COUNTERS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("agent_ticks_total", "Number of agent ticks executed.", ("mode",)),
    (
        "agent_tokens_spent_total",
        "Total LLM tokens consumed by the agent.",
        ("probe_kind",),
    ),
    (
        "agent_http_calls_total",
        "Total outbound HTTP calls made by the agent.",
        ("host",),
    ),
    (
        "agent_job_postings_new_total",
        "Newly discovered (post-dedup) job postings.",
        (),
    ),
    (
        "agent_job_postings_closed_total",
        "Job postings transitioned to closed/404/stale status.",
        (),
    ),
    (
        "agent_signals_consumed_total",
        "Signals consumed from registered channels.",
        ("channel",),
    ),
    (
        "agent_companies_promoted_total",
        "Companies promoted from dormant to tracked (or newly discovered).",
        (),
    ),
    (
        "agent_queries_fired_total",
        "Number of expansion / recovery queries fired.",
        ("channel",),
    ),
    (
        "agent_probe_cache_hits_total",
        "Cached-probe hits (input_hash matched an existing agent_probes row).",
        ("kind",),
    ),
    (
        "agent_probe_cache_misses_total",
        "Cached-probe misses (caused a live LLM call).",
        ("kind",),
    ),
    (
        "agent_probe_tier_failures_total",
        "N-tier LLM fallback-chain tier failures bubbled up from A-02.",
        ("tier", "model"),
    ),
)
_GAUGES: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    (
        "agent_current_tick_wall_seconds",
        "Wall-clock seconds consumed by the current in-flight tick.",
        (),
    ),
    (
        "agent_priority_queue_length",
        "Number of tasks currently queued in the priority scheduler.",
        (),
    ),
    (
        "agent_companies_tracked",
        "Number of companies with status=tracked in the agent graph.",
        (),
    ),
    (
        "agent_companies_dormant",
        "Number of companies with status=dormant in the agent graph.",
        (),
    ),
)


# Module-global registry. Re-created by :func:`reset_registry_for_tests`.
_REGISTRY: Any = CollectorRegistry() if _AVAILABLE else None


def get_metrics_registry() -> Any:
    """Return the module-global Prometheus registry."""
    return _REGISTRY


def _register_all(registry: Any) -> dict[str, Any]:
    """Register every A-04 metric against ``registry``.

    Returns a ``name -> metric`` map. When ``prometheus_client`` is
    unavailable every value is ``None``.
    """
    out: dict[str, Any] = {}
    for name, doc, labels in _COUNTERS:
        out[name] = (
            Counter(name, doc, labels, registry=registry) if _AVAILABLE else None
        )
    for name, doc, labels in _GAUGES:
        out[name] = Gauge(name, doc, labels, registry=registry) if _AVAILABLE else None
    return out


def _publish(metrics_map: dict[str, Any]) -> None:
    """Bind each metric as a module-level attribute so callers can import it."""
    mod = sys.modules[__name__]
    for name, obj in metrics_map.items():
        setattr(mod, name, obj)


_INITIAL = _register_all(_REGISTRY)
_publish(_INITIAL)

# Static handles — ruff's F822 requires names in ``__all__`` to exist at
# parse time. ``_publish`` above updates these in place on reset.
agent_ticks_total: Any = _INITIAL["agent_ticks_total"]
agent_tokens_spent_total: Any = _INITIAL["agent_tokens_spent_total"]
agent_http_calls_total: Any = _INITIAL["agent_http_calls_total"]
agent_job_postings_new_total: Any = _INITIAL["agent_job_postings_new_total"]
agent_job_postings_closed_total: Any = _INITIAL["agent_job_postings_closed_total"]
agent_signals_consumed_total: Any = _INITIAL["agent_signals_consumed_total"]
agent_companies_promoted_total: Any = _INITIAL["agent_companies_promoted_total"]
agent_queries_fired_total: Any = _INITIAL["agent_queries_fired_total"]
agent_probe_cache_hits_total: Any = _INITIAL["agent_probe_cache_hits_total"]
agent_probe_cache_misses_total: Any = _INITIAL["agent_probe_cache_misses_total"]
agent_probe_tier_failures_total: Any = _INITIAL["agent_probe_tier_failures_total"]
agent_current_tick_wall_seconds: Any = _INITIAL["agent_current_tick_wall_seconds"]
agent_priority_queue_length: Any = _INITIAL["agent_priority_queue_length"]
agent_companies_tracked: Any = _INITIAL["agent_companies_tracked"]
agent_companies_dormant: Any = _INITIAL["agent_companies_dormant"]


def reset_registry_for_tests() -> None:
    """Drop and rebuild the global registry (unit-test isolation helper).

    Rebinds every module-level counter/gauge attribute via ``_publish``
    so asserts that read ``metrics.agent_ticks_total`` after a reset
    see a fresh object with no observed samples.
    """
    if not _AVAILABLE:
        return
    mod = sys.modules[__name__]
    new_registry = CollectorRegistry()
    mod._REGISTRY = new_registry  # type: ignore[attr-defined]
    _publish(_register_all(new_registry))


__all__ = (
    "agent_companies_dormant",
    "agent_companies_promoted_total",
    "agent_companies_tracked",
    "agent_current_tick_wall_seconds",
    "agent_http_calls_total",
    "agent_job_postings_closed_total",
    "agent_job_postings_new_total",
    "agent_priority_queue_length",
    "agent_probe_cache_hits_total",
    "agent_probe_cache_misses_total",
    "agent_probe_tier_failures_total",
    "agent_queries_fired_total",
    "agent_signals_consumed_total",
    "agent_ticks_total",
    "agent_tokens_spent_total",
    "get_metrics_registry",
    "reset_registry_for_tests",
)
