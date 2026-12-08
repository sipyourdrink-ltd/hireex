"""Canonical shared job postings and per-user job action state.

Revision ID: 0005_jobs
Revises: 0004_profile_backup
Create Date: 2026-12-08

``job_postings`` is a shared corpus readable by every authenticated user and
writable only inside a transaction that stamps ``app.job_ingest = on``.
``user_job_states`` is the per-user pivot and is constrained by row-level
security to the identity stamped as ``app.current_user_id``.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0005_jobs"
down_revision: str | None = "0004_profile_backup"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CURRENT_USER = "NULLIF(current_setting('app.current_user_id', true), '')::uuid"
JOB_INGEST = "current_setting('app.job_ingest', true) = 'on'"
JOB_ACTIONS = "'open', 'saved', 'applied', 'interview', 'offer', 'rejected', 'skipped'"


def upgrade() -> None:
    op.create_table(
        "job_postings",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("dedup_key", sa.String(length=64), nullable=False),
        sa.Column("source", sa.String(length=64), nullable=False),
        sa.Column("source_job_id", sa.String(length=255), nullable=True),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("company", sa.Text(), nullable=False),
        sa.Column("location", sa.Text(), nullable=True),
        sa.Column("work_type", sa.String(length=16), nullable=False),
        sa.Column("salary_min", sa.Numeric(precision=12, scale=2), nullable=True),
        sa.Column("salary_max", sa.Numeric(precision=12, scale=2), nullable=True),
        sa.Column("salary_currency", sa.String(length=3), nullable=True),
        sa.Column("salary_period", sa.String(length=16), nullable=True),
        sa.Column(
            "keywords",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("attribution", sa.Text(), nullable=False),
        sa.Column("posted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("collected_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "work_type IN ('onsite', 'hybrid', 'remote')",
            name="job_postings_work_type_check",
        ),
        sa.CheckConstraint(
            "char_length(btrim(url)) > 0 AND url ~* '^https?://[^[:space:]]+$'",
            name="job_postings_url_check",
        ),
        sa.CheckConstraint(
            "char_length(regexp_replace(description, '[[:space:]]', '', 'g')) >= 10",
            name="job_postings_description_check",
        ),
        sa.CheckConstraint(
            "(salary_min IS NULL OR salary_min >= 0) "
            "AND (salary_max IS NULL OR salary_max >= 0) "
            "AND (salary_min IS NULL OR salary_max IS NULL OR salary_min <= salary_max) "
            "AND ((salary_min IS NULL AND salary_max IS NULL) OR salary_currency IS NOT NULL) "
            "AND (salary_min IS NOT NULL OR salary_max IS NOT NULL OR salary_currency IS NULL) "
            "AND (salary_min IS NOT NULL OR salary_max IS NOT NULL OR salary_period IS NULL)",
            name="job_postings_salary_check",
        ),
        sa.CheckConstraint(
            "salary_currency IS NULL OR salary_currency ~ '^[A-Z]{3}$'",
            name="job_postings_salary_currency_check",
        ),
        sa.CheckConstraint(
            "salary_period IS NULL OR salary_period IN ('year', 'month', 'hour', 'day')",
            name="job_postings_salary_period_check",
        ),
        sa.CheckConstraint(
            "source ~ '^[a-z0-9][a-z0-9_-]{0,63}$'",
            name="job_postings_source_check",
        ),
        sa.CheckConstraint(
            "dedup_key ~ '^[0-9a-f]{64}$'",
            name="job_postings_dedup_key_shape_check",
        ),
        sa.CheckConstraint(
            "first_seen_at <= last_seen_at",
            name="job_postings_seen_order_check",
        ),
        sa.PrimaryKeyConstraint("id", name="job_postings_pkey"),
        sa.UniqueConstraint("dedup_key", name="job_postings_dedup_key_key"),
    )
    op.create_index("job_postings_company_idx", "job_postings", ["company"])
    op.create_index("job_postings_collected_at_idx", "job_postings", ["collected_at"])

    op.create_table(
        "user_job_states",
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("posting_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "action",
            sa.String(length=16),
            server_default=sa.text("'open'"),
            nullable=False,
        ),
        sa.Column(
            "archived",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            f"action IN ({JOB_ACTIONS})",
            name="user_job_states_action_check",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="user_job_states_user_id_fkey",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["posting_id"],
            ["job_postings.id"],
            name="user_job_states_posting_id_fkey",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("user_id", "posting_id", name="user_job_states_pkey"),
    )
    op.create_index(
        "user_job_states_posting_id_idx", "user_job_states", ["posting_id"]
    )

    op.execute("ALTER TABLE job_postings ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE job_postings FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE user_job_states ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE user_job_states FORCE ROW LEVEL SECURITY")

    op.execute(
        """
        CREATE POLICY job_postings_public_read ON job_postings
        FOR SELECT
        USING (true)
        """
    )
    op.execute(
        f"""
        CREATE POLICY job_postings_ingest_insert ON job_postings
        FOR INSERT
        WITH CHECK ({JOB_INGEST})
        """
    )
    op.execute(
        f"""
        CREATE POLICY job_postings_ingest_update ON job_postings
        FOR UPDATE
        USING ({JOB_INGEST})
        WITH CHECK ({JOB_INGEST})
        """
    )
    op.execute(
        f"""
        CREATE POLICY user_job_states_self ON user_job_states
        FOR ALL
        USING (user_id = {CURRENT_USER})
        WITH CHECK (user_id = {CURRENT_USER})
        """
    )


def downgrade() -> None:
    op.execute("DROP POLICY IF EXISTS user_job_states_self ON user_job_states")
    op.execute("DROP POLICY IF EXISTS job_postings_ingest_update ON job_postings")
    op.execute("DROP POLICY IF EXISTS job_postings_ingest_insert ON job_postings")
    op.execute("DROP POLICY IF EXISTS job_postings_public_read ON job_postings")
    op.drop_index("user_job_states_posting_id_idx", table_name="user_job_states")
    op.drop_table("user_job_states")
    op.drop_index("job_postings_collected_at_idx", table_name="job_postings")
    op.drop_index("job_postings_company_idx", table_name="job_postings")
    op.drop_table("job_postings")
