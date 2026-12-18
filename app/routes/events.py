"""Ordered per-run event polling and server-sent event streaming.

Polling returns an ordered page after a sequence cursor. The stream sends the
same records with an ``id:`` per sequence and a ``retry:`` hint. Reconnects
resume after the later of ``after`` and ``Last-Event-ID``. After observing a
terminal status, the stream sends ``end`` when it reaches the last available
page. Events recorded after that read are available through polling.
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
from app.services.discovery import MAX_EVENT_PAGE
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


def _last_event_id(request: Request) -> int:
    header = request.headers.get("last-event-id", "")
    if header.isascii() and header.isdecimal():
        try:
            return int(header)
        except ValueError:
            return 0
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
        events = await service.events(user.id, run_id, after=after or _last_event_id(request))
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

    cursor = max(after, _last_event_id(request))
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
                # A terminal status and its event commit together. Reading
                # the status first ensures the following history read can
                # observe that terminal event.
                try:
                    current = await service.get_run(user.id, run_id)
                    if current is None:
                        raise RunNotFound(run_id)
                    events = await service.events(user.id, run_id, after=last)
                except RunNotFound:
                    yield 'event: error\ndata: {"reason": "run removed"}\n\n'
                    return
                for event in events:
                    last = event.sequence
                    yield _sse(EventView.from_event(event))
                has_full_page = len(events) == MAX_EVENT_PAGE
                if current.status in TERMINAL_RUN_STATUSES and not has_full_page:
                    payload = json.dumps(
                        {"run_id": str(run_id), "status": current.status}, sort_keys=True
                    )
                    yield f"event: end\ndata: {payload}\n\n"
                    return
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return
                if await request.is_disconnected():
                    return
                if not has_full_page:
                    await sleep(min(poll_seconds, remaining))  # type: ignore[misc]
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
