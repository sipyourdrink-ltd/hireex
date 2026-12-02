"""Create discovery_schedules, discovery_attempts, and discovery_attempt_events tables.

Revision ID: 2026_12_03_0001
Revises:    2026_05_02_0002
Create Date: 2026-12-03

Adds persistent storage for discovery-agent scheduling, bounded attempts,
heartbeat/lease recovery, resource usage counters, time-ordered event logs,
and Postgres Row-Level Security policies.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "2026_12_03_0001"
down_revision: str | None = "2026_05_02_0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "discovery_schedules",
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
            "cadence_minutes",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("360"),
        ),
        sa.Column(
            "max_duration_seconds",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("300"),
        ),
        sa.Column(
            "max_network_requests",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("100"),
        ),
        sa.Column(
            "max_model_tokens",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("50000"),
        ),
        sa.Column("next_due_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.CheckConstraint(
            "cadence_minutes >= 15 AND cadence_minutes <= 10080",
            name="ck_discovery_schedules_cadence",
        ),
        sa.CheckConstraint(
            "max_duration_seconds >= 10 AND max_duration_seconds <= 14400",
            name="ck_discovery_schedules_duration",
        ),
        sa.CheckConstraint(
            "max_network_requests >= 1 AND max_network_requests <= 10000",
            name="ck_discovery_schedules_network",
        ),
        sa.CheckConstraint(
            "max_model_tokens >= 0 AND max_model_tokens <= 5000000",
            name="ck_discovery_schedules_tokens",
        ),
    )
    op.create_index(
        "idx_discovery_schedules_due",
        "discovery_schedules",
        ["enabled", "next_due_at"],
    )

    op.create_table(
        "discovery_attempts",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
        ),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "trigger_kind",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'manual'"),
        ),
        sa.Column(
            "phase",
            sa.String(length=32),
            nullable=False,
            server_default=sa.text("'queued'"),
        ),
        sa.Column("outcome_reason", sa.String(length=500), nullable=True),
        sa.Column("limit_hit", sa.String(length=16), nullable=True),
        sa.Column("stop_requested_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("stop_requested_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("stop_actor_role", sa.String(length=16), nullable=True),
        sa.Column(
            "queued_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "limit_duration_seconds",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("300"),
        ),
        sa.Column(
            "limit_network_requests",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("100"),
        ),
        sa.Column(
            "limit_model_tokens",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("50000"),
        ),
        sa.Column(
            "sources_checked",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "postings_found",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "postings_new",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "elapsed_seconds",
            sa.Float(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "network_requests_used",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "model_tokens_used",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.CheckConstraint(
            "phase IN ('queued', 'active', 'completed', 'stopped_by_user', 'limit_reached', 'failed')",
            name="ck_discovery_attempts_phase",
        ),
        sa.CheckConstraint(
            "trigger_kind IN ('manual', 'scheduled', 'triage_refresh')",
            name="ck_discovery_attempts_trigger",
        ),
        sa.CheckConstraint(
            "limit_hit IS NULL OR limit_hit IN ('time', 'network', 'tokens')",
            name="ck_discovery_attempts_limit_hit",
        ),
        sa.CheckConstraint(
            "stop_actor_role IS NULL OR stop_actor_role IN ('user', 'admin')",
            name="ck_discovery_attempts_stop_role",
        ),
    )
    op.create_index(
        "idx_discovery_attempts_user_queued",
        "discovery_attempts",
        ["user_id", sa.text("queued_at DESC"), sa.text("id DESC")],
    )
    op.create_index(
        "idx_discovery_attempts_user_phase_queued",
        "discovery_attempts",
        ["user_id", "phase", sa.text("queued_at DESC"), sa.text("id DESC")],
    )
    op.create_index(
        "idx_discovery_attempts_queued_global",
        "discovery_attempts",
        [sa.text("queued_at DESC"), sa.text("id DESC")],
    )
    op.create_index(
        "idx_discovery_attempts_phase_global",
        "discovery_attempts",
        ["phase", sa.text("queued_at DESC"), sa.text("id DESC")],
    )
    op.create_index(
        "idx_discovery_attempts_inflight_user",
        "discovery_attempts",
        ["user_id"],
        unique=True,
        postgresql_where=sa.text("phase IN ('queued', 'active')"),
    )
    op.create_index(
        "idx_discovery_attempts_active_lease",
        "discovery_attempts",
        ["lease_expires_at"],
        postgresql_where=sa.text("phase = 'active'"),
    )

    op.create_table(
        "discovery_attempt_events",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "attempt_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("discovery_attempts.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column(
            "occurred_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.Column(
            "severity",
            sa.String(length=16),
            nullable=False,
            server_default=sa.text("'info'"),
        ),
        sa.Column("message", sa.String(length=1000), nullable=False),
        sa.Column("details_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.UniqueConstraint(
            "attempt_id",
            "seq",
            name="uq_discovery_attempt_events_attempt_seq",
        ),
        sa.CheckConstraint(
            "severity IN ('info', 'warning', 'error')",
            name="ck_discovery_attempt_events_severity",
        ),
    )
    op.create_index(
        "idx_discovery_attempt_events_attempt_seq",
        "discovery_attempt_events",
        ["attempt_id", "seq"],
    )

    # Row-Level Security (second defence layer behind app-side user_id scoping).
    for table in ("discovery_schedules", "discovery_attempts"):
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

    op.execute("ALTER TABLE discovery_attempt_events ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE discovery_attempt_events FORCE ROW LEVEL SECURITY")
    op.execute(
        """
        CREATE POLICY discovery_attempt_events_tenant_select ON discovery_attempt_events
          FOR SELECT
          USING (
            current_setting('app.current_user_is_admin', true) = 'true'
            OR EXISTS (
              SELECT 1 FROM discovery_attempts da
              WHERE da.id = discovery_attempt_events.attempt_id
                AND da.user_id::text = current_setting('app.current_user_id', true)
            )
          )
        """
    )
    op.execute(
        """
        CREATE POLICY discovery_attempt_events_tenant_modify ON discovery_attempt_events
          FOR ALL
          USING (
            current_setting('app.current_user_is_admin', true) = 'true'
            OR EXISTS (
              SELECT 1 FROM discovery_attempts da
              WHERE da.id = discovery_attempt_events.attempt_id
                AND da.user_id::text = current_setting('app.current_user_id', true)
            )
          )
          WITH CHECK (
            current_setting('app.current_user_is_admin', true) = 'true'
            OR EXISTS (
              SELECT 1 FROM discovery_attempts da
              WHERE da.id = discovery_attempt_events.attempt_id
                AND da.user_id::text = current_setting('app.current_user_id', true)
            )
          )
        """
    )


def downgrade() -> None:
    op.execute("DROP POLICY IF EXISTS discovery_attempt_events_tenant_modify ON discovery_attempt_events")
    op.execute("DROP POLICY IF EXISTS discovery_attempt_events_tenant_select ON discovery_attempt_events")
    for table in ("discovery_attempts", "discovery_schedules"):
        op.execute(f"DROP POLICY IF EXISTS {table}_tenant_modify ON {table}")
        op.execute(f"DROP POLICY IF EXISTS {table}_tenant_select ON {table}")

    op.drop_index(
        "idx_discovery_attempt_events_attempt_seq",
        table_name="discovery_attempt_events",
    )
    op.drop_table("discovery_attempt_events")

    op.drop_index(
        "idx_discovery_attempts_active_lease",
        table_name="discovery_attempts",
    )
    op.drop_index(
        "idx_discovery_attempts_inflight_user",
        table_name="discovery_attempts",
    )
    op.drop_index(
        "idx_discovery_attempts_phase_global",
        table_name="discovery_attempts",
    )
    op.drop_index(
        "idx_discovery_attempts_queued_global",
        table_name="discovery_attempts",
    )
    op.drop_index(
        "idx_discovery_attempts_user_phase_queued",
        table_name="discovery_attempts",
    )
    op.drop_index(
        "idx_discovery_attempts_user_queued",
        table_name="discovery_attempts",
    )
    op.drop_table("discovery_attempts")

    op.drop_index("idx_discovery_schedules_due", table_name="discovery_schedules")
    op.drop_table("discovery_schedules")
