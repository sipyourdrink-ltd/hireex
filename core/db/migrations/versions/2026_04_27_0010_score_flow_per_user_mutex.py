"""MT-556 — per-(user, job) mutex column on ``job_scores``.

Revision ID: 2026_04_27_0010
Revises:    2026_04_27_0009
Create Date: 2026-04-27

Replaces the ``job_listings.is_being_scored`` cross-tenant lock with a
per-row claim on ``job_scores``. Pre-fix the shared-corpus boolean
serialised every tenant's scoring loop on the same row — user A's batch
locked job 12345, user B idled even though B's queue was non-empty. The
new scheme:

* ``job_scores.is_in_flight BOOLEAN NOT NULL DEFAULT FALSE`` — claimed
  per ``(user_id, job_id)`` at SELECT-and-lock time.
* ``job_scores.in_flight_started_at TIMESTAMP NULL`` — wall-clock the
  worker took the claim; sweeper uses this to release stale claims past
  15 minutes (parallel to the legacy ``is_being_scored`` stale-lock CTE
  per MT-129).
* Partial index ``idx_job_scores_in_flight`` on
  ``(user_id, in_flight_started_at) WHERE is_in_flight = TRUE`` — the
  only path that reads these columns is the sweeper, which scans for
  stale claims; a partial index keeps the footprint negligible (zero
  rows in the steady state).

``job_listings.is_being_scored`` is intentionally LEFT IN PLACE — the
selection CTE rewrite in ``flows/score.py`` stops reading/writing it
immediately, but dropping the column inside the same release would
brick a rolling deploy (old replicas still SELECT the column). MT-556's
own §"Out of scope" explicitly allows this dual-write window. A
follow-up ticket will retire the legacy column once every replica is
on the new code path.
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision: str = "2026_04_27_0010"
down_revision: str | None = "2026_04_27_0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add ``is_in_flight`` + ``in_flight_started_at`` to ``job_scores``.

    The boolean default of ``FALSE`` is set inline so existing rows
    auto-populate without a follow-up backfill UPDATE — the partial
    index would otherwise cover zero rows and a fresh INSERT path
    would have to ``COALESCE`` on every read.

    The partial index is created ``CONCURRENTLY`` so a multi-million
    row ``job_scores`` table on prod doesn't take an exclusive lock
    during the migration. ``IF NOT EXISTS`` keeps a partial-failure
    rerun safe.
    """
    # ADD COLUMN with NOT NULL DEFAULT is fast on Postgres 11+ — the
    # column is added as a metadata-only change; existing rows do NOT
    # get a row rewrite (server_default is recorded in pg_attribute).
    op.add_column(
        "job_scores",
        sa.Column(
            "is_in_flight",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("FALSE"),
        ),
    )
    op.add_column(
        "job_scores",
        sa.Column(
            "in_flight_started_at",
            sa.TIMESTAMP(timezone=True),
            nullable=True,
        ),
    )

    # Partial index — only rows that are actually mid-flight contribute,
    # so the index is empty in steady state and the sweeper's scan for
    # stale claims is O(in-flight rows) instead of O(table).
    with op.get_context().autocommit_block():
        op.execute(
            "CREATE INDEX CONCURRENTLY IF NOT EXISTS "
            "idx_job_scores_in_flight "
            "ON job_scores (user_id, in_flight_started_at) "
            "WHERE is_in_flight = TRUE",
        )


def downgrade() -> None:
    """Drop the per-user mutex columns + partial index.

    Drop order: index first (CONCURRENTLY) so the column DROP is a
    metadata-only change. ``IF EXISTS`` keeps a partial-rerun safe.
    """
    with op.get_context().autocommit_block():
        op.execute(
            "DROP INDEX CONCURRENTLY IF EXISTS idx_job_scores_in_flight",
        )
    op.drop_column("job_scores", "in_flight_started_at")
    op.drop_column("job_scores", "is_in_flight")
