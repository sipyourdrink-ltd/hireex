"""MT-08: add billing-cycle + Pro-taster columns to ``users``.

Revision ID: 2026_04_25_0005
Revises:    2026_04_25_0004
Create Date: 2026-04-25

Wave 3a-2 / MT-08 — tier gating + psychology-anchored upsell.

This migration is **purely additive**:

* ``plan_started_at``  — when the current plan-cycle began.
* ``plan_renews_at``   — when the current plan-cycle renews / lapses.
* ``pro_taster_quota_used_in_cycle`` — counter for the Plus user's
  10-Pro-call/cycle "tasting" allowance (amendment 2026-04-25-b).

``users.plan`` and the ``billing_*`` columns already exist (MT-02
shipped them via ``2026_04_25_0002``). The ``plan IN (...)`` check
constraint shipped with that revision; we do not touch it.

Per ticket rule 2 ("No destructive operations on the corpus.") and
rule 3 ("No ``op.drop_*`` in upgrade()"), ``upgrade`` only adds
columns; ``downgrade`` is the rollback path.
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision = "2026_04_25_0005"
down_revision = "2026_04_25_0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add the three new columns to ``users``; additive only."""
    op.add_column(
        "users",
        sa.Column(
            "plan_started_at",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
    )
    op.add_column(
        "users",
        sa.Column(
            "plan_renews_at",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
    )
    op.add_column(
        "users",
        sa.Column(
            "pro_taster_quota_used_in_cycle",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
    )


def downgrade() -> None:
    """Drop the three new columns; the rest of ``users`` is untouched."""
    op.drop_column("users", "pro_taster_quota_used_in_cycle")
    op.drop_column("users", "plan_renews_at")
    op.drop_column("users", "plan_started_at")
