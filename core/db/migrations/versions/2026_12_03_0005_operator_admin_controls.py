"""Add operator and admin console tables and admin_collect trigger kind.

Revision ID: 2026_12_03_0005
Revises:    2026_12_03_0004
Create Date: 2026-12-03
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "2026_12_03_0005"
down_revision: str | None = "2026_12_03_0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "operator_model_config",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "provider",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'local'"),
        ),
        sa.Column(
            "base_url",
            sa.String(length=500),
            nullable=False,
            server_default=sa.text("''"),
        ),
        sa.Column(
            "model",
            sa.String(length=200),
            nullable=False,
            server_default=sa.text("''"),
        ),
        sa.Column("api_key", sa.Text(), nullable=True),
        sa.Column("last_checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_check_ok", sa.Boolean(), nullable=True),
        sa.Column("last_check_latency_ms", sa.Integer(), nullable=True),
        sa.Column("last_check_reply", sa.String(length=500), nullable=True),
        sa.Column("last_check_message", sa.String(length=500), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint(
            "provider IN ('local', 'openai_compatible')",
            name="ck_operator_model_config_provider",
        ),
    )

    op.create_table(
        "background_job_controls",
        sa.Column("task_id", sa.String(length=64), primary_key=True),
        sa.Column(
            "enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("TRUE"),
        ),
        sa.Column("running_since", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )

    op.create_table(
        "operator_invites",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("email", sa.String(length=320), nullable=False),
        sa.Column("token", sa.String(length=128), nullable=False, unique=True),
        sa.Column(
            "status",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'pending'"),
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "sent_via_email",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("FALSE"),
        ),
        sa.Column("created_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("withdrawn_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('pending', 'accepted', 'withdrawn', 'expired')",
            name="ck_operator_invites_status",
        ),
    )
    op.create_index("idx_operator_invites_email", "operator_invites", ["email"])
    op.create_index(
        "idx_operator_invites_status",
        "operator_invites",
        ["status", "expires_at"],
    )

    op.create_table(
        "user_admin_states",
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("deactivated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("pending_delete_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("delete_after_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("delete_undo_seconds", sa.Integer(), nullable=True),
        sa.Column(
            "paused_schedule_was_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("FALSE"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )
    op.create_index(
        "idx_user_admin_states_delete_after",
        "user_admin_states",
        ["delete_after_at"],
    )

    op.create_table(
        "discovery_control_state",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "paused",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("FALSE"),
        ),
        sa.Column("paused_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("paused_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("pause_reason", sa.String(length=300), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )

    op.create_table(
        "discovery_source_failures",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "attempt_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("discovery_attempts.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("source_name", sa.String(length=64), nullable=False),
        sa.Column("source_label", sa.String(length=128), nullable=False),
        sa.Column("error_category", sa.String(length=64), nullable=False),
        sa.Column("message", sa.String(length=300), nullable=False),
        sa.Column(
            "occurred_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )
    op.create_index(
        "idx_discovery_source_failures_source_time",
        "discovery_source_failures",
        ["source_name", sa.text("occurred_at DESC")],
    )
    op.create_index(
        "idx_discovery_source_failures_user_time",
        "discovery_source_failures",
        ["user_id", sa.text("occurred_at DESC")],
    )

    # Allow admin_collect trigger kind on discovery_attempts.
    op.execute(
        "ALTER TABLE discovery_attempts "
        "DROP CONSTRAINT IF EXISTS ck_discovery_attempts_trigger"
    )
    op.execute(
        "ALTER TABLE discovery_attempts "
        "ADD CONSTRAINT ck_discovery_attempts_trigger "
        "CHECK (trigger_kind IN ('manual', 'scheduled', 'triage_refresh', 'admin_collect'))"
    )

    # Admin-only RLS on operator tables.
    for table in (
        "operator_model_config",
        "background_job_controls",
        "operator_invites",
        "user_admin_states",
        "discovery_control_state",
        "discovery_source_failures",
    ):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"""
            CREATE POLICY {table}_admin_only ON {table}
              FOR ALL
              USING (
                current_setting('app.current_user_is_admin', true) = 'true'
              )
              WITH CHECK (
                current_setting('app.current_user_is_admin', true) = 'true'
              )
            """
        )


def downgrade() -> None:
    for table in (
        "discovery_source_failures",
        "discovery_control_state",
        "user_admin_states",
        "operator_invites",
        "background_job_controls",
        "operator_model_config",
    ):
        op.execute(f"DROP POLICY IF EXISTS {table}_admin_only ON {table}")

    op.execute(
        "ALTER TABLE discovery_attempts "
        "DROP CONSTRAINT IF EXISTS ck_discovery_attempts_trigger"
    )
    op.execute(
        "ALTER TABLE discovery_attempts "
        "ADD CONSTRAINT ck_discovery_attempts_trigger "
        "CHECK (trigger_kind IN ('manual', 'scheduled', 'triage_refresh'))"
    )

    op.drop_index(
        "idx_discovery_source_failures_user_time",
        table_name="discovery_source_failures",
    )
    op.drop_index(
        "idx_discovery_source_failures_source_time",
        table_name="discovery_source_failures",
    )
    op.drop_table("discovery_source_failures")
    op.drop_table("discovery_control_state")
    op.drop_index("idx_user_admin_states_delete_after", table_name="user_admin_states")
    op.drop_table("user_admin_states")
    op.drop_index("idx_operator_invites_status", table_name="operator_invites")
    op.drop_index("idx_operator_invites_email", table_name="operator_invites")
    op.drop_table("operator_invites")
    op.drop_table("background_job_controls")
    op.drop_table("operator_model_config")
