"""Calm, silence-by-default notification service."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import desc, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from core.alerts.mailer import (
    MailSendResult,
    MailTransport,
    OperatorMailConfig,
    send_operator_mail,
)
from core.alerts.models import (
    AlertEntry,
    AlertKind,
    AlertPreferences,
    EmailFrequency,
    MailDeliveryAttempt,
)
from core.alerts.tokens import mint_stop_email_token, verify_stop_email_token


@dataclass(frozen=True, slots=True)
class FitPostingHighlight:
    """Minimal data needed to summarise a well-fitting posting calmly."""

    posting_id: int
    role_title: str
    company_title: str
    fit_score: float | None = None


def _ensure_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _resolve_tz(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name or "UTC")
    except ZoneInfoNotFoundError:
        return ZoneInfo("UTC")


def is_within_quiet_hours(
    now_utc: datetime,
    *,
    quiet_start_hour: int,
    quiet_end_hour: int,
    timezone: str = "UTC",
) -> bool:
    """Return True when the user's local hour falls inside quiet hours."""
    if quiet_start_hour == quiet_end_hour:
        return False
    local_hour = _ensure_utc(now_utc).astimezone(_resolve_tz(timezone)).hour  # type: ignore[union-attr]
    if quiet_start_hour < quiet_end_hour:
        return quiet_start_hour <= local_hour < quiet_end_hour
    # Overnight window (for example 22:00 to 08:00).
    return local_hour >= quiet_start_hour or local_hour < quiet_end_hour


def is_summary_period_open(
    frequency: str,
    last_sent_at: datetime | None,
    now_utc: datetime,
) -> bool:
    """Enforce at most one e-mail summary per configured period."""
    if frequency == EmailFrequency.NEVER.value:
        return False
    if last_sent_at is None:
        return True
    last_utc = _ensure_utc(last_sent_at)
    cur_utc = _ensure_utc(now_utc)
    if last_utc is None or cur_utc is None:
        return True
    window = (
        timedelta(days=7)
        if frequency == EmailFrequency.WEEKLY.value
        else timedelta(days=1)
    )
    return (cur_utc - last_utc) >= window


async def get_or_default_preferences(
    session: AsyncSession,
    user_id: UUID,
) -> AlertPreferences:
    """Load persisted preferences, or return silence-by-default settings."""
    row = await session.get(AlertPreferences, user_id)
    if row is not None:
        return row
    return AlertPreferences(user_id=user_id, enabled=False)


async def update_preferences(
    session: AsyncSession,
    user_id: UUID,
    *,
    enabled: bool | None = None,
    topic_good_postings: bool | None = None,
    topic_discovery_issue: bool | None = None,
    topic_tracked_closed: bool | None = None,
    email_frequency: str | None = None,
    quiet_start_hour: int | None = None,
    quiet_end_hour: int | None = None,
    timezone: str | None = None,
    now: datetime | None = None,
) -> AlertPreferences:
    """Create or update the user's notification preferences."""
    ts = _ensure_utc(now) or datetime.now(UTC)
    row = await session.get(AlertPreferences, user_id)
    if row is None:
        row = AlertPreferences(user_id=user_id, updated_at=ts)
        session.add(row)

    if enabled is not None:
        row.enabled = enabled
    if topic_good_postings is not None:
        row.topic_good_postings = topic_good_postings
    if topic_discovery_issue is not None:
        row.topic_discovery_issue = topic_discovery_issue
    if topic_tracked_closed is not None:
        row.topic_tracked_closed = topic_tracked_closed
    if email_frequency is not None:
        row.email_frequency = email_frequency
    if quiet_start_hour is not None:
        row.quiet_start_hour = quiet_start_hour
    if quiet_end_hour is not None:
        row.quiet_end_hour = quiet_end_hour
    if timezone is not None:
        row.timezone = _resolve_tz(timezone).key

    row.updated_at = ts
    await session.flush()
    return row


def format_good_postings_summary(
    postings: list[FitPostingHighlight],
) -> tuple[str, str]:
    """Build a calm summary leading with best-fitting postings + remainder count."""
    ordered = sorted(
        postings,
        key=lambda p: p.fit_score if p.fit_score is not None else -1.0,
        reverse=True,
    )
    top = ordered[:3]
    remainder = len(ordered) - len(top)
    lead_lines = [f"{p.role_title} at {p.company_title}" for p in top]

    title = (
        "New postings that fit your profile"
        if len(ordered) > 1
        else f"New posting that fits: {top[0].role_title}"
    )
    parts = [f"Top matches: {'; '.join(lead_lines)}."]
    if remainder > 0:
        noun = "posting" if remainder == 1 else "postings"
        parts.append(f"There is {remainder} more {noun} waiting in your list." if remainder == 1 else f"There are {remainder} more {noun} waiting in your list.")
    return title, " ".join(parts)


async def record_good_postings_summary(
    session: AsyncSession,
    user_id: UUID,
    postings: list[FitPostingHighlight],
    *,
    now: datetime | None = None,
) -> AlertEntry | None:
    """Create one summary alert for well-fitting postings. No-op when off."""
    if not postings:
        return None
    prefs = await get_or_default_preferences(session, user_id)
    if not prefs.enabled or not prefs.topic_good_postings:
        return None

    title, body = format_good_postings_summary(postings)
    entry = AlertEntry(
        user_id=user_id,
        kind=AlertKind.GOOD_POSTINGS_SUMMARY.value,
        title=title,
        body=body,
        target_path="/",
        created_at=_ensure_utc(now) or datetime.now(UTC),
    )
    session.add(entry)
    await session.flush()
    return entry


async def record_discovery_issue(
    session: AsyncSession,
    user_id: UUID,
    *,
    problem_key: str,
    action_hint: str,
    now: datetime | None = None,
) -> AlertEntry | None:
    """Record one alert per discovery problem, with calm next-step wording."""
    prefs = await get_or_default_preferences(session, user_id)
    if not prefs.enabled or not prefs.topic_discovery_issue:
        return None

    dedup_key = f"discovery:{problem_key.strip()[:120]}"
    existing = (
        await session.execute(
            select(AlertEntry).where(
                AlertEntry.user_id == user_id,
                AlertEntry.dedup_key == dedup_key,
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        return None

    clean_hint = action_hint.strip().replace("!", ".")
    entry = AlertEntry(
        user_id=user_id,
        kind=AlertKind.DISCOVERY_ISSUE.value,
        dedup_key=dedup_key,
        title="Background discovery paused",
        body=f"Discovery stopped checking sources and needs your input. {clean_hint}",
        target_path="/discovery",
        created_at=_ensure_utc(now) or datetime.now(UTC),
    )
    session.add(entry)
    await session.flush()
    return entry


async def record_tracked_posting_closed(
    session: AsyncSession,
    user_id: UUID,
    *,
    posting_id: int,
    role_title: str,
    company_title: str,
    now: datetime | None = None,
) -> AlertEntry | None:
    """Notify calmly when a posting the user is tracking is no longer available."""
    prefs = await get_or_default_preferences(session, user_id)
    if not prefs.enabled or not prefs.topic_tracked_closed:
        return None

    dedup_key = f"tracked_closed:{posting_id}"
    existing = (
        await session.execute(
            select(AlertEntry).where(
                AlertEntry.user_id == user_id,
                AlertEntry.dedup_key == dedup_key,
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        return None

    entry = AlertEntry(
        user_id=user_id,
        kind=AlertKind.TRACKED_CLOSED.value,
        dedup_key=dedup_key,
        title=f"Tracked posting closed: {role_title}",
        body=(
            f"{role_title} at {company_title} is no longer listed on its source site. "
            "Your saved notes remain available under Applications."
        ),
        target_path="/applications",
        created_at=_ensure_utc(now) or datetime.now(UTC),
    )
    session.add(entry)
    await session.flush()
    return entry


async def list_alerts(
    session: AsyncSession,
    user_id: UUID,
    *,
    include_done: bool = True,
    limit: int = 20,
    offset: int = 0,
) -> tuple[list[AlertEntry], int]:
    """Return newest-first paged alerts for ``user_id``."""
    conditions = [AlertEntry.user_id == user_id]
    if not include_done:
        conditions.append(AlertEntry.done_at.is_(None))

    count_stmt = select(func.count()).select_from(AlertEntry)
    for cond in conditions:
        count_stmt = count_stmt.where(cond)
    total = int((await session.execute(count_stmt)).scalar_one())

    stmt = (
        select(AlertEntry)
        .order_by(desc(AlertEntry.created_at), desc(AlertEntry.id))
        .offset(offset)
        .limit(limit)
    )
    for cond in conditions:
        stmt = stmt.where(cond)
    items = list((await session.execute(stmt)).scalars().all())
    return items, total


async def mark_alert_done(
    session: AsyncSession,
    user_id: UUID,
    alert_id: UUID,
    *,
    now: datetime | None = None,
) -> AlertEntry | None:
    """Mark a single alert item done."""
    entry = await session.get(AlertEntry, alert_id)
    if entry is None or entry.user_id != user_id:
        return None
    entry.done_at = entry.done_at or (_ensure_utc(now) or datetime.now(UTC))
    await session.flush()
    return entry


async def mark_all_alerts_done(
    session: AsyncSession,
    user_id: UUID,
    *,
    now: datetime | None = None,
) -> int:
    """Mark all pending alerts for ``user_id`` done."""
    ts = _ensure_utc(now) or datetime.now(UTC)
    stmt = (
        update(AlertEntry)
        .where(AlertEntry.user_id == user_id, AlertEntry.done_at.is_(None))
        .values(done_at=ts)
    )
    res = await session.execute(stmt)
    await session.flush()
    return int(res.rowcount or 0)


async def send_due_email_summary(
    session: AsyncSession,
    *,
    user_id: UUID,
    to_address: str,
    signing_secret: str,
    public_origin: str,
    mail_config: OperatorMailConfig,
    transport: MailTransport | None = None,
    now: datetime | None = None,
) -> MailSendResult:
    """Send at most one calm email summary per period, respecting quiet hours."""
    ts = _ensure_utc(now) or datetime.now(UTC)
    prefs = await get_or_default_preferences(session, user_id)

    if not prefs.enabled or prefs.email_frequency == EmailFrequency.NEVER.value:
        return MailSendResult(
            sent=False,
            configured=mail_config.is_configured,
            reason="Email summaries are turned off for this account.",
        )

    if not mail_config.is_configured:
        return MailSendResult(
            sent=False,
            configured=False,
            reason="Outgoing mail is not configured by the operator.",
        )

    if is_within_quiet_hours(
        ts,
        quiet_start_hour=prefs.quiet_start_hour,
        quiet_end_hour=prefs.quiet_end_hour,
        timezone=prefs.timezone,
    ):
        return MailSendResult(
            sent=False,
            configured=True,
            reason="Deferred during quiet hours.",
        )

    if not is_summary_period_open(
        prefs.email_frequency,
        prefs.last_email_summary_at,
        ts,
    ):
        return MailSendResult(
            sent=False,
            configured=True,
            reason="Summary already sent for the current period.",
        )

    pending_items, _ = await list_alerts(
        session,
        user_id,
        include_done=False,
        limit=10,
        offset=0,
    )
    if not pending_items:
        return MailSendResult(
            sent=False,
            configured=True,
            reason="Nothing new to summarise.",
        )

    token = mint_stop_email_token(user_id, signing_secret)
    stop_link = f"{public_origin.rstrip('/')}/notifications/stopped?token={token}"

    lines = [
        "Here is your Hireex summary.",
        "",
        *[f"- {item.title}: {item.body}" for item in pending_items[:5]],
    ]
    if len(pending_items) > 5:
        lines.append(
            f"There are {len(pending_items) - 5} more items in Hireex."
        )
    lines.extend(
        [
            "",
            f"Stop these emails in one click: {stop_link}",
        ]
    )
    body_text = "\n".join(lines)

    result = await send_operator_mail(
        mail_config,
        to_address=to_address,
        subject="Your Hireex summary",
        body_text=body_text,
        stop_link=stop_link,
        transport=transport,
    )

    session.add(
        MailDeliveryAttempt(
            user_id=user_id,
            ok=result.sent,
            summary_message=result.reason,
            attempted_at=ts,
        )
    )
    if result.sent:
        prefs_row = await session.get(AlertPreferences, user_id)
        if prefs_row is not None:
            prefs_row.last_email_summary_at = ts
            prefs_row.updated_at = ts
    await session.flush()
    return result


async def stop_email_with_token(
    session: AsyncSession,
    *,
    token: str,
    signing_secret: str,
    now: datetime | None = None,
) -> bool:
    """Turn off e-mail summaries via a one-click signed token without sign-in."""
    uid = verify_stop_email_token(token, signing_secret)
    if uid is None:
        return False
    await update_preferences(
        session,
        uid,
        email_frequency=EmailFrequency.NEVER.value,
        now=now,
    )
    return True


async def get_operator_mail_health(
    session: AsyncSession,
    *,
    mail_config: OperatorMailConfig,
) -> dict[str, Any]:
    """One-sentence operator outgoing-mail health status with timestamp and logs."""
    last_attempt = (
        await session.execute(
            select(MailDeliveryAttempt)
            .order_by(desc(MailDeliveryAttempt.attempted_at))
            .limit(1)
        )
    ).scalar_one_or_none()

    if not mail_config.is_configured:
        return {
            "configured": False,
            "working": False,
            "summary": "Outgoing mail is not configured, so no emails are being sent.",
            "last_attempt_at": (
                _ensure_utc(last_attempt.attempted_at)
                if last_attempt is not None
                else None
            ),
            "logs_hint": "docker compose logs api api-worker",
        }

    if last_attempt is None:
        return {
            "configured": True,
            "working": True,
            "summary": "Outgoing mail is configured and ready, with no delivery attempts yet.",
            "last_attempt_at": None,
            "logs_hint": "docker compose logs api api-worker",
        }

    ts = _ensure_utc(last_attempt.attempted_at)
    if last_attempt.ok:
        summary = "Outgoing mail is working normally."
    else:
        summary = f"Outgoing mail failed on the last attempt: {last_attempt.summary_message}"

    return {
        "configured": True,
        "working": bool(last_attempt.ok),
        "summary": summary,
        "last_attempt_at": ts,
        "logs_hint": "docker compose logs api api-worker",
    }
