"""MT-124: add ``users.profile_revision`` and ``job_scores.profile_revision``.

Revision ID: 2026_04_26_0001
Revises:    2026_04_25_0025
Create Date: 2026-04-26

Profile edits used to refresh ``users.profile_embedding`` only — the
existing ``job_scores`` rows kept the old ``ai_model_reasoning``,
``tailoring_hint`` and 5-axis values computed against the previous
profile. The dashboard then rendered yesterday's reasoning under the
user's new role, eroding trust.

Fix: stamp every profile commit with a monotonic ``profile_revision``
on ``users``; copy that value onto ``job_scores`` rows on upsert. The
unscored-jobs selection in ``flows.score._get_unscored_jobs`` joins
on ``js.profile_revision = u.profile_revision`` so a stale row drops
out of the LEFT JOIN and gets re-scored on the next tick.

Donor reuse is gated on the same equality so the donor's score is
internally consistent with their *current* profile shape — a donor
whose profile flipped after the score was computed gets skipped.

Additive: no drops in :func:`upgrade`; :func:`downgrade` removes the
columns cleanly. Existing rows default to ``1`` so they immediately
appear stale relative to the next revision bump.
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "2026_04_26_0001"
down_revision = "2026_04_25_0025"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add the two ``profile_revision`` columns (additive)."""
    op.add_column(
        "users",
        sa.Column(
            "profile_revision",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("1"),
        ),
    )
    op.add_column(
        "job_scores",
        sa.Column(
            "profile_revision",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("1"),
        ),
    )
    # Composite index speeds the LEFT JOIN predicate in the unscored
    # selection. Partial because most queries care about the
    # "stale-or-missing" combo, not the global distribution.
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_job_scores_user_profile_rev "
        "ON job_scores (user_id, profile_revision)",
    )


def downgrade() -> None:
    """Remove the two columns and the supporting index."""
    op.execute("DROP INDEX IF EXISTS idx_job_scores_user_profile_rev")
    op.drop_column("job_scores", "profile_revision")
    op.drop_column("users", "profile_revision")
