"""Create user_alert_preferences, user_alert_entries, and mail_delivery_attempts tables.

Revision ID: 2026_12_03_0002
Revises:    2026_12_03_0001
Create Date: 2026-12-03
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "2026_12_03_0002"
down_revision: str | None = "2026_12_03_0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "user_alert_preferences",
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("FALSE"),
        ),
        sa.Column(
            "topic_good_postings",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("TRUE"),
        ),
        sa.Column(
            "topic_discovery_issue",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("TRUE"),
        ),
        sa.Column(
            "topic_tracked_closed",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("TRUE"),
        ),
        sa.Column(
            "email_frequency",
            sa.String(length=16),
            nullable=False,
            server_default=sa.text("'never'"),
        ),
        sa.Column(
            "quiet_start_hour",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("22"),
        ),
        sa.Column(
            "quiet_end_hour",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("8"),
        ),
        sa.Column(
            "timezone",
            sa.String(length=64),
            nullable=False,
            server_default=sa.text("'UTC'"),
        ),
        sa.Column("last_email_summary_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.CheckConstraint(
            "email_frequency IN ('never', 'daily', 'weekly')",
            name="ck_user_alert_prefs_email_freq",
        ),
        sa.CheckConstraint(
            "quiet_start_hour >= 0 AND quiet_start_hour <= 23",
            name="ck_user_alert_prefs_quiet_start",
        ),
        sa.CheckConstraint(
            "quiet_end_hour >= 0 AND quiet_end_hour <= 23",
            name="ck_user_alert_prefs_quiet_end",
        ),
    )

    op.create_table(
        "user_alert_entries",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("dedup_key", sa.String(length=160), nullable=True),
        sa.Column("title", sa.String(length=240), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column(
            "target_path",
            sa.String(length=256),
            nullable=False,
            server_default=sa.text("'/'"),
        ),
        sa.Column("done_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("emailed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.CheckConstraint(
            "kind IN ('good_postings_summary', 'discovery_issue', 'tracked_closed')",
            name="ck_user_alert_entries_kind",
        ),
    )
    op.create_index(
        "idx_user_alert_entries_user_created",
        "user_alert_entries",
        ["user_id", sa.text("created_at DESC"), sa.text("id DESC")],
    )
    op.create_index(
        "idx_user_alert_entries_user_dedup",
        "user_alert_entries",
        ["user_id", "dedup_key"],
        unique=True,
        postgresql_where=sa.text("dedup_key IS NOT NULL AND done_at IS NULL"),
    )

    op.create_table(
        "mail_delivery_attempts",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column("ok", sa.Boolean(), nullable=False),
        sa.Column("summary_message", sa.String(length=500), nullable=False),
        sa.Column(
            "attempted_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
    )
    op.create_index(
        "idx_mail_delivery_attempts_attempted_at",
        "mail_delivery_attempts",
        [sa.text("attempted_at DESC")],
    )

    for table in ("user_alert_preferences", "user_alert_entries"):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"""
            CREATE POLICY {table}_tenant_select ON {table}
              FOR SELECT
              USING (
                current_setting('app.current_user_is_admin', true) = 'true'
                OR user_id::text = current_setting('app.current_user_id', true)
              )
            """
        )
        op.execute(
            f"""
            CREATE POLICY {table}_tenant_modify ON {table}
              FOR ALL
              USING (
                current_setting('app.current_user_is_admin', true) = 'true'
                OR user_id::text = current_setting('app.current_user_id', true)
              )
              WITH CHECK (
                current_setting('app.current_user_is_admin', true) = 'true'
                OR user_id::text = current_setting('app.current_user_id', true)
              )
            """
        )


def downgrade() -> None:
    for table in ("user_alert_entries", "user_alert_preferences"):
        op.execute(f"DROP POLICY IF EXISTS {table}_tenant_modify ON {table}")
        op.execute(f"DROP POLICY IF EXISTS {table}_tenant_select ON {table}")
    op.drop_index(
        "idx_mail_delivery_attempts_attempted_at",
        table_name="mail_delivery_attempts",
    )
    op.drop_table("mail_delivery_attempts")
    op.drop_index("idx_user_alert_entries_user_dedup", table_name="user_alert_entries")
    op.drop_index("idx_user_alert_entries_user_created", table_name="user_alert_entries")
    op.drop_table("user_alert_entries")
    op.drop_table("user_alert_preferences")
