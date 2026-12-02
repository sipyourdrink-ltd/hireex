"""SQLModel tables and enums for calm, opt-in notifications."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from uuid import UUID, uuid4

import sqlalchemy as sa
from sqlalchemy import CheckConstraint, Index, text
from sqlmodel import Column, Field, SQLModel


class AlertKind(StrEnum):
    """Independent notification topics a person can turn on or off."""

    GOOD_POSTINGS_SUMMARY = "good_postings_summary"
    DISCOVERY_ISSUE = "discovery_issue"
    TRACKED_CLOSED = "tracked_closed"


class EmailFrequency(StrEnum):
    """How often an optional e-mail summary may be sent."""

    NEVER = "never"
    DAILY = "daily"
    WEEKLY = "weekly"


class AlertPreferences(SQLModel, table=True):
    """Per-user notification preferences. Silence (enabled=False) is the default."""

    __tablename__ = "user_alert_preferences"
    __table_args__ = (
        CheckConstraint(
            "email_frequency IN ('never', 'daily', 'weekly')",
            name="ck_user_alert_prefs_email_freq",
        ),
        CheckConstraint(
            "quiet_start_hour >= 0 AND quiet_start_hour <= 23",
            name="ck_user_alert_prefs_quiet_start",
        ),
        CheckConstraint(
            "quiet_end_hour >= 0 AND quiet_end_hour <= 23",
            name="ck_user_alert_prefs_quiet_end",
        ),
    )

    user_id: UUID = Field(
        sa_column=Column(
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            primary_key=True,
        ),
    )
    enabled: bool = Field(default=False, nullable=False)
    topic_good_postings: bool = Field(default=True, nullable=False)
    topic_discovery_issue: bool = Field(default=True, nullable=False)
    topic_tracked_closed: bool = Field(default=True, nullable=False)
    email_frequency: str = Field(
        default=EmailFrequency.NEVER.value,
        sa_column=Column(sa.String(16), nullable=False),
    )
    quiet_start_hour: int = Field(default=22, nullable=False)
    quiet_end_hour: int = Field(default=8, nullable=False)
    timezone: str = Field(
        default="UTC",
        sa_column=Column(sa.String(64), nullable=False),
    )
    last_email_summary_at: datetime | None = Field(
        default=None,
        sa_column=Column(sa.DateTime(timezone=True), nullable=True),
    )
    updated_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_column=Column(sa.DateTime(timezone=True), nullable=False),
    )


class AlertEntry(SQLModel, table=True):
    """Single in-app notification item for one user."""

    __tablename__ = "user_alert_entries"
    __table_args__ = (
        Index(
            "idx_user_alert_entries_user_created",
            "user_id",
            sa.desc("created_at"),
            sa.desc("id"),
        ),
        Index(
            "idx_user_alert_entries_user_dedup",
            "user_id",
            "dedup_key",
            unique=True,
            postgresql_where=text("dedup_key IS NOT NULL AND done_at IS NULL"),
            sqlite_where=text("dedup_key IS NOT NULL AND done_at IS NULL"),
        ),
        CheckConstraint(
            "kind IN ('good_postings_summary', 'discovery_issue', 'tracked_closed')",
            name="ck_user_alert_entries_kind",
        ),
    )

    id: UUID = Field(
        default_factory=uuid4,
        sa_column=Column(sa.Uuid(), primary_key=True),
    )
    user_id: UUID = Field(
        sa_column=Column(
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
    )
    kind: str = Field(sa_column=Column(sa.String(32), nullable=False))
    dedup_key: str | None = Field(
        default=None,
        sa_column=Column(sa.String(160), nullable=True),
    )
    title: str = Field(sa_column=Column(sa.String(240), nullable=False))
    body: str = Field(sa_column=Column(sa.Text(), nullable=False))
    target_path: str = Field(
        default="/",
        sa_column=Column(sa.String(256), nullable=False),
    )
    done_at: datetime | None = Field(
        default=None,
        sa_column=Column(sa.DateTime(timezone=True), nullable=True),
    )
    emailed_at: datetime | None = Field(
        default=None,
        sa_column=Column(sa.DateTime(timezone=True), nullable=True),
    )
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_column=Column(sa.DateTime(timezone=True), nullable=False),
    )


class MailDeliveryAttempt(SQLModel, table=True):
    """Audit row recording the latest operator outgoing-mail attempt."""

    __tablename__ = "mail_delivery_attempts"
    __table_args__ = (
        Index(
            "idx_mail_delivery_attempts_attempted_at",
            sa.desc("attempted_at"),
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    user_id: UUID | None = Field(
        default=None,
        sa_column=Column(
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=True,
        ),
    )
    ok: bool = Field(nullable=False)
    summary_message: str = Field(sa_column=Column(sa.String(500), nullable=False))
    attempted_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_column=Column(sa.DateTime(timezone=True), nullable=False),
    )
