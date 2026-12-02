"""Add ``last_verified_ts`` column + index for the URL-verification flow.

Revision ID: 2026_04_23_0007
Revises: 2026_04_22_0006
Create Date: 2026-04-23

Background URL-verification worker needs a per-row "when did we last
confirm the posting is still live" timestamp so it can scan oldest-first
("verify everything that hasn't been touched in 7+ days"). Stored on the
``job_listings`` row rather than a sidecar table because (a) it's a
single scalar column, (b) the verification worker already UPDATEs the
parent row, and (c) the oldest-first scan is an index-only read with no
join.

Nullable so legacy rows — which have never been touched by the worker —
surface as the oldest bucket on the first pass. The worker writes
``now()`` on every confirm, so within one sweep the column is dense.

Idempotent via ``ADD COLUMN IF NOT EXISTS`` / ``CREATE INDEX IF NOT
EXISTS`` so re-applying against a partially-migrated DB is a no-op.
Reversible: ``downgrade`` drops the index + column.
"""

from __future__ import annotations

from alembic import op

revision = "2026_04_23_0007"
down_revision = "2026_04_22_0006"
branch_labels = None
depends_on = None


_TABLE = "job_listings"
_COL = "last_verified_ts"
_IDX = "idx_job_listings_last_verified_ts"


def upgrade() -> None:
    """Add nullable TIMESTAMPTZ column + supporting BTree index."""
    op.execute(
        f"ALTER TABLE {_TABLE} "
        f"ADD COLUMN IF NOT EXISTS {_COL} TIMESTAMP WITH TIME ZONE",
    )
    # NULLS FIRST on the default-ASC ordering so never-verified rows
    # surface ahead of every previously-verified row on the oldest-first
    # scan path.
    op.execute(
        f"CREATE INDEX IF NOT EXISTS {_IDX} ON {_TABLE} ({_COL} ASC NULLS FIRST)",
    )


def downgrade() -> None:
    """Drop index first, then column."""
    op.execute(f"DROP INDEX IF EXISTS {_IDX}")
    op.execute(f"ALTER TABLE {_TABLE} DROP COLUMN IF EXISTS {_COL}")
