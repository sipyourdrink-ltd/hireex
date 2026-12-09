"""Discovery run state, transactional leases, usage, and append-only events.

Revision ID: 0009_discovery
Revises: 0008_scoring
Create Date: 2026-12-08

``discovery_runs`` holds one bounded unit of discovery work per user. A partial
unique index permits at most one open run per user (``queued``, ``active`` or
``paused``) so concurrent starts converge on one row. The row carries the
declared limits, the observed network/token counters, accumulated active
seconds, and the lease that an orphan reclamation can expire.

``run_events`` is append-only: each accepted change takes the next per-run
sequence under the run row lock. The application role may select and insert,
never update or delete, and a trigger refuses mutation even for the owner.

Both tables enable and force row-level security; each policy compares
``user_id`` with the transaction-local ``app.current_user_id`` setting. The run
and event rows are linked by ``(id, user_id)`` as well as by plain id, so an
event cannot be attached to another user's run.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0009_discovery"
down_revision: str | None = "0008_scoring"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "hireex_app"
CURRENT_USER = "NULLIF(current_setting('app.current_user_id', true), '')::uuid"
STATUSES = (
    "'queued', 'active', 'paused', 'completed', "
    "'stopped_by_user', 'limit_reached', 'failed'"
)
ACTORS = "'user', 'system', 'limit'"
EVENT_KINDS = (
    "'created', 'transitioned', 'heartbeat', 'usage', 'limit_reached', 'reclaimed'"
)
SEVERITIES = "'info', 'warning', 'error'"
OPEN_STATUSES = "'queued', 'active', 'paused'"
MAX_WALL_SECONDS = 7 * 24 * 60 * 60
MAX_NETWORK_CALLS = 1_000_000
MAX_TOKENS = 100_000_000
MAX_REASON = 500


def upgrade() -> None:
    op.create_table(
        "discovery_runs",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "status",
            sa.String(length=20),
            server_default=sa.text("'queued'"),
            nullable=False,
        ),
        sa.Column("stop_actor", sa.String(length=16), nullable=True),
        sa.Column("stop_reason", sa.String(length=MAX_REASON), nullable=True),
        sa.Column(
            "max_wall_seconds",
            sa.Integer(),
            server_default=sa.text("3600"),
            nullable=False,
        ),
        sa.Column(
            "max_network_calls",
            sa.Integer(),
            server_default=sa.text("500"),
            nullable=False,
        ),
        sa.Column(
            "max_tokens",
            sa.Integer(),
            server_default=sa.text("200000"),
            nullable=False,
        ),
        sa.Column(
            "network_calls",
            sa.Integer(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "tokens_used",
            sa.Integer(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "active_seconds",
            sa.Integer(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("activated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("paused_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("stopped_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(f"status IN ({STATUSES})", name="discovery_runs_status_check"),
        sa.CheckConstraint(
            f"stop_actor IS NULL OR stop_actor IN ({ACTORS})",
            name="discovery_runs_stop_actor_check",
        ),
        sa.CheckConstraint(
            f"stop_reason IS NULL OR char_length(stop_reason) <= {MAX_REASON}",
            name="discovery_runs_stop_reason_check",
        ),
        sa.CheckConstraint(
            f"max_wall_seconds BETWEEN 1 AND {MAX_WALL_SECONDS}",
            name="discovery_runs_max_wall_seconds_check",
        ),
        sa.CheckConstraint(
            f"max_network_calls BETWEEN 0 AND {MAX_NETWORK_CALLS}",
            name="discovery_runs_max_network_calls_check",
        ),
        sa.CheckConstraint(
            f"max_tokens BETWEEN 0 AND {MAX_TOKENS}",
            name="discovery_runs_max_tokens_check",
        ),
        sa.CheckConstraint("network_calls >= 0", name="discovery_runs_network_calls_check"),
        sa.CheckConstraint("tokens_used >= 0", name="discovery_runs_tokens_used_check"),
        sa.CheckConstraint("active_seconds >= 0", name="discovery_runs_active_seconds_check"),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="discovery_runs_user_id_fkey",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="discovery_runs_pkey"),
        sa.UniqueConstraint("id", "user_id", name="discovery_runs_id_user_id_key"),
    )
    op.create_index(
        "discovery_runs_one_open_per_user",
        "discovery_runs",
        ["user_id"],
        unique=True,
        postgresql_where=sa.text(f"status IN ({OPEN_STATUSES})"),
    )
    op.create_index(
        "discovery_runs_user_created_idx",
        "discovery_runs",
        ["user_id", "created_at"],
    )

    op.create_table(
        "run_events",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("run_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(length=20), nullable=False),
        sa.Column("severity", sa.String(length=10), nullable=False),
        sa.Column("from_status", sa.String(length=20), nullable=True),
        sa.Column("to_status", sa.String(length=20), nullable=True),
        sa.Column("actor", sa.String(length=16), nullable=True),
        sa.Column("message", sa.String(length=500), nullable=True),
        sa.Column(
            "details",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("sequence >= 1", name="run_events_sequence_check"),
        sa.CheckConstraint(f"kind IN ({EVENT_KINDS})", name="run_events_kind_check"),
        sa.CheckConstraint(f"severity IN ({SEVERITIES})", name="run_events_severity_check"),
        sa.CheckConstraint(
            f"actor IS NULL OR actor IN ({ACTORS})", name="run_events_actor_check"
        ),
        sa.CheckConstraint(
            f"from_status IS NULL OR from_status IN ({STATUSES})",
            name="run_events_from_status_check",
        ),
        sa.CheckConstraint(
            f"to_status IS NULL OR to_status IN ({STATUSES})",
            name="run_events_to_status_check",
        ),
        sa.CheckConstraint(
            "message IS NULL OR char_length(message) <= 500",
            name="run_events_message_check",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="run_events_user_id_fkey",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["run_id", "user_id"],
            ["discovery_runs.id", "discovery_runs.user_id"],
            name="run_events_run_id_user_id_fkey",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="run_events_pkey"),
        sa.UniqueConstraint("run_id", "sequence", name="run_events_run_sequence_key"),
    )
    op.create_index(
        "run_events_user_run_sequence_idx",
        "run_events",
        ["user_id", "run_id", "sequence"],
    )

    op.execute(
        """
        CREATE FUNCTION public.touch_discovery_run_updated_at() RETURNS trigger
        LANGUAGE plpgsql
        AS $function$
        BEGIN
            NEW.updated_at = now();
            RETURN NEW;
        END;
        $function$
        """
    )
    op.execute(
        """
        CREATE TRIGGER discovery_runs_touch_updated_at
        BEFORE UPDATE ON discovery_runs
        FOR EACH ROW EXECUTE FUNCTION public.touch_discovery_run_updated_at()
        """
    )
    op.execute(
        """
        CREATE FUNCTION public.run_events_forbid_mutation() RETURNS trigger
        LANGUAGE plpgsql
        AS $function$
        BEGIN
            RAISE EXCEPTION 'run_events is append-only' USING ERRCODE = '42501';
        END;
        $function$
        """
    )
    op.execute(
        """
        CREATE TRIGGER run_events_append_only
        BEFORE UPDATE OR DELETE ON run_events
        FOR EACH ROW EXECUTE FUNCTION public.run_events_forbid_mutation()
        """
    )

    for table in ("discovery_runs", "run_events"):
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

    op.execute(f"GRANT SELECT, INSERT, UPDATE ON discovery_runs TO {APP_ROLE}")
    op.execute(f"GRANT SELECT, INSERT ON run_events TO {APP_ROLE}")
    op.execute(f"GRANT USAGE ON SEQUENCE run_events_id_seq TO {APP_ROLE}")


def downgrade() -> None:
    op.execute("DROP POLICY IF EXISTS run_events_self ON run_events")
    op.execute("DROP POLICY IF EXISTS discovery_runs_self ON discovery_runs")
    op.execute("DROP TRIGGER IF EXISTS run_events_append_only ON run_events")
    op.execute("DROP FUNCTION IF EXISTS public.run_events_forbid_mutation()")
    op.execute("DROP TRIGGER IF EXISTS discovery_runs_touch_updated_at ON discovery_runs")
    op.execute("DROP FUNCTION IF EXISTS public.touch_discovery_run_updated_at()")
    op.drop_index("run_events_user_run_sequence_idx", table_name="run_events")
    op.drop_table("run_events")
    op.drop_index("discovery_runs_user_created_idx", table_name="discovery_runs")
    op.drop_index("discovery_runs_one_open_per_user", table_name="discovery_runs")
    op.drop_table("discovery_runs")
