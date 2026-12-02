"""MT-581 — backfill missing FK indexes on cascade-prone children.

Revision ID: 2026_04_27_0008
Revises:    2026_04_27_0007
Create Date: 2026-04-27

Three child tables carry FK columns into ``job_listings.id`` /
``users.id`` without a supporting btree, which forces the planner into
a seq scan whenever the parent row is deleted (or ``SET NULL``-d). With
``model_calls`` growing ~30 K rows/day at the current paying-user count
(~10 M rows/year projected), every retention / GDPR sweep stalled the
maintenance pool and surfaced as ``waiting=21`` on the dashboard.

Indexes created (all ``CONCURRENTLY``, no exclusive lock):

* ``idx_model_calls_job_id`` — ``ON DELETE SET NULL``; partial
  ``WHERE job_id IS NOT NULL`` keeps the index small.
* ``idx_score_reuse_audit_job_id`` — ``ON DELETE CASCADE``; full index
  (every audit row has a ``job_id``, no row to filter out).
* ``idx_job_listings_score_reused_from`` — self-FK with
  ``ON DELETE SET NULL``; partial sibling of the existing
  ``idx_job_listings_duplicate_of`` index.

``CREATE INDEX CONCURRENTLY`` cannot run inside a txn block. Alembic's
``op.get_context().autocommit_block()`` swaps the connection into
AUTOCOMMIT for the wrapped statements only, which is exactly the
sanctioned escape hatch for ``CONCURRENTLY`` per the runbook.
"""

from __future__ import annotations

from alembic import op

revision: str = "2026_04_27_0008"
down_revision: str | None = "2026_04_27_0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create the three missing FK indexes ``CONCURRENTLY``.

    Wraps each ``CREATE INDEX CONCURRENTLY`` in an
    :func:`autocommit_block` so the env.py-imposed txn does not collide
    with Postgres' rule that ``CONCURRENTLY`` cannot run in a txn.
    Idempotent via ``IF NOT EXISTS`` so a partial-failure rerun is
    safe.
    """
    with op.get_context().autocommit_block():
        op.execute(
            "CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_model_calls_job_id "
            "ON model_calls (job_id) WHERE job_id IS NOT NULL",
        )
        op.execute(
            "CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_score_reuse_audit_job_id "
            "ON score_reuse_audit (job_id)",
        )
        op.execute(
            "CREATE INDEX CONCURRENTLY IF NOT EXISTS "
            "idx_job_listings_score_reused_from "
            "ON job_listings (score_reused_from) "
            "WHERE score_reused_from IS NOT NULL",
        )


def downgrade() -> None:
    """Drop the three FK indexes ``CONCURRENTLY``.

    Same AUTOCOMMIT dance as upgrade — ``DROP INDEX CONCURRENTLY``
    cannot run inside a txn block either.
    """
    with op.get_context().autocommit_block():
        op.execute(
            "DROP INDEX CONCURRENTLY IF EXISTS idx_job_listings_score_reused_from",
        )
        op.execute(
            "DROP INDEX CONCURRENTLY IF EXISTS idx_score_reuse_audit_job_id",
        )
        op.execute(
            "DROP INDEX CONCURRENTLY IF EXISTS idx_model_calls_job_id",
        )
