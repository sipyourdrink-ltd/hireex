"""Per-user notifications, quiet hours, and delivery records.

``notification_preferences`` is the opt-in surface: every topic starts with
both channels off and no email address, so a fresh account receives nothing.
``notifications`` is the durable record of what the product decided to deliver.
Its delivery and email state are written at creation time, never inferred by a
reader, so a reader can tell a delivered in-app notice from one that is waiting
for quiet hours to end and from an email that was never possible because no
sender/recipient is configured.

Both tables enable and force row-level security; visibility and writes are
limited to the identity stamped on the transaction.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.tables.base import Base

TOPICS: tuple[str, ...] = ("good_match", "alerts", "digest")
DIGEST_FREQUENCIES: tuple[str, ...] = ("off", "daily", "weekly")
DELIVERY_STATES: tuple[str, ...] = ("not_requested", "delivered", "deferred_quiet_hours")
EMAIL_STATES: tuple[str, ...] = (
    "not_requested",
    "unavailable",
    "pending",
    "sent",
    "failed",
    "suppressed_quiet_hours",
)


class NotificationPreferencesRow(Base):
    __tablename__ = "notification_preferences"
    __table_args__ = (
        CheckConstraint(
            "(quiet_hours_start_minute IS NULL) = (quiet_hours_end_minute IS NULL)",
            name="notification_preferences_quiet_pair_check",
        ),
        CheckConstraint(
            "quiet_hours_start_minute IS NULL OR "
            "quiet_hours_start_minute BETWEEN 0 AND 1439",
            name="notification_preferences_quiet_start_check",
        ),
        CheckConstraint(
            "quiet_hours_end_minute IS NULL OR quiet_hours_end_minute BETWEEN 0 AND 1439",
            name="notification_preferences_quiet_end_check",
        ),
        CheckConstraint(
            "quiet_hours_start_minute IS NULL OR quiet_hours_start_minute "
            "<> quiet_hours_end_minute",
            name="notification_preferences_quiet_distinct_check",
        ),
        CheckConstraint(
            "char_length(quiet_hours_timezone) BETWEEN 1 AND 64",
            name="notification_preferences_timezone_length_check",
        ),
        CheckConstraint(
            "digest_frequency IN ('off', 'daily', 'weekly')",
            name="notification_preferences_digest_check",
        ),
        CheckConstraint(
            "email_address IS NULL OR char_length(email_address) BETWEEN 3 AND 320",
            name="notification_preferences_email_length_check",
        ),
        CheckConstraint(
            "jsonb_typeof(topics) = 'object'",
            name="notification_preferences_topics_object_check",
        ),
    )

    user_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        primary_key=True,
    )
    topics: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    quiet_hours_start_minute: Mapped[int | None] = mapped_column(Integer)
    quiet_hours_end_minute: Mapped[int | None] = mapped_column(Integer)
    quiet_hours_timezone: Mapped[str] = mapped_column(
        String(64), nullable=False, server_default=text("'UTC'")
    )
    digest_frequency: Mapped[str] = mapped_column(
        String(8), nullable=False, server_default=text("'off'")
    )
    email_address: Mapped[str | None] = mapped_column(String(320))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


class NotificationRow(Base):
    __tablename__ = "notifications"
    __table_args__ = (
        CheckConstraint(
            "topic IN ('good_match', 'alerts', 'digest')",
            name="notifications_topic_check",
        ),
        CheckConstraint(
            "char_length(title) BETWEEN 1 AND 200",
            name="notifications_title_length_check",
        ),
        CheckConstraint(
            "char_length(body) <= 4000",
            name="notifications_body_length_check",
        ),
        CheckConstraint(
            "link IS NULL OR char_length(link) <= 2048",
            name="notifications_link_length_check",
        ),
        CheckConstraint(
            "dedup_key IS NULL OR char_length(dedup_key) <= 300",
            name="notifications_dedup_key_length_check",
        ),
        CheckConstraint(
            "delivery_state IN "
            "('not_requested', 'delivered', 'deferred_quiet_hours')",
            name="notifications_delivery_state_check",
        ),
        CheckConstraint(
            "email_state IN "
            "('not_requested', 'unavailable', 'pending', 'sent', 'failed', "
            "'suppressed_quiet_hours')",
            name="notifications_email_state_check",
        ),
        CheckConstraint(
            "(email_state IN ('not_requested', 'unavailable', 'pending', 'sent', 'failed') "
            "AND email_after IS NULL) OR "
            "(email_state = 'suppressed_quiet_hours' AND email_after IS NOT NULL)",
            name="notifications_email_after_check",
        ),
        CheckConstraint(
            "deliver_after IS NOT NULL",
            name="notifications_deliver_after_check",
        ),
        Index("notifications_user_created_idx", "user_id", "created_at"),
        Index(
            "notifications_open_dedup_key",
            "user_id",
            "dedup_key",
            unique=True,
            postgresql_where=text("dedup_key IS NOT NULL AND dismissed_at IS NULL"),
        ),
    )

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    user_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    topic: Mapped[str] = mapped_column(String(16), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    link: Mapped[str | None] = mapped_column(Text)
    dedup_key: Mapped[str | None] = mapped_column(String(300))
    in_app: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    delivery_state: Mapped[str] = mapped_column(String(24), nullable=False)
    deliver_after: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    email_state: Mapped[str] = mapped_column(String(24), nullable=False)
    email_after: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    dismissed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
