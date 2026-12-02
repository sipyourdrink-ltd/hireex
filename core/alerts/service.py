"""Calm, silence-by-default notification service."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import logging
import os
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import desc, func, select, text, update
from sqlalchemy.exc import IntegrityError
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
from core.db.models import User

logger = logging.getLogger(__name__)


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
                AlertEntry.done_at.is_(None),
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
    try:
        async with session.begin_nested():
            session.add(entry)
            await session.flush()
    except IntegrityError:
        return None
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
                AlertEntry.done_at.is_(None),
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
    try:
        async with session.begin_nested():
            session.add(entry)
            await session.flush()
    except IntegrityError:
        return None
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

    unemailed_filter = (
        AlertEntry.user_id == user_id,
        AlertEntry.done_at.is_(None),
        AlertEntry.emailed_at.is_(None),
    )
    total_unemailed = int(
        (
            await session.execute(
                select(func.count()).select_from(AlertEntry).where(*unemailed_filter)
            )
        ).scalar_one()
    )
    if total_unemailed == 0:
        return MailSendResult(
            sent=False,
            configured=True,
            reason="Nothing new to summarise.",
        )

    preview_items = list(
        (
            await session.execute(
                select(AlertEntry)
                .where(*unemailed_filter)
                .order_by(desc(AlertEntry.created_at), desc(AlertEntry.id))
                .limit(5)
            )
        )
        .scalars()
        .all()
    )

    token = mint_stop_email_token(user_id, signing_secret)
    stop_link = f"{public_origin.rstrip('/')}/notifications/stopped?token={token}"

    lines = [
        "Here is your Hireex summary.",
        "",
        *[f"- {item.title}: {item.body}" for item in preview_items],
    ]
    remaining_count = total_unemailed - len(preview_items)
    if remaining_count > 0:
        lines.append(f"There are {remaining_count} more items in Hireex.")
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
        await session.execute(
            update(AlertEntry).where(*unemailed_filter).values(emailed_at=ts)
        )
        prefs_row = await session.get(AlertPreferences, user_id)
        if prefs_row is not None:
            prefs_row.last_email_summary_at = ts
            prefs_row.updated_at = ts
    await session.flush()
    return result


async def run_due_email_summaries(
    session: AsyncSession,
    *,
    mail_config: OperatorMailConfig | None = None,
    signing_secret: str | None = None,
    public_origin: str | None = None,
    transport: MailTransport | None = None,
    now: datetime | None = None,
) -> int:
    """Periodic worker task: send due email summaries for opted-in users."""
    cfg = mail_config or OperatorMailConfig.from_env()
    if not cfg.is_configured:
        return 0

    secret = signing_secret
    if not secret:
        from core.config import get_settings

        secret = (get_settings().auth.jwt_secret or "").strip()
    if not secret:
        logger.debug("alerts.summary_skipped_no_signing_secret")
        return 0

    if public_origin:
        origin = public_origin.strip()
    else:
        from core.config import get_settings

        settings_origin = (get_settings().web.public_origin or "").strip()
        env_origin = os.environ.get("HIREEX_PUBLIC_ORIGIN", "").strip()
        if settings_origin and (
            settings_origin != "http://localhost:3000" or not env_origin
        ):
            origin = settings_origin
        else:
            origin = env_origin or settings_origin or "http://localhost:3000"
    ts = _ensure_utc(now) or datetime.now(UTC)

    stmt = (
        select(AlertPreferences.user_id, User.email)
        .join(User, User.id == AlertPreferences.user_id)
        .where(
            AlertPreferences.enabled.is_(True),
            AlertPreferences.email_frequency != EmailFrequency.NEVER.value,
        )
    )
    rows = (await session.execute(stmt)).all()
    sent_count = 0
    for uid, email in rows:
        if not email:
            continue
        res = await send_due_email_summary(
            session,
            user_id=uid,
            to_address=str(email),
            signing_secret=secret,
            public_origin=origin,
            mail_config=cfg,
            transport=transport,
            now=ts,
        )
        if res.sent:
            sent_count += 1
    return sent_count


async def notify_tracked_posting_closed(
    session: AsyncSession,
    *,
    job_id: int,
    role_title: str,
    company_title: str,
    now: datetime | None = None,
) -> int:
    """Create ``tracked_closed`` alerts for opted-in users tracking ``job_id``."""
    tracked_users: set[UUID] = set()
    for sql in (
        "SELECT DISTINCT user_id FROM job_scores "
        "WHERE job_id = :job_id AND user_action IN ('next', 'applied', 'interview', 'offer')",
        "SELECT DISTINCT user_id FROM user_job_actions "
        "WHERE job_id = :job_id AND action IN ('next', 'applied', 'interview', 'offer')",
    ):
        try:
            async with session.begin_nested():
                res = await session.execute(text(sql), {"job_id": job_id})
                for row in res.all():
                    raw_uid = row[0]
                    if raw_uid is None:
                        continue
                    tracked_users.add(
                        raw_uid if isinstance(raw_uid, UUID) else UUID(str(raw_uid))
                    )
        except Exception as exc:
            logger.debug("alerts.tracked_query_skipped err=%s", exc)

    created = 0
    for uid in tracked_users:
        entry = await record_tracked_posting_closed(
            session,
            uid,
            posting_id=job_id,
            role_title=role_title,
            company_title=company_title,
            now=now,
        )
        if entry is not None:
            created += 1
    return created


async def run_tracked_closed_alerts(
    session: AsyncSession,
    *,
    now: datetime | None = None,
) -> int:
    """Periodic worker task: notify opted-in users when tracked postings are archived.

    Runs on the worker's privileged ``get_maintenance_session`` (BYPASSRLS) so
    tenant-isolated tables (``job_scores``, ``user_job_actions``,
    ``user_alert_preferences``, ``user_alert_entries``) are readable across
    opted-in users. Skips any posting the user has already been notified about
    (even if marked done) so closed postings never re-alert repeatedly.
    """
    ts = _ensure_utc(now) or datetime.now(UTC)
    opted_in_rows = (
        await session.execute(
            select(AlertPreferences.user_id).where(
                AlertPreferences.enabled.is_(True),
                AlertPreferences.topic_tracked_closed.is_(True),
            )
        )
    ).scalars().all()
    if not opted_in_rows:
        return 0
    opted_in_set = set(opted_in_rows)

    closed_pairs: dict[tuple[UUID, int], tuple[str, str]] = {}
    for sql in (
        "SELECT js.user_id, jl.id, jl.role_title, jl.company_title "
        "FROM job_listings jl "
        "JOIN job_scores js ON js.job_id = jl.id "
        "WHERE jl.is_archived = TRUE "
        "AND js.user_action IN ('next', 'applied', 'interview', 'offer')",
        "SELECT uja.user_id, jl.id, jl.role_title, jl.company_title "
        "FROM job_listings jl "
        "JOIN user_job_actions uja ON uja.job_id = jl.id "
        "WHERE jl.is_archived = TRUE "
        "AND uja.action IN ('next', 'applied', 'interview', 'offer')",
    ):
        try:
            async with session.begin_nested():
                res = await session.execute(text(sql))
                for raw_uid, raw_job_id, role_title, company_title in res.all():
                    if raw_uid is None or raw_job_id is None:
                        continue
                    uid = raw_uid if isinstance(raw_uid, UUID) else UUID(str(raw_uid))
                    if uid not in opted_in_set:
                        continue
                    key = (uid, int(raw_job_id))
                    closed_pairs.setdefault(
                        key,
                        (
                            str(role_title or "Tracked role"),
                            str(company_title or "Company"),
                        ),
                    )
        except Exception as exc:
            logger.debug("alerts.tracked_closed_sweep_query_skipped err=%s", exc)

    if not closed_pairs:
        return 0

    created = 0
    for (uid, job_id), (role_title, company_title) in closed_pairs.items():
        dedup_key = f"tracked_closed:{job_id}"
        already_notified = (
            await session.execute(
                select(AlertEntry.id).where(
                    AlertEntry.user_id == uid,
                    AlertEntry.dedup_key == dedup_key,
                )
            )
        ).first()
        if already_notified is not None:
            continue
        entry = await record_tracked_posting_closed(
            session,
            uid,
            posting_id=job_id,
            role_title=role_title,
            company_title=company_title,
            now=ts,
        )
        if entry is not None:
            created += 1
    return created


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
