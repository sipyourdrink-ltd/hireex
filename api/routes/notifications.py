"""MT-874 — in-app notifications (MVP).

Three endpoints, all gated by ``Depends(get_current_user)`` (mounted
under the global ``auth_dep`` in :mod:`api.main`):

* ``GET  /notifications``               — list the caller's open inbox
                                          (newest first, dismissed
                                          rows excluded). Cursor-based
                                          pagination via ``before_id``.
* ``GET  /notifications/stream``        — Server-Sent Events tail of
                                          new rows for the caller.
                                          15-second heartbeat keeps
                                          Cloudflare / nginx idle-cuts
                                          at bay; reconnects resume via
                                          the ``Last-Event-Id`` header.
* ``POST /notifications/{id}/dismiss``  — soft-delete (stamps
                                          ``dismissed_at`` so the row
                                          disappears from the inbox
                                          without losing audit trail).

The table itself ships in the sibling migration
``2026_05_01_0004_notifications_table``. Backend writers (score-drain
completion, low-wallet alert, paid-call success) are TODO — the MVP
scope is API + storage + UI shell. The seed ``kind`` enum is
documented inline in :data:`SEED_KINDS` so future writers can enforce
membership at insert time.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
import json
import logging
from typing import Annotated, Final
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from api.dependencies import get_db
from api.deps.auth import CurrentUser, get_current_user
from core.db.engine import get_session

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/notifications", tags=["notifications"])


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# Kinds the MVP UI knows how to render. Backend writers should use one
# of these; unknown kinds still flow through but the toast falls back
# to the generic "info" treatment on the client.
SEED_KINDS: Final[frozenset[str]] = frozenset(
    {
        "score_drain_complete",
        "wallet_low",
        "paid_call_succeeded",
    },
)

# SSE pacing — matches the agent log stream so a single proxy budget
# governs both surfaces (see ``api.routes.agent._SSE_*``).
_SSE_POLL_SECONDS: Final[float] = 1.5
_SSE_HEARTBEAT_SECONDS: Final[float] = 15.0
_SSE_LIST_LIMIT: Final[int] = 100


# ---------------------------------------------------------------------------
# Response models
# ---------------------------------------------------------------------------


class Notification(BaseModel):
    """One ``notifications`` row rendered for the API."""

    id: str
    kind: str
    title: str
    body: str | None = None
    created_at: str
    read_at: str | None = None


class NotificationListResponse(BaseModel):
    """Body of ``GET /notifications``."""

    rows: list[Notification] = Field(default_factory=list)
    next_cursor: str | None = None


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


@router.get("")
async def list_notifications(
    current_user: Annotated[CurrentUser, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_db)],
    before_id: Annotated[str | None, Query(description="Opaque cursor — id of last row in prior page")] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> NotificationListResponse:
    """Return the caller's open inbox, newest first.

    ``dismissed_at IS NOT NULL`` rows are filtered out (the partial
    index ``ix_notifications_user_inbox`` is keyed accordingly so this
    is a single-index scan even for noisy users).
    """
    params: dict[str, object] = {"uid": str(current_user.id), "lim": limit + 1}
    if before_id:
        try:
            UUID(before_id)
        except ValueError as exc:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                "before_id must be a UUID",
            ) from exc
        sql = text(
            """
            SELECT id::text AS id, kind, title, body,
                   created_at, read_at
              FROM notifications
             WHERE user_id = :uid
               AND dismissed_at IS NULL
               AND created_at < (
                   SELECT created_at FROM notifications WHERE id = CAST(:cursor AS uuid)
               )
             ORDER BY created_at DESC
             LIMIT :lim
            """,
        )
        params["cursor"] = before_id
    else:
        sql = text(
            """
            SELECT id::text AS id, kind, title, body,
                   created_at, read_at
              FROM notifications
             WHERE user_id = :uid
               AND dismissed_at IS NULL
             ORDER BY created_at DESC
             LIMIT :lim
            """,
        )
    rows = (await session.execute(sql, params)).mappings().all()
    overflow = len(rows) > limit
    sliced = rows[:limit]
    parsed = [
        Notification(
            id=str(r["id"]),
            kind=str(r["kind"]),
            title=str(r["title"]),
            body=(str(r["body"]) if r["body"] is not None else None),
            created_at=str(r["created_at"]),
            read_at=(str(r["read_at"]) if r["read_at"] is not None else None),
        )
        for r in sliced
    ]
    next_cursor = parsed[-1].id if overflow and parsed else None
    return NotificationListResponse(rows=parsed, next_cursor=next_cursor)


@router.post(
    "/{notification_id}/dismiss",
    status_code=status.HTTP_204_NO_CONTENT,
    response_model=None,
    responses={404: {"description": "Notification not found or not owned by caller."}},
)
async def dismiss_notification(
    notification_id: UUID,
    current_user: Annotated[CurrentUser, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_db)],
) -> None:
    """Stamp ``dismissed_at = now()`` on the caller's notification row.

    Idempotent: dismissing an already-dismissed row is a 204 no-op so
    the optimistic UI in the popover never has to reconcile a 4xx.
    Cross-user dismiss attempts return 404 to avoid leaking row
    existence.
    """
    result = await session.execute(
        text(
            """
            UPDATE notifications
               SET dismissed_at = COALESCE(dismissed_at, now())
             WHERE id = :nid
               AND user_id = :uid
            RETURNING id
            """,
        ),
        {"nid": str(notification_id), "uid": str(current_user.id)},
    )
    if result.first() is None:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            "Notification not found.",
        )
    await session.commit()


@router.get("/stream")
async def stream_notifications(
    request: Request,
    current_user: Annotated[CurrentUser, Depends(get_current_user)],
) -> StreamingResponse:
    """Live SSE tail of ``notifications`` rows for the caller.

    The browser's native ``EventSource`` resends ``Last-Event-Id`` on
    reconnect; we honour it by polling for ``created_at`` strictly
    greater than the row that produced the prior id. The 15-second
    heartbeat (``: heartbeat\\n\\n``) keeps Cloudflare / nginx from
    severing the idle stream and matches the cadence in
    ``api.routes.agent._sse_event_generator``.
    """
    return StreamingResponse(
        _sse_event_generator(request, str(current_user.id)),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# ---------------------------------------------------------------------------
# SSE generator
# ---------------------------------------------------------------------------


async def _sse_event_generator(
    request: Request,
    user_id: str,
) -> AsyncIterator[bytes]:
    """Yield SSE frames for the caller's new notifications.

    Polling cadence is ``_SSE_POLL_SECONDS``; the heartbeat fires after
    ``_SSE_HEARTBEAT_SECONDS`` of silence. Each frame's ``id:`` line
    carries the row UUID so a reconnect resumes via ``Last-Event-Id``.
    The handler exits the moment ``request.is_disconnected()`` flips —
    no leaked DB sessions, no half-open EventSource fan-out.
    """
    last_id_header = request.headers.get("Last-Event-Id", "")
    last_seen_id: str | None = last_id_header or None
    since_heartbeat = 0.0
    while True:
        if await request.is_disconnected():
            return
        try:
            rows = await _fetch_unseen(user_id, last_seen_id)
        except Exception:
            logger.warning(
                "notifications.sse.poll_failed user_id=%s",
                user_id,
                exc_info=True,
            )
            rows = []
        for row in rows:
            last_seen_id = str(row["id"])
            payload = {
                "id": last_seen_id,
                "kind": str(row["kind"]),
                "title": str(row["title"]),
                "body": (str(row["body"]) if row["body"] is not None else None),
                "created_at": str(row["created_at"]),
            }
            yield (
                f"id: {last_seen_id}\n"
                f"data: {json.dumps(payload)}\n\n"
            ).encode()
            since_heartbeat = 0.0
        since_heartbeat += _SSE_POLL_SECONDS
        if not rows and since_heartbeat >= _SSE_HEARTBEAT_SECONDS:
            since_heartbeat = 0.0
            yield b": heartbeat\n\n"
        await asyncio.sleep(_SSE_POLL_SECONDS)


async def _fetch_unseen(
    user_id: str,
    last_seen_id: str | None,
) -> list[dict[str, object]]:
    """Return up to ``_SSE_LIST_LIMIT`` rows newer than ``last_seen_id``.

    Each call opens its own session so the SSE generator does not pin a
    long-lived connection from the request-scoped pool.
    """
    params: dict[str, object] = {"uid": user_id, "lim": _SSE_LIST_LIMIT}
    if last_seen_id:
        sql = text(
            """
            SELECT id::text AS id, kind, title, body, created_at
              FROM notifications
             WHERE user_id = :uid
               AND dismissed_at IS NULL
               AND created_at > (
                   SELECT created_at FROM notifications WHERE id = CAST(:cursor AS uuid)
               )
             ORDER BY created_at ASC
             LIMIT :lim
            """,
        )
        params["cursor"] = last_seen_id
    else:
        sql = text(
            """
            SELECT id::text AS id, kind, title, body, created_at
              FROM notifications
             WHERE user_id = :uid
               AND dismissed_at IS NULL
             ORDER BY created_at ASC
             LIMIT :lim
            """,
        )
    async with get_session() as session:
        rows = (await session.execute(sql, params)).mappings().all()
    return [dict(r) for r in rows]


__all__ = ["SEED_KINDS", "router"]
