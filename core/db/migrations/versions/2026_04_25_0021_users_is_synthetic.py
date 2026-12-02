"""MT-15: add users.is_synthetic for synthetic study profiles.

Revision ID: 2026_04_25_0021
Revises:    2026_04_25_0020
Create Date: 2026-04-25

Adds a single ``BOOL NOT NULL DEFAULT FALSE`` column to ``users`` so the
MT-15 cosine-threshold study can seed deterministic synthetic profiles
without polluting analytics, retention sweeps, or per-user billing logic.

Retention queries in ``core/maintenance/retention.py`` that touch ``users``,
``job_scores``, and ``score_reuse_audit`` must filter ``is_synthetic = FALSE``
(or join ``users`` and filter) so the study fixtures survive between
quarterly re-runs. The column is indexed for fast ``WHERE NOT is_synthetic``
scans on large user tables.

Additive: no ``op.drop_*`` in :func:`upgrade`. :func:`downgrade` removes
the column and index cleanly; no data loss beyond the synthetic flag itself.
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "2026_04_25_0021"
down_revision = "2026_04_25_0020"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add users.is_synthetic (additive)."""
    op.add_column(
        "users",
        sa.Column(
            "is_synthetic",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("FALSE"),
        ),
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_users_is_synthetic "
        "ON users (is_synthetic) WHERE is_synthetic = TRUE",
    )


def downgrade() -> None:
    """Remove users.is_synthetic."""
    op.execute("DROP INDEX IF EXISTS idx_users_is_synthetic")
    op.drop_column("users", "is_synthetic")
