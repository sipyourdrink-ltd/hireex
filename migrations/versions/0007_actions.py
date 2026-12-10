"""Per-user note and reason on the job pivot, plus an append-only action audit.

Revision ID: 0007_actions
Revises: 0006_ingest
Create Date: 2026-12-08

``user_job_states`` gains the private note and the application reason. Both are
per-user columns on the existing pivot, so the 0005 row-level-security policy
already limits visibility and writes to the identity stamped on the transaction;
no canonical posting is touched. A trigger keeps ``updated_at`` truthful for
every writer, including direct SQL outside this service.

``user_job_events`` records one immutable event per accepted action, archive,
note, or reason change. It is readable and insertable only for the caller's own
rows and cannot be updated or deleted by the application role.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0007_actions"
down_revision: str | None = "0006_ingest"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "hireex_app"
CURRENT_USER = "NULLIF(current_setting('app.current_user_id', true), '')::uuid"
JOB_ACTIONS = "'open', 'saved', 'applied', 'interview', 'offer', 'rejected', 'skipped'"
MAX_REASON = 500
MAX_NOTE = 2000

TOUCH_FUNCTION = "public.touch_user_job_state_updated_at"


def upgrade() -> None:
    op.add_column("user_job_states", sa.Column("note", sa.Text(), nullable=True))
    op.add_column(
        "user_job_states", sa.Column("reason", sa.String(length=MAX_REASON), nullable=True)
    )
    op.create_check_constraint(
        "user_job_states_note_check",
        "user_job_states",
        f"note IS NULL OR char_length(note) <= {MAX_NOTE}",
    )
    op.create_check_constraint(
        "user_job_states_reason_check",
        "user_job_states",
        f"reason IS NULL OR char_length(reason) <= {MAX_REASON}",
    )

    op.create_table(
        "user_job_events",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("posting_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("previous_action", sa.String(length=16), nullable=False),
        sa.Column("action", sa.String(length=16), nullable=False),
        sa.Column("previous_archived", sa.Boolean(), nullable=False),
        sa.Column("archived", sa.Boolean(), nullable=False),
        sa.Column("reason", sa.String(length=MAX_REASON), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            f"action IN ({JOB_ACTIONS})", name="user_job_events_action_check"
        ),
        sa.CheckConstraint(
            f"previous_action IN ({JOB_ACTIONS})",
            name="user_job_events_previous_action_check",
        ),
        sa.CheckConstraint(
            f"reason IS NULL OR char_length(reason) <= {MAX_REASON}",
            name="user_job_events_reason_check",
        ),
        sa.CheckConstraint(
            f"note IS NULL OR char_length(note) <= {MAX_NOTE}",
            name="user_job_events_note_check",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="user_job_events_user_id_fkey",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["posting_id"],
            ["job_postings.id"],
            name="user_job_events_posting_id_fkey",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="user_job_events_pkey"),
    )
    op.create_index(
        "user_job_events_user_created_idx",
        "user_job_events",
        ["user_id", "created_at"],
    )
    op.create_index(
        "user_job_events_posting_idx", "user_job_events", ["posting_id"]
    )

    op.execute(
        f"""
        CREATE FUNCTION {TOUCH_FUNCTION}() RETURNS trigger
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
        CREATE TRIGGER user_job_states_touch_updated_at
        BEFORE UPDATE ON user_job_states
        FOR EACH ROW EXECUTE FUNCTION public.touch_user_job_state_updated_at()
        """
    )

    op.execute("ALTER TABLE user_job_events ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE user_job_events FORCE ROW LEVEL SECURITY")
    op.execute(
        f"""
        CREATE POLICY user_job_events_self ON user_job_events
        FOR ALL
        USING (user_id = {CURRENT_USER})
        WITH CHECK (user_id = {CURRENT_USER})
        """
    )

    op.execute(f"GRANT SELECT, INSERT ON user_job_events TO {APP_ROLE}")
    op.execute(f"GRANT USAGE ON SEQUENCE user_job_events_id_seq TO {APP_ROLE}")


def downgrade() -> None:
    op.execute("DROP POLICY IF EXISTS user_job_events_self ON user_job_events")
    op.drop_index("user_job_events_posting_idx", table_name="user_job_events")
    op.drop_index("user_job_events_user_created_idx", table_name="user_job_events")
    op.drop_table("user_job_events")

    op.execute("DROP TRIGGER IF EXISTS user_job_states_touch_updated_at ON user_job_states")
    op.execute(f"DROP FUNCTION IF EXISTS {TOUCH_FUNCTION}")

    op.drop_constraint("user_job_states_reason_check", "user_job_states", type_="check")
    op.drop_constraint("user_job_states_note_check", "user_job_states", type_="check")
    op.drop_column("user_job_states", "reason")
    op.drop_column("user_job_states", "note")
