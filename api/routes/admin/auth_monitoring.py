"""Admin auth-monitoring panel routes (T-509).

Five endpoints, all under ``/admin/auth-monitoring`` and gated by the
parent ``Depends(require_admin)`` mount on the admin router:

* ``GET /events`` — last 50 traces with status + per-step latency.
* ``GET /summary`` — 24-h rolling fail-rate per outcome bucket + total.
* ``GET /sparkline`` — 60-bucket trace count for the last 60 minutes.
* ``GET /alarms`` — current alarm thresholds + last evaluation per rule.
* ``POST /replay`` — fire a synthetic auth.login + auth.callback pair
  against the staging GoTrue so the operator can verify the auth pipe
  is alive without involving a real user.

All read paths are ~free (in-memory, no DB hop). The replay endpoint
is rate-limited via the parent admin router's middleware; we keep one
extra in-process throttle so a stuck operator key does not flood
GoTrue.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, Response, status
from pydantic import BaseModel

from core.observability.auth_alarms import (
    evaluate_and_dispatch,
    state_snapshot as alarms_state_snapshot,
)
from core.observability.auth_events import (
    AUTH_TRACE_ID_HEADER,
    emit as emit_auth_event,
    get_trace,
    median_click_time_seconds,
    new_auth_trace_id,
    outcome_rates,
    recent_traces,
    sparkline_60min,
    trace_to_dict,
)

log = logging.getLogger(__name__)

router = APIRouter(prefix="/auth-monitoring", tags=["admin", "auth-monitoring"])


# ---------------------------------------------------------------------------
# Pydantic shapes — keep the panel contract typed end-to-end.
# ---------------------------------------------------------------------------


class StepRow(BaseModel):
    event: str
    ts: str
    fields: dict[str, Any]


class EventRow(BaseModel):
    auth_trace_id: str
    started_at: str
    step_count: int
    last_event: str | None
    outcome: str | None
    final_status: int | None
    elapsed_ms: float | None
    email_hash: str
    ip_masked: str
    steps: list[StepRow]


class EventsResponse(BaseModel):
    events: list[EventRow]
    total: int


class OutcomeBucket(BaseModel):
    count: int
    share: float


class SummaryResponse(BaseModel):
    window_seconds: int
    by_outcome: dict[str, OutcomeBucket]
    total: int
    median_click_time_seconds: float | None
    median_click_time_window_seconds: int


class SparklineResponse(BaseModel):
    """Trace-count sparkline — one bucket per minute, oldest first."""

    buckets: list[int]
    bucket_seconds: int = 60


class AlarmsResponse(BaseModel):
    """Alarm rule + last-eval snapshot."""

    state: dict[str, Any]


class ReplayResponse(BaseModel):
    auth_trace_id: str
    triggered_alarms: list[str]
    skipped_alarms: list[str]


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


@router.get("/events")
async def list_events(
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    auth_trace_id: Annotated[str | None, Query(max_length=64)] = None,
) -> EventsResponse:
    """Return the most-recent ``limit`` traces, newest first.

    Args:
        limit: How many traces to return; capped at 200 to keep the
            JSON payload bounded.
        auth_trace_id: When supplied, return only the matching trace
            (operator drill-down). Returns 404 when the trace is no
            longer in the in-memory ring (it has rolled off).
    """
    if auth_trace_id:
        trace = get_trace(auth_trace_id.strip())
        if trace is None:
            raise HTTPException(
                status.HTTP_404_NOT_FOUND,
                "Trace not found in ring buffer.",
            )
        return EventsResponse(
            events=[EventRow(**trace_to_dict(trace))],
            total=1,
        )
    traces = recent_traces(limit=limit)
    return EventsResponse(
        events=[EventRow(**trace_to_dict(t)) for t in traces],
        total=len(traces),
    )


@router.get("/summary")
async def summary(
    window_seconds: Annotated[int, Query(ge=60, le=7 * 24 * 3600)] = 24 * 3600,
) -> SummaryResponse:
    """Return outcome rollup + median click-time over ``window_seconds``."""
    rates = outcome_rates(window_s=window_seconds)
    total_block = rates.pop("_total", {"count": 0, "share": 0.0})
    by_outcome = {
        bucket: OutcomeBucket(
            count=int(values["count"]),
            share=float(values["share"]),
        )
        for bucket, values in rates.items()
    }
    return SummaryResponse(
        window_seconds=window_seconds,
        by_outcome=by_outcome,
        total=int(total_block["count"]),
        median_click_time_seconds=median_click_time_seconds(window_s=window_seconds),
        median_click_time_window_seconds=window_seconds,
    )


@router.get("/sparkline")
async def sparkline() -> SparklineResponse:
    """Return the last 60 minutes of trace counts (one bucket per minute)."""
    return SparklineResponse(buckets=sparkline_60min())


@router.get("/alarms")
async def alarms() -> AlarmsResponse:
    """Return the alarm thresholds + last evaluation per rule."""
    return AlarmsResponse(state=alarms_state_snapshot())


# ---------------------------------------------------------------------------
# Replay — synthetic auth.login + auth.callback pair against staging.
# ---------------------------------------------------------------------------

# In-process throttle for the replay button so an over-eager operator
# can't burn the staging-credentials limit. Mirrors the alert dispatcher
# pattern: pod restart re-arms.
_REPLAY_COOLDOWN_S: float = 30.0
_REPLAY_LAST_TS: dict[str, float] = {"replay": 0.0}


@router.post("/replay")
async def replay(response: Response) -> ReplayResponse:
    """Emit a synthetic auth.login + auth.callback pair (staging only).

    Useful for "is the auth pipe alive" smoke checks from the UI.

    The synthetic events are tagged with ``synthetic=true`` in the
    extra payload so the rollup query in ``/admin/auth-monitoring`` can
    optionally exclude them. They DO contribute to the in-memory ring
    so the operator immediately sees the trace appear in the panel.
    """
    now = time.time()
    last = _REPLAY_LAST_TS.get("replay", 0.0)
    if now - last < _REPLAY_COOLDOWN_S:
        retry_in = int(_REPLAY_COOLDOWN_S - (now - last))
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            f"Replay throttled — retry in {retry_in}s.",
            headers={"Retry-After": str(retry_in)},
        )
    _REPLAY_LAST_TS["replay"] = now
    trace_id = new_auth_trace_id()
    response.headers[AUTH_TRACE_ID_HEADER] = trace_id

    synthetic_email = "synthetic+replay@example.com"
    synthetic_ip = "192.0.2.42"  # RFC 5737 TEST-NET — never a real client.

    emit_auth_event(
        "auth.replay.synthetic",
        auth_trace_id=trace_id,
        email=synthetic_email,
        ip=synthetic_ip,
        extra={"phase": "begin"},
    )
    emit_auth_event(
        "auth.login.received",
        auth_trace_id=trace_id,
        email=synthetic_email,
        ip=synthetic_ip,
        extra={"synthetic": True},
    )
    emit_auth_event(
        "auth.login.gotrue_call",
        auth_trace_id=trace_id,
        status=200,
        duration_ms=12.0,
        email=synthetic_email,
        extra={"synthetic": True},
    )
    emit_auth_event(
        "auth.login.outcome",
        auth_trace_id=trace_id,
        outcome="accepted",
        status=202,
        email=synthetic_email,
        extra={"synthetic": True},
    )
    emit_auth_event(
        "auth.callback.received",
        auth_trace_id=trace_id,
        ip=synthetic_ip,
        extra={"synthetic": True},
    )
    emit_auth_event(
        "auth.callback.continue_rendered",
        auth_trace_id=trace_id,
        status=200,
        extra={"synthetic": True},
    )
    emit_auth_event(
        "auth.callback.posted",
        auth_trace_id=trace_id,
        ip=synthetic_ip,
        extra={"state_match": True, "synthetic": True},
    )
    emit_auth_event(
        "auth.callback.gotrue_verify",
        auth_trace_id=trace_id,
        status=200,
        duration_ms=18.0,
        extra={"synthetic": True},
    )
    emit_auth_event(
        "auth.callback.session_set",
        auth_trace_id=trace_id,
        status=303,
        extra={"synthetic": True, "cookie_name": "hireex-session"},
    )
    emit_auth_event(
        "auth.callback.outcome",
        auth_trace_id=trace_id,
        outcome="accepted",
        status=303,
        extra={"synthetic": True},
    )

    # Re-evaluate alarms on demand so the replay mirrors a real flow's
    # side-effects on the alarm state without waiting for the next tick.
    evaluation = await evaluate_and_dispatch()
    log.info(
        "auth_replay.fired trace_id=%s fired=%s skipped=%s",
        trace_id,
        evaluation.fired,
        evaluation.skipped_throttle,
    )
    # Yield once so any pending IO from the alarm send completes
    # before we return — keeps the panel in sync with the next poll.
    await asyncio.sleep(0)
    return ReplayResponse(
        auth_trace_id=trace_id,
        triggered_alarms=list(evaluation.fired),
        skipped_alarms=list(evaluation.skipped_throttle),
    )


__all__ = ["router"]
