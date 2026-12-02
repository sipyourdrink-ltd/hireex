"""T-509 — auth-flow observability primitives.

Exercises:

* per-flow ``auth_trace_id`` minting + contextvar binding.
* :func:`emit` builds an :class:`AuthTrace` aggregate, records the
  outcome bucket, and updates the rolling rate counters.
* PII masking (``mask_ip`` IPv4/IPv6, ``hash_email`` 12-char prefix,
  ``short_token_hash`` 6-char prefix).
* outcome rates / fail rate / GoTrue 5xx rate / sparkline contracts.
* alarm dispatcher fires once per cooldown and surfaces the live
  evaluation in :func:`state_snapshot`.
"""

from __future__ import annotations

from typing import Any

import pytest

from core.observability import auth_alarms, auth_events
from core.observability.auth_events import (
    OUTCOME_BUCKETS,
    emit,
    fail_rate,
    get_auth_trace_id,
    gotrue_5xx_rate_per_min,
    hash_email,
    mask_ip,
    new_auth_trace_id,
    outcome_rates,
    recent_traces,
    reset_state_for_tests,
    set_auth_trace_id,
    short_token_hash,
    sparkline_60min,
    trace_to_dict,
)


@pytest.fixture(autouse=True)
def _reset_auth_state() -> None:
    """Reset the in-memory ring + alarm state before every test."""
    reset_state_for_tests()
    auth_alarms.reset_state_for_tests()


# ---------------------------------------------------------------------------
# Trace id contextvar
# ---------------------------------------------------------------------------


def test_new_auth_trace_id_is_unique_uuid_hex() -> None:
    a = new_auth_trace_id()
    b = new_auth_trace_id()
    assert a != b
    assert len(a) == 32
    assert all(c in "0123456789abcdef" for c in a)


def test_set_and_reset_auth_trace_id_round_trip() -> None:
    token = set_auth_trace_id("trace-xyz")
    try:
        assert get_auth_trace_id() == "trace-xyz"
    finally:
        auth_events.auth_trace_id_var.reset(token)
    assert get_auth_trace_id() is None


# ---------------------------------------------------------------------------
# PII masking
# ---------------------------------------------------------------------------


def test_mask_ip_v4_returns_24_prefix() -> None:
    assert mask_ip("203.0.113.42") == "203.0.113.0"


def test_mask_ip_v6_returns_48_prefix() -> None:
    masked = mask_ip("2001:0db8:85a3::8a2e:0370:7334")
    assert masked.startswith("2001:db8:85a3::")


def test_mask_ip_garbage_returns_empty() -> None:
    assert mask_ip("not-an-ip") == ""
    assert mask_ip(None) == ""


def test_hash_email_is_12_char_prefix() -> None:
    h = hash_email("alice@example.com")
    assert len(h) == 12
    assert all(c in "0123456789abcdef" for c in h)


def test_short_token_hash_is_6_char_prefix() -> None:
    th = short_token_hash("xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx")
    assert len(th) == 6
    assert short_token_hash(None) == ""


# ---------------------------------------------------------------------------
# emit() + ring buffer
# ---------------------------------------------------------------------------


def test_emit_builds_trace_aggregate() -> None:
    tid = emit(
        "auth.login.received",
        email="alice@example.com",
        ip="203.0.113.42",
    )
    emit(
        "auth.login.gotrue_call",
        auth_trace_id=tid,
        status=200,
        duration_ms=12.0,
    )
    emit(
        "auth.login.outcome",
        auth_trace_id=tid,
        outcome="accepted",
        status=202,
    )
    traces = recent_traces(limit=5)
    assert len(traces) == 1
    trace = traces[0]
    assert trace.auth_trace_id == tid
    assert trace.outcome == "accepted"
    assert trace.final_status == 202
    assert trace.email_hash == hash_email("alice@example.com")
    assert trace.ip_masked == "203.0.113.0"
    assert trace.step_count == 3
    payload = trace_to_dict(trace)
    assert payload["auth_trace_id"] == tid
    assert payload["outcome"] == "accepted"
    assert len(payload["steps"]) == 3


def test_emit_does_not_log_raw_email_or_token() -> None:
    tid = emit(
        "auth.callback.received",
        email="alice@example.com",
        token="real-magic-link-token",
    )
    trace = recent_traces(limit=1)[0]
    # The aggregate must store the hash, never the source string.
    assert trace.email_hash == hash_email("alice@example.com")
    assert "alice@example.com" not in repr(trace)
    assert "real-magic-link-token" not in repr(trace)
    # Step fields carry hashes only.
    step_fields = trace.steps[0].fields
    assert "email" not in step_fields
    assert step_fields.get("token_hash")
    assert step_fields["token_hash"] != "real-magic-link-token"
    assert tid


# ---------------------------------------------------------------------------
# Outcome rollups
# ---------------------------------------------------------------------------


def test_outcome_rates_buckets_and_total() -> None:
    for outcome in ("accepted", "accepted", "gotrue_5xx", "rate_limited"):
        emit(
            "auth.login.outcome",
            outcome=outcome,
            status=200 if outcome == "accepted" else 502,
        )
    rates = outcome_rates(window_s=3600)
    assert rates["_total"]["count"] == 4
    assert rates["accepted"]["count"] == 2
    assert rates["accepted"]["share"] == pytest.approx(0.5)
    assert rates["gotrue_5xx"]["count"] == 1
    # Every documented bucket appears with at least zero count.
    for bucket in OUTCOME_BUCKETS:
        assert bucket in rates


def test_fail_rate_excludes_healthy_buckets() -> None:
    """MT-506: ``rate_limited`` and ``state_mismatch`` are NOT failures.

    The limiter doing its job is the system working as designed; the
    L1-L4 anti-scanner gate firing means a hostile probe was caught,
    not that the auth pipeline broke. Sweeping those into the failing
    pile pages on-call on every organic burst.
    """
    for outcome in (
        "accepted",
        "accepted",
        "rate_limited",  # NOT a failure (MT-506)
        "state_mismatch",  # NOT a failure (MT-506)
        "gotrue_5xx",  # IS a failure
    ):
        emit("auth.login.outcome", outcome=outcome, status=200)
    share, fails, total = fail_rate(window_s=3600)
    assert total == 5
    assert fails == 1, (
        "MT-506 regression: fail_rate sweeping rate_limited / "
        "state_mismatch into the failing pile."
    )
    assert share == pytest.approx(0.2)


def test_rate_limited_count_matches_emit_burst() -> None:
    """MT-506: the spike alarm reads ``rate_limited_count`` directly."""
    from core.observability.auth_events import rate_limited_count

    for _ in range(3):
        emit("auth.login.outcome", outcome="rate_limited", status=429)
    emit("auth.login.outcome", outcome="accepted", status=200)
    assert rate_limited_count(window_s=3600) >= 3


def test_fail_breakdown_returns_per_bucket_counts() -> None:
    """MT-506: ``fail_breakdown`` powers the per-bucket alarm body."""
    from core.observability.auth_events import fail_breakdown

    emit("auth.login.outcome", outcome="gotrue_5xx", status=502)
    emit("auth.login.outcome", outcome="gotrue_5xx", status=502)
    emit("auth.login.outcome", outcome="rate_limited", status=429)
    breakdown = fail_breakdown(window_s=3600)
    assert breakdown.get("gotrue_5xx", 0) >= 2
    assert breakdown.get("rate_limited", 0) >= 1


# ---------------------------------------------------------------------------
# MT-507 — inbound x-auth-trace-id header is NEVER honoured
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_auth_trace_middleware_ignores_inbound_header() -> None:
    """A hostile probe cannot pin a deterministic trace id (MT-507).

    Pre-fix any caller could send ``x-auth-trace-id: aaaaaaaa-aaaa-…``
    and the middleware honoured it, polluting the in-memory ring with
    collision rows. The fix mints fresh on every request unless the
    POST callback re-binds from the cookie-protected hidden form field.
    """
    from fastapi import FastAPI
    import httpx

    from api.middleware.auth_trace import AuthTraceMiddleware

    app = FastAPI()
    app.add_middleware(AuthTraceMiddleware)

    @app.post("/auth/login")
    async def _login() -> dict[str, str]:
        return {"ok": "true"}

    transport = httpx.ASGITransport(app=app)
    forged = "deadbeefdeadbeefdeadbeefdeadbeef"
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://test",
    ) as client:
        resp = await client.post(
            "/auth/login",
            json={"email": "x@y.invalid"},
            headers={"x-auth-trace-id": forged},
        )
    minted = resp.headers.get("x-auth-trace-id", "")
    assert minted, "middleware must always stamp a trace id"
    assert minted != forged, (
        "MT-507 regression: middleware honoured the inbound "
        "x-auth-trace-id header — attacker can forge collisions."
    )


def test_gotrue_5xx_rate_per_min_counts_only_5xx() -> None:
    for _ in range(5):
        emit("auth.login.outcome", outcome="gotrue_5xx", status=502)
    emit("auth.login.outcome", outcome="accepted", status=202)
    rate = gotrue_5xx_rate_per_min(window_s=60)
    assert rate >= 5.0


def test_sparkline_returns_60_buckets() -> None:
    emit("auth.login.received")
    emit("auth.login.received")
    buckets = sparkline_60min()
    assert len(buckets) == 60
    # The current minute holds at least the two we just emitted.
    assert buckets[-1] >= 2


# ---------------------------------------------------------------------------
# Alarm dispatcher
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_alarm_fires_on_high_fail_rate(monkeypatch: Any) -> None:
    """A 100% fail rate trips the alarm exactly once per cooldown."""
    sent: list[tuple[str, str]] = []

    async def _fake_send(name: str, subject: str, html: str) -> bool:
        sent.append((name, subject))
        return True

    monkeypatch.setattr(auth_alarms, "_send_oncall_email", _fake_send)

    # Push the minimum sample size with all failures.
    for _ in range(auth_alarms.FAIL_RATE_MIN_SAMPLES + 2):
        emit("auth.login.outcome", outcome="gotrue_5xx", status=502)

    evaluation = await auth_alarms.evaluate_and_dispatch()
    assert "fail_rate" in evaluation.fired or "gotrue_5xx" in evaluation.fired
    assert sent  # at least one alarm dispatched

    # Re-evaluation inside the cooldown is throttled.
    sent.clear()
    evaluation_2 = await auth_alarms.evaluate_and_dispatch()
    # The alarm cooldown blocks any re-page of an already-fired rule.
    fired_again = set(evaluation_2.fired)
    set(evaluation_2.skipped_throttle)
    assert not (fired_again & {"fail_rate", "gotrue_5xx"} & set(evaluation.fired))


def test_alarm_state_snapshot_carries_thresholds() -> None:
    snapshot = auth_alarms.state_snapshot()
    assert "_thresholds" in snapshot
    assert snapshot["_thresholds"]["fail_rate"] == auth_alarms.FAIL_RATE_THRESHOLD
    assert snapshot["_thresholds"]["click_time_s"] == auth_alarms.CLICK_TIME_THRESHOLD_S
    assert (
        snapshot["_thresholds"]["gotrue_5xx_per_min"]
        == auth_alarms.GOTRUE_5XX_THRESHOLD_PER_MIN
    )
    for rule in ("fail_rate", "click_time", "gotrue_5xx"):
        assert rule in snapshot
        assert "last_value" in snapshot[rule]
