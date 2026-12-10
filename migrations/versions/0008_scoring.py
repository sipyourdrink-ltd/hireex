"""Per-user job scores with deterministic formula inputs and model receipts.

Revision ID: 0008_scoring
Revises: 0007_actions
Create Date: 2026-12-08

``job_scores`` is keyed by ``(user_id, posting_id)``. The adapted ``score`` and
the raw model-fit ``raw_score`` are stored alongside the two deterministic inputs
(``model_fit``, ``freshness``) so any result can be recomputed and audited. The
model's structured evaluation is kept as JSONB, and the provider receipt
(``model``, ``provider``, token counts, ``cost_usd``, ``latency_ms``) is stored so
usage is never guessed.

Row-level security is enabled and forced; only the identity stamped on the
transaction may read or write its own rows. The application role receives no
broad table privileges beyond its own self policy.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0008_scoring"
down_revision: str | None = "0007_actions"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "hireex_app"
CURRENT_USER = "NULLIF(current_setting('app.current_user_id', true), '')::uuid"


def upgrade() -> None:
    op.create_table(
        "job_scores",
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("posting_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("score", sa.Numeric(8, 4), nullable=False),
        sa.Column("raw_score", sa.Numeric(8, 4), nullable=False),
        sa.Column("model_fit", sa.Numeric(8, 4), nullable=False),
        sa.Column("freshness", sa.Numeric(8, 4), nullable=False),
        sa.Column(
            "criteria",
            postgresql.JSONB,
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "evidence",
            postgresql.JSONB,
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "missing_requirements",
            postgresql.JSONB,
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("reasoning", sa.Text(), nullable=False),
        sa.Column("tailoring", sa.Text(), nullable=False),
        sa.Column("model", sa.String(length=120), nullable=False),
        sa.Column("requested_model", sa.String(length=120), nullable=False),
        sa.Column("provider", sa.String(length=16), nullable=False),
        sa.Column("prompt_tokens", sa.Integer(), nullable=True),
        sa.Column("completion_tokens", sa.Integer(), nullable=True),
        sa.Column("total_tokens", sa.Integer(), nullable=True),
        sa.Column("cost_usd", sa.Numeric(12, 6), nullable=True),
        sa.Column("latency_ms", sa.Numeric(12, 3), nullable=True),
        sa.Column("profile_version", sa.Integer(), nullable=False),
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
        sa.CheckConstraint(
            "score >= 0 AND score <= 100", name="job_scores_score_check"
        ),
        sa.CheckConstraint(
            "raw_score >= 0 AND raw_score <= 100",
            name="job_scores_raw_score_check",
        ),
        sa.CheckConstraint(
            "model_fit >= 0 AND model_fit <= 100",
            name="job_scores_model_fit_check",
        ),
        sa.CheckConstraint(
            "freshness >= 0 AND freshness <= 100",
            name="job_scores_freshness_check",
        ),
        sa.CheckConstraint(
            "cost_usd IS NULL OR cost_usd >= 0", name="job_scores_cost_check"
        ),
        sa.CheckConstraint(
            "profile_version >= 0", name="job_scores_profile_version_check"
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="job_scores_user_id_fkey",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["posting_id"],
            ["job_postings.id"],
            name="job_scores_posting_id_fkey",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("user_id", "posting_id", name="job_scores_pkey"),
    )
    op.create_index("job_scores_posting_idx", "job_scores", ["posting_id"])

    op.execute("ALTER TABLE job_scores ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE job_scores FORCE ROW LEVEL SECURITY")
    op.execute(
        f"""
        CREATE POLICY job_scores_self ON job_scores
        FOR ALL
        USING (user_id = {CURRENT_USER})
        WITH CHECK (user_id = {CURRENT_USER})
        """
    )
    op.execute(
        f"GRANT SELECT, INSERT, UPDATE, DELETE ON job_scores TO {APP_ROLE}"
    )


def downgrade() -> None:
    op.execute("DROP POLICY IF EXISTS job_scores_self ON job_scores")
    op.drop_index("job_scores_posting_idx", table_name="job_scores")
    op.drop_table("job_scores")
