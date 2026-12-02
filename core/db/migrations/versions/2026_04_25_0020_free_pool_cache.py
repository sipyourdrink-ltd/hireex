"""MT-31: free_pool_cache table for the dynamic free-tier model pool.

Revision ID: 2026_04_25_0020
Revises:    2026_04_25_0019
Create Date: 2026-04-25

Single-row key-value table that stores the daily-refreshed top-3 free
model slugs and the timestamp of the last successful refresh. The
APScheduler job ``refresh_free_pool`` (04:00 UTC) upserts the single
row keyed ``"free_top_3"``.

``core.billing.free_pool.get_free_pool`` reads this table and falls
back to the hardcoded CATALOG triple when the row is absent or older
than 48 h.
"""

from __future__ import annotations

from alembic import op

revision = "2026_04_25_0020"
down_revision = "2026_04_25_0019"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create ``free_pool_cache`` table."""
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS free_pool_cache (
            key           TEXT        PRIMARY KEY,
            slugs         JSONB       NOT NULL DEFAULT '[]',
            refreshed_at  TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """,
    )


def downgrade() -> None:
    """Drop ``free_pool_cache``."""
    op.execute("DROP TABLE IF EXISTS free_pool_cache")
