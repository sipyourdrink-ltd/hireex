"""Ordered per-run event polling and server-sent event streaming.

Polling is the compatible fallback: it returns every event after a sequence
cursor, so a client that hid the tab, lost the stream or reloaded the page can
resume without gaps or duplicates. The stream sends the same records with an
``id:`` per sequence, a ``retry:`` hint and a terminal ``end`` event. A run that
is still open ends its stream at the caller's deadline so the client reconnects;
nothing claims success that the run does not have.
"""

from __future__ import annotations

import asyncio
import json
import math
import time
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from app.auth import identity
from app.routes.discovery import RunView, service_for
from app.tables.discovery import RunNotFound
from app.tables.identity import User
from domain.run_state import TERMINAL_RUN_STATUSES, RunEvent

router = APIRouter()

DEFAULT_POLL_SECONDS = 1.0
DEFAULT_STREAM_SECONDS = 60.0
MAX_STREAM_SECONDS = 300.0
MIN_STREAM_SECONDS = 0.05
SSE_RETRY_MILLISECONDS = 3000


class EventView(BaseModel):
    run_id: UUID
    sequence: int
    kind: str
    severity: str
    from_status: str | None
    to_status: str | None
    actor: str | None
    message: str | None
    details: dict[str, object]
    created_at: datetime

    @classmethod
    def from_event(cls, event: RunEvent) -> EventView:
        return cls(
            run_id=event.run_id,
            sequence=event.sequence,
            kind=event.kind,
            severity=event.severity,
            from_status=event.from_status,
            to_status=event.to_status,
            actor=event.actor,
            message=event.message,
            details=event.details,
            created_at=event.created_at,
        )


class RunEventsView(BaseModel):
    run: RunView
    events: list[EventView]
    latest_sequence: int
    poll_interval_ms: int


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _after(request: Request, after: int) -> int:
    if after > 0:
        return after
    header = request.headers.get("last-event-id")
    if header is not None and header.isdigit():
        return int(header)
    return 0


def _sleep_for(request: Request) -> Callable[[float], object]:
    sleep = getattr(request.app.state, "discovery_stream_sleep", None)
    return sleep if callable(sleep) else asyncio.sleep


def _sse(event: EventView) -> str:
    payload = json.dumps(event.model_dump(mode="json"), sort_keys=True)
    return f"id: {event.sequence}\nevent: {event.kind}\ndata: {payload}\n\n"


@router.get("/api/discovery/runs/{run_id}/events", response_model=RunEventsView)
async def poll_events(
    run_id: UUID,
    request: Request,
    response: Response,
    after: int = Query(default=0, ge=0),
    user: User = Depends(identity),
) -> RunEventsView:
    response.headers["Cache-Control"] = "no-store"
    service = service_for(request)
    run = await service.get_run(user.id, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail=f"discovery run {run_id} does not exist")
    try:
        events = await service.events(user.id, run_id, after=_after(request, after))
    except RunNotFound:
        raise HTTPException(
            status_code=404, detail=f"discovery run {run_id} does not exist"
        ) from None
    views = [EventView.from_event(event) for event in events]
    return RunEventsView(
        run=RunView.from_run(run),
        events=views,
        latest_sequence=views[-1].sequence if views else after,
        poll_interval_ms=SSE_RETRY_MILLISECONDS,
    )


@router.get("/api/discovery/runs/{run_id}/events/stream")
async def stream_events(
    run_id: UUID,
    request: Request,
    after: int = Query(default=0, ge=0),
    max_seconds: float = Query(default=DEFAULT_STREAM_SECONDS),
    user: User = Depends(identity),
) -> StreamingResponse:
    if not math.isfinite(max_seconds) or max_seconds <= 0:
        raise HTTPException(status_code=422, detail="max_seconds must be positive")
    deadline_seconds = min(max(max_seconds, MIN_STREAM_SECONDS), MAX_STREAM_SECONDS)
    service = service_for(request)
    run = await service.get_run(user.id, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail=f"discovery run {run_id} does not exist")

    cursor = _after(request, after)
    sleep = _sleep_for(request)
    poll_seconds = float(
        getattr(request.app.state, "discovery_stream_poll_seconds", DEFAULT_POLL_SECONDS)
    )

    async def generate() -> AsyncIterator[str]:
        last = cursor
        deadline = time.monotonic() + deadline_seconds
        yield f"retry: {SSE_RETRY_MILLISECONDS}\n\n"
        try:
            while True:
                try:
                    events = await service.events(user.id, run_id, after=last)
                except RunNotFound:
                    yield "event: error\ndata: {\"reason\": \"run removed\"}\n\n"
                    return
                for event in events:
                    last = event.sequence
                    yield _sse(EventView.from_event(event))
                current = await service.get_run(user.id, run_id)
                if current is None:
                    yield "event: error\ndata: {\"reason\": \"run removed\"}\n\n"
                    return
                if current.status in TERMINAL_RUN_STATUSES:
                    payload = json.dumps(
                        {"run_id": str(run_id), "status": current.status}, sort_keys=True
                    )
                    yield f"event: end\ndata: {payload}\n\n"
                    return
                if time.monotonic() >= deadline:
                    return
                if await request.is_disconnected():
                    return
                await sleep(poll_seconds)  # type: ignore[misc]
        except asyncio.CancelledError:
            raise

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-store",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


__all__ = ["router", "EventView", "RunEventsView"]
