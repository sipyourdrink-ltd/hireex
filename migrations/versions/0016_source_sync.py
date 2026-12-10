"""Durable source-global synchronization admission.

Revision ID: 0016_source_sync
Revises: 0015_scoring_v2

This table contains public source names and timestamps only, with no tenant
or profile content. Runtime users may coordinate their shared upstream quota.
No network operation is performed by the migration.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0016_source_sync"
down_revision: str | None = "0015_scoring_v2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "source_sync_state",
        sa.Column("source", sa.String(32), primary_key=True),
        sa.Column("next_allowed_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("source ~ '^[a-z][a-z0-9_]{0,31}$'", name="source_sync_name_check"),
    )
    op.execute("GRANT SELECT, INSERT, UPDATE ON source_sync_state TO hireex_app")


def downgrade() -> None:
    op.drop_table("source_sync_state")
