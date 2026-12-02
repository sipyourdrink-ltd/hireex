"""Add ``is_archived`` column + (is_archived, posting_date DESC) index.

Revision ID: 2026_04_22_0004
Revises: 2026_04_22_0003
Create Date: 2026-04-22

Ticket 2026-04-22-jobs-table-overhaul #60. Soft-delete flag on
``job_listings`` so the default dashboard list can exclude archived
rows without mutating ``user_action``. Default ``FALSE`` + NOT NULL so
existing rows remain visible.

A composite index on ``(is_archived, posting_date DESC)`` makes the
default query shape
``WHERE is_archived = FALSE ORDER BY posting_date DESC`` index-only
friendly, which is the hottest read path for ``GET /jobs``.

Idempotent via ``ADD COLUMN IF NOT EXISTS`` / ``CREATE INDEX IF NOT
EXISTS`` so re-applying against a partially-migrated DB is a no-op.
"""

from __future__ import annotations

from alembic import op

revision = "2026_04_22_0004"
down_revision = "2026_04_22_0003"
branch_labels = None
depends_on = None


_TABLE = "job_listings"
_COL = "is_archived"
_IDX = "idx_job_listings_archived_posted"


def upgrade() -> None:
    """Add is_archived (NOT NULL default FALSE) and the hot-path index."""
    op.execute(
        f"ALTER TABLE {_TABLE} "
        f"ADD COLUMN IF NOT EXISTS {_COL} BOOLEAN NOT NULL DEFAULT FALSE",
    )
    op.execute(
        f"CREATE INDEX IF NOT EXISTS {_IDX} ON {_TABLE} ({_COL}, posting_date DESC)",
    )


def downgrade() -> None:
    """Drop index first, then column."""
    op.execute(f"DROP INDEX IF EXISTS {_IDX}")
    op.execute(f"ALTER TABLE {_TABLE} DROP COLUMN IF EXISTS {_COL}")
