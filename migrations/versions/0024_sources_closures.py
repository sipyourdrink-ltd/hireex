"""Remember when a source says a shared posting closes.

Revision ID: 0024_sources_closures
Revises: 0023_posting_observations

A public fact about a shared posting: no tenant content. The posting itself
stays, so a user's notes and application record remain attached to it.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0024_sources_closures"
down_revision: str | None = "0023_posting_observations"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "posting_closures",
        sa.Column(
            "posting_id",
            sa.Uuid(),
            sa.ForeignKey("job_postings.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("closes_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.execute("GRANT SELECT, INSERT, UPDATE ON posting_closures TO hireex_app")


def downgrade() -> None:
    op.drop_table("posting_closures")
