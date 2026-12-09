"""MT-191..MT-198 — observability primitives.

Tests cover:

* trace-id contextvar binding + reset (MT-192).
* Sentry PII stripper (MT-191 / MT-194 carryover).
* JSON log formatter wires the trace_id field (MT-193).
* Percentile sliding window p50/p95/p99 (MT-197).
* SLO catalogue ships the documented targets (MT-198).
"""

from __future__ import annotations

import json
import logging

import pytest

from core.observability.json_logging import configure_json_logging
from core.observability.percentiles import (
    SlidingWindow,
    get_snapshot,
    record_sample,
    reset_default_store,
)
from core.observability.sentry import _strip_pii_from_event
from core.observability.slos import ALL_SLOS, slos_as_dicts
from core.observability.tracing import (
    get_trace_id,
    new_trace_id,
    set_trace_id,
    trace_id_var,
)


# ---------------------------------------------------------------------
# MT-192 — trace id contextvar
# ---------------------------------------------------------------------
def test_trace_id_default_is_none() -> None:
    # New child token so we don't pollute another test's state.
    token = set_trace_id(None)
    try:
        assert get_trace_id() is None
    finally:
        trace_id_var.reset(token)


def test_set_and_reset_round_trip() -> None:
    token = set_trace_id("abcd")
    try:
        assert get_trace_id() == "abcd"
    finally:
        trace_id_var.reset(token)
    assert get_trace_id() is None


def test_new_trace_id_is_unique_and_hex() -> None:
    a = new_trace_id()
    b = new_trace_id()
    assert a != b
    assert len(a) == 32
    assert all(c in "0123456789abcdef" for c in a)


# ---------------------------------------------------------------------
# MT-191 — Sentry PII stripper
# ---------------------------------------------------------------------
def test_pii_stripper_redacts_sensitive_headers() -> None:
    event = {
        "request": {
            "headers": {
                "Authorization": "Bearer abc.def.ghi",
                "Cookie": "session=xyz",
                "User-Agent": "curl/8",
            },
            "cookies": {"session": "xyz"},
        },
        "extra": {"email": "alice@example.com", "trace_id": "ok"},
        "breadcrumbs": {
            "values": [
                {"data": {"password": "p"}},
                {"data": {"clean": "ok"}},
            ],
        },
    }
    cleaned = _strip_pii_from_event(event, {})
    assert cleaned["request"]["headers"]["Authorization"] == "[redacted]"
    assert cleaned["request"]["headers"]["Cookie"] == "[redacted]"
    assert cleaned["request"]["headers"]["User-Agent"] == "curl/8"
    assert cleaned["request"]["cookies"] == "[redacted]"
    assert cleaned["extra"]["email"] == "[redacted]"
    assert cleaned["extra"]["trace_id"] == "ok"
    bcs = cleaned["breadcrumbs"]["values"]
    assert bcs[0]["data"]["password"] == "[redacted]"
    assert bcs[1]["data"]["clean"] == "ok"


# ---------------------------------------------------------------------
# MT-193 — JSON log formatter wires trace_id
# ---------------------------------------------------------------------
def test_json_logging_includes_trace_id(capsys: pytest.CaptureFixture[str]) -> None:
    configure_json_logging(level=logging.INFO)
    token = set_trace_id("trace-from-test")
    try:
        logging.getLogger("test_obs").info("hello")
    finally:
        trace_id_var.reset(token)
    out = capsys.readouterr().out.strip().splitlines()
    assert out, "expected at least one log line"
    payload = json.loads(out[-1])
    assert payload.get("trace_id") == "trace-from-test"
    assert payload.get("level") == "INFO"
    assert payload.get("message") == "hello"


# ---------------------------------------------------------------------
# MT-197 — sliding-window percentiles
# ---------------------------------------------------------------------
def test_sliding_window_percentiles_simple() -> None:
    win = SlidingWindow(max_samples=200, window_seconds=300)
    for v in (10, 20, 30, 40, 50, 60, 70, 80, 90, 100):
        win.record("db", float(v))
    snap = win.snapshot("db")
    assert snap.count == 10
    # Linear-interp p50 between 50/60 == 55.
    assert 50.0 <= snap.p50 <= 60.0
    assert 90.0 <= snap.p95 <= 100.0
    assert 99.0 <= snap.p99 <= 100.0


def test_sliding_window_empty_surface_returns_zero() -> None:
    win = SlidingWindow()
    snap = win.snapshot("never-recorded")
    assert snap.count == 0
    assert snap.p50 == 0.0


def test_module_level_record_and_snapshot() -> None:
    reset_default_store()
    record_sample("auth.login", 100.0)
    record_sample("auth.login", 200.0)
    snap = get_snapshot("auth.login")
    assert snap.count == 2
    assert snap.p50 == pytest.approx(150.0, rel=0.05)


# ---------------------------------------------------------------------
# MT-198 — SLO catalogue
# ---------------------------------------------------------------------
def test_all_slos_documented() -> None:
    """The SLO list shipped to the dashboard must cover the named targets."""
    names = {s.name for s in ALL_SLOS}
    assert "auth_login_availability_28d" in names
    assert "auth_login_send_p95_ms" in names
    assert "db_query_p95_ms" in names


def test_slos_as_dicts_is_json_safe() -> None:
    payload = slos_as_dicts()
    # round-trip through json so we know the dashboard can serialise it.
    assert json.loads(json.dumps(payload)) == payload
    for s in payload:
        assert {"name", "description", "target", "unit", "window"} <= s.keys()
