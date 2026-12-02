"""MT-311 / MT-317 / MT-318: score-drawer payload columns on ``job_scores``.

Revision ID: 2026_04_26_0017
Revises:    2026_04_26_0016
Create Date: 2026-04-26

The score drawer's non-nerd lens (UXR-4) wants three new bits of data
the scorer pipeline already has the context to emit:

* ``reasoning_summary`` — one-sentence agent voice. The drawer renders
  this above the long-form ``ai_model_reasoning`` so a non-nerd reads
  the actionable line first (MT-311).
* ``match_evidence`` — structured CV ↔ JD pairs as JSONB:
  ``{"matched": [...], "missing": [...], "bonus": [...]}``. The drawer
  surfaces three each in the "What we matched" block (MT-318).
* ``dealbreaker_reason`` — closed-enum tag explaining why the platform
  pre-filtered the row (visa / location / comp_floor / il_only /
  other). The drawer swaps in the polite "Filtered for you, not by
  you." empty-state when the column is non-NULL (MT-317).

All three are additive and nullable — legacy rows render fine via the
fallback paths in ``score-drawer.tsx``.
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "2026_04_26_0017"
down_revision = "2026_04_26_0016"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add the three drawer-payload columns (additive, nullable)."""
    op.add_column(
        "job_scores",
        sa.Column("reasoning_summary", sa.Text(), nullable=True),
    )
    op.add_column(
        "job_scores",
        sa.Column("match_evidence", postgresql.JSONB(), nullable=True),
    )
    op.add_column(
        "job_scores",
        sa.Column("dealbreaker_reason", sa.String(length=32), nullable=True),
    )
    # Closed-enum sanity: the drawer only renders five known values plus
    # NULL. Reject anything else at write time so a malformed scorer
    # response never reaches the UI as a stray label.
    op.create_check_constraint(
        "ck_job_scores_dealbreaker_reason",
        "job_scores",
        "dealbreaker_reason IS NULL OR dealbreaker_reason IN "
        "('visa', 'location', 'comp_floor', 'il_only', 'other')",
    )


def downgrade() -> None:
    """Drop the three columns + the CHECK constraint."""
    op.drop_constraint(
        "ck_job_scores_dealbreaker_reason",
        "job_scores",
        type_="check",
    )
    op.drop_column("job_scores", "dealbreaker_reason")
    op.drop_column("job_scores", "match_evidence")
    op.drop_column("job_scores", "reasoning_summary")
