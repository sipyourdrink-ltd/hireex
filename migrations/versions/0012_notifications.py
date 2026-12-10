"""Notifications, opt-in preferences, quiet hours, and delivery records.

Revision ID: 0012_notifications
Revises: 0010_scoring_hash
Create Date: 2026-12-08

``notification_preferences`` holds the opt-in surface owned by one user. Every
topic starts with both channels off and no email address, so an account that
never opted in receives nothing. Quiet hours are two minute offsets plus an IANA
timezone; they are stored here rather than in ``user_settings`` because they are
the notification module's own truth.

``notifications`` stores what was actually decided at creation time:
``delivery_state`` (delivered in-app, deferred until quiet hours end, or not
requested) and ``email_state`` (not requested, unavailable, pending, sent,
failed, or suppressed by quiet hours). A reader never guesses delivery.

Both tables enable and force row-level security; policies compare ``user_id``
with the transaction-local ``app.current_user_id`` setting. The partial unique
index on ``(user_id, dedup_key)`` keeps one open notification per event while
still allowing a fresh one after the previous one is dismissed.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0012_notifications"
down_revision: str | None = "0011_agent_data"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "hireex_app"
CURRENT_USER = "NULLIF(current_setting('app.current_user_id', true), '')::uuid"


def upgrade() -> None:
    op.create_table(
        "notification_preferences",
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "topics",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("quiet_hours_start_minute", sa.Integer(), nullable=True),
        sa.Column("quiet_hours_end_minute", sa.Integer(), nullable=True),
        sa.Column(
            "quiet_hours_timezone",
            sa.String(length=64),
            server_default=sa.text("'UTC'"),
            nullable=False,
        ),
        sa.Column(
            "digest_frequency",
            sa.String(length=8),
            server_default=sa.text("'off'"),
            nullable=False,
        ),
        sa.Column("email_address", sa.String(length=320), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "(quiet_hours_start_minute IS NULL) = (quiet_hours_end_minute IS NULL)",
            name="notification_preferences_quiet_pair_check",
        ),
        sa.CheckConstraint(
            "quiet_hours_start_minute IS NULL OR "
            "quiet_hours_start_minute BETWEEN 0 AND 1439",
            name="notification_preferences_quiet_start_check",
        ),
        sa.CheckConstraint(
            "quiet_hours_end_minute IS NULL OR quiet_hours_end_minute BETWEEN 0 AND 1439",
            name="notification_preferences_quiet_end_check",
        ),
        sa.CheckConstraint(
            "quiet_hours_start_minute IS NULL OR quiet_hours_start_minute "
            "<> quiet_hours_end_minute",
            name="notification_preferences_quiet_distinct_check",
        ),
        sa.CheckConstraint(
            "char_length(quiet_hours_timezone) BETWEEN 1 AND 64",
            name="notification_preferences_timezone_length_check",
        ),
        sa.CheckConstraint(
            "digest_frequency IN ('off', 'daily', 'weekly')",
            name="notification_preferences_digest_check",
        ),
        sa.CheckConstraint(
            "email_address IS NULL OR char_length(email_address) BETWEEN 3 AND 320",
            name="notification_preferences_email_length_check",
        ),
        sa.CheckConstraint(
            "jsonb_typeof(topics) = 'object'",
            name="notification_preferences_topics_object_check",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="notification_preferences_user_id_fkey",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("user_id", name="notification_preferences_pkey"),
    )

    op.create_table(
        "notifications",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("topic", sa.String(length=16), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("body", sa.Text(), server_default=sa.text("''"), nullable=False),
        sa.Column("link", sa.Text(), nullable=True),
        sa.Column("dedup_key", sa.String(length=300), nullable=True),
        sa.Column(
            "in_app", sa.Boolean(), server_default=sa.text("false"), nullable=False
        ),
        sa.Column("delivery_state", sa.String(length=24), nullable=False),
        sa.Column("deliver_after", sa.DateTime(timezone=True), nullable=False),
        sa.Column("email_state", sa.String(length=24), nullable=False),
        sa.Column("email_after", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("read_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("dismissed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "topic IN ('good_match', 'alerts', 'digest')",
            name="notifications_topic_check",
        ),
        sa.CheckConstraint(
            "char_length(title) BETWEEN 1 AND 200",
            name="notifications_title_length_check",
        ),
        sa.CheckConstraint(
            "char_length(body) <= 4000",
            name="notifications_body_length_check",
        ),
        sa.CheckConstraint(
            "link IS NULL OR char_length(link) <= 2048",
            name="notifications_link_length_check",
        ),
        sa.CheckConstraint(
            "dedup_key IS NULL OR char_length(dedup_key) <= 300",
            name="notifications_dedup_key_length_check",
        ),
        sa.CheckConstraint(
            "delivery_state IN "
            "('not_requested', 'delivered', 'deferred_quiet_hours')",
            name="notifications_delivery_state_check",
        ),
        sa.CheckConstraint(
            "email_state IN "
            "('not_requested', 'unavailable', 'pending', 'sent', 'failed', "
            "'suppressed_quiet_hours')",
            name="notifications_email_state_check",
        ),
        sa.CheckConstraint(
            "(email_state IN ('not_requested', 'unavailable', 'pending', 'sent', 'failed') "
            "AND email_after IS NULL) OR "
            "(email_state = 'suppressed_quiet_hours' AND email_after IS NOT NULL)",
            name="notifications_email_after_check",
        ),
        sa.CheckConstraint(
            "deliver_after IS NOT NULL",
            name="notifications_deliver_after_check",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="notifications_user_id_fkey",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="notifications_pkey"),
    )
    op.create_index(
        "notifications_user_created_idx",
        "notifications",
        ["user_id", "created_at"],
    )
    op.create_index(
        "notifications_open_dedup_key",
        "notifications",
        ["user_id", "dedup_key"],
        unique=True,
        postgresql_where=sa.text("dedup_key IS NOT NULL AND dismissed_at IS NULL"),
    )

    for table in ("notification_preferences", "notifications"):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"""
            CREATE POLICY {table}_self ON {table}
            FOR ALL
            USING (user_id = {CURRENT_USER})
            WITH CHECK (user_id = {CURRENT_USER})
            """
        )

    op.execute(
        f"GRANT SELECT, INSERT, UPDATE ON notification_preferences TO {APP_ROLE}"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON notifications TO {APP_ROLE}")


def downgrade() -> None:
    op.execute("DROP POLICY IF EXISTS notifications_self ON notifications")
    op.execute(
        "DROP POLICY IF EXISTS notification_preferences_self ON notification_preferences"
    )
    op.drop_index("notifications_open_dedup_key", table_name="notifications")
    op.drop_index("notifications_user_created_idx", table_name="notifications")
    op.drop_table("notifications")
    op.drop_table("notification_preferences")
