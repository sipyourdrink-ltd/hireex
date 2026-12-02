"""MT-802 — partial freshness index for the /today freshness chip.

Revision ID: 2026_04_30_0001
Revises:    2026_04_27_0012
Create Date: 2026-04-30

The ``last_verified_ts`` column already lives on ``job_listings`` (added by
``2026_04_23_0007``). MT-802 schedules ``verify_jobs`` every 6 hours and
expects the ``/today`` API to surface a "verified Nh ago / may be closed"
freshness chip on each row.

The chip's WHERE clause is ``is_archived = FALSE`` AND a comparison on
``last_verified_ts`` (oldest-first OR "older than 7d" predicate). The
existing ``idx_job_listings_last_verified_ts`` index is global (covers
archived rows too), so the planner has to filter > 50 % of the table at
read time on prod. A partial BTree restricted to ``is_archived = FALSE``
matches the chip's exact selectivity and avoids the global index for
the dominant query shape.

Symmetric ``DROP INDEX CONCURRENTLY`` in :func:`downgrade` so the
migration is reversible. Both arms run in
``op.get_context().autocommit_block()`` because PG forbids
``CREATE INDEX CONCURRENTLY`` inside a transaction.
"""

from __future__ import annotations

from alembic import op

revision: str = "2026_04_30_0001"
down_revision: str | None = "2026_04_27_0012"
branch_labels = None
depends_on = None

_TABLE = "job_listings"
_IDX = "idx_job_listings_active_last_verified_ts"


def upgrade() -> None:
    """Create the partial BTree index ``CONCURRENTLY``.

    Idempotent via ``IF NOT EXISTS`` so a partial-failure rerun is a
    no-op. ``NULLS FIRST`` so never-verified rows surface ahead of
    previously-verified ones on the oldest-first scan path.
    """
    with op.get_context().autocommit_block():
        op.execute(
            f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {_IDX} "
            f"ON {_TABLE} (last_verified_ts ASC NULLS FIRST) "
            f"WHERE is_archived = FALSE",
        )


def downgrade() -> None:
    """Drop the partial index ``CONCURRENTLY``."""
    with op.get_context().autocommit_block():
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {_IDX}")
