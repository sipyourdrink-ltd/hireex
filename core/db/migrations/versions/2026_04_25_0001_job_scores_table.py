"""Add ``job_scores`` table — user-scoped scoring side table (MT-01).

Revision ID: 2026_04_25_0001
Revises: 2026_04_23_0008
Create Date: 2026-04-25

Ticket MT-01 — salvage of the local ``multiuser`` branch (4d814d2).

This migration is *purely additive*: it creates the ``job_scores`` table,
its indexes, and its FK to ``job_listings(id)``. The legacy single-user
score columns on ``job_listings`` (``match_score``, ``penalty_score``,
``risk_score``, ``friction_score``, ``unified_score`` and the axis
columns ``role_fit``/``stack_match``/``ai_depth``/``salary_potential``/
``growth``) are left in place — they are dropped only by MT-04 once
flow writes have flipped to ``job_scores``.

The ``user_id`` column is a plain ``VARCHAR(100)`` (email-shaped) in
MT-01: the ``users`` table doesn't exist yet on ``main``. MT-02 will
add the FK once it ships the table.
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "2026_04_25_0001"
down_revision = "2026_04_23_0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create ``job_scores`` table, indexes, FK and unique constraint.

    MT-22 amendment: ``if_not_exists=True`` lets this migration re-issue
    the create against the pre-genesis ``job_scores`` skeleton without a
    ``relation already exists`` failure. The pre-genesis builds the
    legacy single-user shape; this migration's wider per-user shape
    overlays ``role_fit`` / ``stack_match`` / ``ai_depth`` /
    ``salary_potential`` / ``growth`` / ``ai_model_version`` /
    ``score_origin`` — every one of those columns is also appended by
    the additive layers between 0000 and here, so the end-state column
    set is identical regardless of which path the table took on disk.
    """
    op.create_table(
        "job_scores",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.String(length=100), nullable=False),
        sa.Column("job_id", sa.Integer(), nullable=False),
        sa.Column("match_score", sa.Float(), nullable=True),
        sa.Column("penalty_score", sa.Float(), nullable=True),
        sa.Column("risk_score", sa.Float(), nullable=True),
        sa.Column("friction_score", sa.Float(), nullable=True),
        sa.Column("unified_score", sa.Float(), nullable=True),
        sa.Column("role_fit", sa.Float(), nullable=True),
        sa.Column("stack_match", sa.Float(), nullable=True),
        sa.Column("ai_depth", sa.Float(), nullable=True),
        sa.Column("salary_potential", sa.Float(), nullable=True),
        sa.Column("growth", sa.Float(), nullable=True),
        sa.Column("ai_model_version", sa.String(length=50), nullable=True),
        sa.Column("ai_model_reasoning", sa.Text(), nullable=True),
        sa.Column(
            "score_origin",
            sa.String(length=64),
            nullable=True,
            server_default=sa.text("'native'"),
        ),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.Column(
            "updated_at",
            sa.TIMESTAMP(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.ForeignKeyConstraint(
            ["job_id"],
            ["job_listings.id"],
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint(
            "user_id",
            "job_id",
            name="uq_job_scores_user_job",
        ),
        if_not_exists=True,
    )
    op.create_index(
        "idx_job_scores_user_id",
        "job_scores",
        ["user_id"],
        if_not_exists=True,
    )
    op.create_index(
        "idx_job_scores_job_id",
        "job_scores",
        ["job_id"],
        if_not_exists=True,
    )
    op.create_index(
        "idx_job_scores_unified_score",
        "job_scores",
        ["unified_score"],
        if_not_exists=True,
    )


def downgrade() -> None:
    """Drop the ``job_scores`` table and its indexes (idempotent).

    MT-22 amendment: use ``IF EXISTS`` everywhere so the downgrade can
    sit in a chain where the pre-genesis 0000 already created the
    table — when 0000's downgrade later runs, it owns the final
    ``DROP TABLE``. The chain therefore round-trips cleanly without
    earlier in-flight migrations (e.g. ``2026_04_22_0003`` which adds
    a CHECK back to ``job_scores`` on its own downgrade) tripping over
    a missing table.
    """
    op.execute("DROP INDEX IF EXISTS idx_job_scores_unified_score")
    op.execute("DROP INDEX IF EXISTS idx_job_scores_job_id")
    op.execute("DROP INDEX IF EXISTS idx_job_scores_user_id")
    # Keep ``job_scores`` in place so the earlier-in-chain downgrades
    # that still reference the table (``2026_04_22_0003``,
    # ``2026_04_21_0001``) succeed; ``2026_04_21_0000``'s downgrade
    # owns the final ``DROP TABLE``.
