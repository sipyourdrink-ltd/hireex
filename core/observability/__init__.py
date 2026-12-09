"""Observability primitives — error tracker, trace id, JSON logging, SLOs.

MT-190 .. MT-199 wave + T-509 (auth-flow telemetry). Modules:

* :mod:`core.observability.tracing`     — request-scoped trace id contextvar.
* :mod:`core.observability.json_logging`— ``configure_json_logging`` setup.
* :mod:`core.observability.sentry`      — Sentry/Glitchtip SDK init helper.
* :mod:`core.observability.slos`        — defined SLO targets.
* :mod:`core.observability.percentiles` — sliding-window p50/p95/p99 store.
* :mod:`core.observability.auth_events` — per-flow auth_trace_id + ring (T-509).
* :mod:`core.observability.auth_alarms` — fail-rate / click-time / 5xx alarms.
"""

from __future__ import annotations

from core.observability.auth_events import (
    AUTH_TRACE_ID_HEADER,
    auth_trace_id_var,
    emit as emit_auth_event,
    get_auth_trace_id,
    new_auth_trace_id,
    set_auth_trace_id,
)
from core.observability.tracing import (
    TRACE_ID_HEADER,
    get_trace_id,
    new_trace_id,
    set_trace_id,
    trace_id_var,
)

__all__ = [
    "AUTH_TRACE_ID_HEADER",
    "TRACE_ID_HEADER",
    "auth_trace_id_var",
    "emit_auth_event",
    "get_auth_trace_id",
    "get_trace_id",
    "new_auth_trace_id",
    "new_trace_id",
    "set_auth_trace_id",
    "set_trace_id",
    "trace_id_var",
]
