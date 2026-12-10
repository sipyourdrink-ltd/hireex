"""Notification inbox, preferences, stream, and the signed email boundary.

Every authenticated route resolves the caller through :func:`app.auth.identity`
and delegates to :class:`NotificationService`, which stamps the transaction for
row-level security. The unsubscribe route is the one deliberate exception: it
carries an HMAC token bound to one user and topic so an email link can stop
notifications without a login. It cannot read anything else.

``GET /api/notifications/stream`` sends server-sent events with the current
unread count; ``GET /api/notifications/unread-count`` is the polling fallback
for a client or proxy that cannot hold a stream. Neither invents an event that
was not stored.
"""

from __future__ import annotations

import asyncio
import json
import secrets
from collections.abc import AsyncIterator
from datetime import datetime
from time import monotonic
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict

from app.auth import identity
from app.demo import require_not_demo
from app.services.notifications import (
    MAX_PAGE_SIZE,
    InvalidUnsubscribeToken,
    NotificationPreferences,
    NotificationService,
    PreferencePatch,
    UnknownNotification,
)
from app.tables.identity import User

router = APIRouter()
_NO_STORE = {"Cache-Control": "no-store"}
_MAX_STREAM_SECONDS = 30


class NotificationView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    topic: str
    title: str
    body: str
    link: str | None
    delivery_state: str
    email_state: str
    deliver_after: datetime
    created_at: datetime
    read_at: datetime | None


class NotificationListView(BaseModel):
    items: list[NotificationView]
    unread: int
    next_cursor: str | None


class CountView(BaseModel):
    unread: int


class TransitionView(BaseModel):
    item: NotificationView
    unread: int


class BulkTransitionView(BaseModel):
    changed: int
    unread: int


class EmailStatusView(BaseModel):
    configured: bool
    state: str


def _service(request: Request) -> NotificationService:
    state = request.app.state
    secret = getattr(state, "notification_secret", None)
    if not secret:
        secret = getattr(getattr(state, "settings", None), "jwt_secret", None)
    if not secret:
        secret = getattr(state, "notification_fallback_secret", None)
        if secret is None:
            secret = secrets.token_hex(32)
            state.notification_fallback_secret = secret
    return NotificationService(
        secret,
        email_sender=getattr(state, "notification_email_sender", None),
    )


def _not_found() -> HTTPException:
    return HTTPException(status_code=404, detail="notification not found", headers=_NO_STORE)


@router.get("/api/notifications/settings", response_model=NotificationPreferences)
async def read_notification_settings(
    request: Request,
    response: Response,
    user: User = Depends(identity),
) -> NotificationPreferences:
    response.headers.update(_NO_STORE)
    return await _service(request).get_preferences(user.id)


@router.put("/api/notifications/settings", response_model=NotificationPreferences)
async def write_notification_settings(
    patch: PreferencePatch,
    request: Request,
    response: Response,
    user: User = Depends(identity),
) -> NotificationPreferences:
    require_not_demo(request)
    response.headers.update(_NO_STORE)
    try:
        return await _service(request).update_preferences(user.id, patch)
    except ValueError as error:
        raise HTTPException(
            status_code=422, detail=str(error), headers=_NO_STORE
        ) from error


@router.get("/api/notifications/email-status", response_model=EmailStatusView)
async def email_status(
    request: Request,
    response: Response,
    user: User = Depends(identity),
) -> EmailStatusView:
    """Truthful mail health: no sender means email is unavailable, not "sent"."""

    response.headers.update(_NO_STORE)
    service = _service(request)
    configured = service.email_configured()
    return EmailStatusView(
        configured=configured,
        state="configured" if configured else "unavailable",
    )


@router.get("/api/notifications/unread-count", response_model=CountView)
async def unread_count(
    request: Request,
    response: Response,
    user: User = Depends(identity),
) -> CountView:
    response.headers.update(_NO_STORE)
    return CountView(unread=await _service(request).unread_count(user.id))


@router.get("/api/notifications", response_model=NotificationListView)
async def list_notifications(
    request: Request,
    response: Response,
    user: User = Depends(identity),
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)] = MAX_PAGE_SIZE,
    cursor: Annotated[str | None, Query(max_length=512)] = None,
) -> NotificationListView:
    response.headers.update(_NO_STORE)
    try:
        page = await _service(request).list_notifications(
            user.id, limit=limit, cursor=cursor
        )
    except ValueError as error:
        raise HTTPException(
            status_code=400, detail=str(error), headers=_NO_STORE
        ) from error
    return NotificationListView(
        items=[NotificationView.model_validate(row) for row in page.items],
        unread=page.unread,
        next_cursor=page.next_cursor,
    )


@router.get("/api/notifications/stream")
async def stream_notifications(
    request: Request,
    user: User = Depends(identity),
    seconds: Annotated[int, Query(ge=0, le=_MAX_STREAM_SECONDS)] = 25,
    interval: Annotated[int, Query(ge=1, le=_MAX_STREAM_SECONDS)] = 5,
) -> StreamingResponse:
    """Server-sent unread counts; ``seconds=0`` emits one event and closes."""

    service = _service(request)

    async def events() -> AsyncIterator[str]:
        deadline = monotonic() + seconds
        while True:
            unread = await service.unread_count(user.id)
            payload = json.dumps({"unread": unread}, separators=(",", ":"))
            yield f"event: unread\ndata: {payload}\n\n"
            if monotonic() >= deadline:
                return
            await asyncio.sleep(interval)
            if await request.is_disconnected():
                return

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={**_NO_STORE, "X-Accel-Buffering": "no"},
    )


@router.post("/api/notifications/read-all", response_model=BulkTransitionView)
async def read_all(
    request: Request,
    response: Response,
    user: User = Depends(identity),
) -> BulkTransitionView:
    response.headers.update(_NO_STORE)
    service = _service(request)
    changed = await service.mark_all_read(user.id)
    return BulkTransitionView(changed=changed, unread=await service.unread_count(user.id))


@router.post("/api/notifications/dismiss-all", response_model=BulkTransitionView)
async def dismiss_all(
    request: Request,
    response: Response,
    user: User = Depends(identity),
) -> BulkTransitionView:
    response.headers.update(_NO_STORE)
    service = _service(request)
    changed = await service.dismiss_all(user.id)
    return BulkTransitionView(changed=changed, unread=await service.unread_count(user.id))


@router.post("/api/notifications/{notification_id}/read", response_model=TransitionView)
async def mark_read(
    notification_id: UUID,
    request: Request,
    response: Response,
    user: User = Depends(identity),
) -> TransitionView:
    response.headers.update(_NO_STORE)
    service = _service(request)
    try:
        row = await service.mark_read(user.id, notification_id)
    except UnknownNotification:
        raise _not_found() from None
    return TransitionView(
        item=NotificationView.model_validate(row),
        unread=await service.unread_count(user.id),
    )


@router.post("/api/notifications/{notification_id}/dismiss", response_model=TransitionView)
async def dismiss(
    notification_id: UUID,
    request: Request,
    response: Response,
    user: User = Depends(identity),
) -> TransitionView:
    response.headers.update(_NO_STORE)
    service = _service(request)
    try:
        row = await service.dismiss(user.id, notification_id)
    except UnknownNotification:
        raise _not_found() from None
    return TransitionView(
        item=NotificationView.model_validate(row),
        unread=await service.unread_count(user.id),
    )


@router.get("/api/notifications/unsubscribe")
async def unsubscribe(
    request: Request,
    response: Response,
    token: Annotated[str, Query(min_length=1, max_length=512)],
) -> dict[str, object]:
    """Signed, login-free stop for one topic; no identity is resolved."""

    try:
        _user_id, topic = await _service(request).unsubscribe(token)
    except InvalidUnsubscribeToken as error:
        raise HTTPException(
            status_code=400, detail=str(error), headers=_NO_STORE
        ) from error
    response.headers.update(_NO_STORE)
    return {"unsubscribed": True, "topic": topic}
