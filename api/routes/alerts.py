"""Notification preferences, in-app alert list, one-click email stop, and operator mail health."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from api.dependencies import DBDep
from api.deps.auth import CurrentUser, require_admin
from core.alerts.mailer import OperatorMailConfig
from core.alerts.models import AlertEntry, AlertPreferences
from core.alerts.service import (
    get_operator_mail_health,
    get_or_default_preferences,
    list_alerts,
    mark_alert_done,
    mark_all_alerts_done,
    stop_email_with_token,
    update_preferences,
)
from core.config import get_settings
from core.db.models import User

router = APIRouter(prefix="/alerts", tags=["alerts"])
public_router = APIRouter(prefix="/alerts", tags=["alerts-public"])
admin_router = APIRouter(prefix="/alerts", tags=["admin", "alerts"])

EmailFrequencyLiteral = Literal["never", "daily", "weekly"]


class AlertPreferencesOut(BaseModel):
    enabled: bool
    topic_good_postings: bool
    topic_discovery_issue: bool
    topic_tracked_closed: bool
    email_frequency: str
    quiet_start_hour: int
    quiet_end_hour: int
    timezone: str
    mail_configured_by_operator: bool
    updated_at: datetime


class AlertPreferencesUpdateIn(BaseModel):
    enabled: bool | None = None
    topic_good_postings: bool | None = None
    topic_discovery_issue: bool | None = None
    topic_tracked_closed: bool | None = None
    email_frequency: EmailFrequencyLiteral | None = None
    quiet_start_hour: int | None = Field(default=None, ge=0, le=23)
    quiet_end_hour: int | None = Field(default=None, ge=0, le=23)
    timezone: str | None = Field(default=None, max_length=64)


class AlertEntryOut(BaseModel):
    id: UUID
    kind: str
    title: str
    body: str
    target_path: str
    done_at: datetime | None = None
    created_at: datetime


class AlertListOut(BaseModel):
    items: list[AlertEntryOut]
    total: int
    limit: int
    offset: int
    has_more: bool


class MarkAllDoneOut(BaseModel):
    marked_done: int


class StopEmailOut(BaseModel):
    stopped: bool
    message: str


class OperatorMailHealthOut(BaseModel):
    configured: bool
    working: bool
    summary: str
    last_attempt_at: datetime | None = None
    logs_hint: str


def _serialize_prefs(
    prefs: AlertPreferences,
    *,
    mail_configured: bool,
) -> AlertPreferencesOut:
    return AlertPreferencesOut(
        enabled=prefs.enabled,
        topic_good_postings=prefs.topic_good_postings,
        topic_discovery_issue=prefs.topic_discovery_issue,
        topic_tracked_closed=prefs.topic_tracked_closed,
        email_frequency=prefs.email_frequency,
        quiet_start_hour=prefs.quiet_start_hour,
        quiet_end_hour=prefs.quiet_end_hour,
        timezone=prefs.timezone,
        mail_configured_by_operator=mail_configured,
        updated_at=prefs.updated_at,
    )


def _serialize_entry(entry: AlertEntry) -> AlertEntryOut:
    return AlertEntryOut(
        id=entry.id,
        kind=entry.kind,
        title=entry.title,
        body=entry.body,
        target_path=entry.target_path,
        done_at=entry.done_at,
        created_at=entry.created_at,
    )


@router.get("/preferences", response_model=AlertPreferencesOut)
async def read_preferences(
    current_user: CurrentUser,
    session: Annotated[AsyncSession, DBDep],
) -> AlertPreferencesOut:
    """Return the user's notification settings (off by default)."""
    prefs = await get_or_default_preferences(session, current_user.id)
    mail_cfg = OperatorMailConfig.from_env()
    return _serialize_prefs(prefs, mail_configured=mail_cfg.is_configured)


@router.put("/preferences", response_model=AlertPreferencesOut)
async def write_preferences(
    body: AlertPreferencesUpdateIn,
    current_user: CurrentUser,
    session: Annotated[AsyncSession, DBDep],
) -> AlertPreferencesOut:
    """Update notification preferences."""
    prefs = await update_preferences(
        session,
        current_user.id,
        enabled=body.enabled,
        topic_good_postings=body.topic_good_postings,
        topic_discovery_issue=body.topic_discovery_issue,
        topic_tracked_closed=body.topic_tracked_closed,
        email_frequency=body.email_frequency,
        quiet_start_hour=body.quiet_start_hour,
        quiet_end_hour=body.quiet_end_hour,
        timezone=body.timezone,
    )
    await session.commit()
    mail_cfg = OperatorMailConfig.from_env()
    return _serialize_prefs(prefs, mail_configured=mail_cfg.is_configured)


@router.get("", response_model=AlertListOut)
async def browse_alerts(
    current_user: CurrentUser,
    session: Annotated[AsyncSession, DBDep],
    include_done: Annotated[bool, Query()] = True,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> AlertListOut:
    """Return the user's in-app notifications, newest first with paging."""
    items, total = await list_alerts(
        session,
        current_user.id,
        include_done=include_done,
        limit=limit,
        offset=offset,
    )
    return AlertListOut(
        items=[_serialize_entry(x) for x in items],
        total=total,
        limit=limit,
        offset=offset,
        has_more=(offset + len(items)) < total,
    )


@router.post("/{alert_id}/done", response_model=AlertEntryOut)
async def mark_one_done(
    alert_id: UUID,
    current_user: CurrentUser,
    session: Annotated[AsyncSession, DBDep],
) -> AlertEntryOut:
    """Mark a single notification done."""
    entry = await mark_alert_done(session, current_user.id, alert_id)
    if entry is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Notification not found.")
    await session.commit()
    return _serialize_entry(entry)


@router.post("/done-all", response_model=MarkAllDoneOut)
async def mark_all_done(
    current_user: CurrentUser,
    session: Annotated[AsyncSession, DBDep],
) -> MarkAllDoneOut:
    """Mark all pending notifications done in one action."""
    count = await mark_all_alerts_done(session, current_user.id)
    await session.commit()
    return MarkAllDoneOut(marked_done=count)


# ---------------------------------------------------------------------------
# Public one-click stop-email route (Item 5 — works without signing in)
# ---------------------------------------------------------------------------


async def _handle_stop_email(
    token: str,
    session: AsyncSession,
) -> StopEmailOut:
    secret = get_settings().auth.jwt_secret
    if not secret:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Email stop links are not configured on this server yet.",
        )
    stopped = await stop_email_with_token(
        session,
        token=token,
        signing_secret=secret,
    )
    if not stopped:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "This link is not valid. You can also turn off email summaries in Hireex settings.",
        )
    await session.commit()
    return StopEmailOut(
        stopped=True,
        message="Email summaries have been turned off. You can turn them back on in settings at any time.",
    )


@public_router.get("/stop-email", response_model=StopEmailOut)
async def stop_email_get(
    token: Annotated[str, Query(min_length=10, max_length=256)],
    session: Annotated[AsyncSession, DBDep],
) -> StopEmailOut:
    """One-click email stop via link without signing in."""
    return await _handle_stop_email(token, session)


@public_router.post("/stop-email", response_model=StopEmailOut)
async def stop_email_post(
    token: Annotated[str, Query(min_length=10, max_length=256)],
    session: Annotated[AsyncSession, DBDep],
) -> StopEmailOut:
    """RFC 8058 POST one-click email stop without signing in."""
    return await _handle_stop_email(token, session)


# ---------------------------------------------------------------------------
# Operator outgoing-mail health (Item 6)
# ---------------------------------------------------------------------------


@admin_router.get("/mail-health", response_model=OperatorMailHealthOut)
async def operator_mail_health(
    _admin: Annotated[User, Depends(require_admin)],
    session: Annotated[AsyncSession, DBDep],
) -> OperatorMailHealthOut:
    """Report outgoing mail health in one sentence with timestamp and logs location."""
    mail_cfg = OperatorMailConfig.from_env()
    data = await get_operator_mail_health(session, mail_config=mail_cfg)
    return OperatorMailHealthOut(**data)


__all__ = ["admin_router", "public_router", "router"]
