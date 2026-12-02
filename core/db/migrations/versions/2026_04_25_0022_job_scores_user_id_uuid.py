"""Retype ``job_scores.user_id`` from varchar(100) to uuid (MT-38).

Revision ID: 2026_04_25_0022
Revises:    2026_04_25_0021
Create Date: 2026-04-25

Root cause: ``job_scores`` was created (MT-01) before the ``users`` table
existed, so ``user_id`` was typed as ``VARCHAR(100)`` (email-shaped key).
The MT-02 multi-tenant rewrite promoted ``users.id`` to ``uuid``; the
join column was never tightened, causing:

    ERROR: operator does not exist: uuid = character varying

on any un-cast join against ``users``.

Live-data audit (ticket MT-38): all existing values are well-formed UUID
strings (e.g. ``8b23d90e-3e15-48fa-997c-fa23f5778934``), so the in-place
``USING user_id::uuid`` rewrite is safe with zero data loss.

The migration also:
  * Adds ``fk_job_scores_user`` → ``users(id) ON DELETE CASCADE`` to make
    future type drift impossible.
  * Replaces the old ``idx_job_scores_user_id`` btree index with one that
    covers the now-uuid column (index is dropped + recreated via explicit
    DDL to avoid name conflicts with the pre-existing definition).

ACCESS EXCLUSIVE lock note: the ``ALTER COLUMN … USING`` rewrites every
page. For the current data volume (single-user, ~6 590 rows) the lock
window is sub-second. When the table grows to millions of rows, schedule
in a low-traffic window or use a shadow-column + backfill strategy.
"""

from __future__ import annotations

from alembic import op

revision = "2026_04_25_0022"
down_revision = "2026_04_25_0021"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Retype user_id to uuid, add FK and refresh index.

    Postgres refuses ``ALTER COLUMN … TYPE`` when an RLS policy
    references the column (FeatureNotSupportedError: "cannot alter
    type of a column used in a policy definition"). Migration 0013
    installs ``{table}_tenant_select`` + ``{table}_tenant_modify`` on
    job_scores. We drop them before the rewrite and recreate them
    afterwards with the SAME predicate text — the ``user_id::text =
    current_setting(...)`` cast inside the policy still parses cleanly
    against a uuid column.
    """
    # 0. Drop the dependent RLS policies so ALTER COLUMN can run.
    #    DROP POLICY IF EXISTS so a re-run on a half-applied state is
    #    a no-op.
    op.execute(
        "DROP POLICY IF EXISTS job_scores_tenant_select ON job_scores",
    )
    op.execute(
        "DROP POLICY IF EXISTS job_scores_tenant_modify ON job_scores",
    )

    # 1. Drop the varchar-typed index before the column rewrite so Postgres
    #    does not have to invalidate it mid-flight.
    op.execute(
        "DROP INDEX IF EXISTS idx_job_scores_user_id",
    )

    # 2. Retype the column in-place.  The USING clause lets Postgres cast
    #    each stored text value directly to uuid without a round-trip
    #    through the application layer.
    op.execute(
        """
        ALTER TABLE job_scores
          ALTER COLUMN user_id TYPE uuid
            USING user_id::uuid
        """,
    )

    # 3. Rebuild the covering index on the now-uuid column.
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_job_scores_user_id ON job_scores(user_id)",
    )

    # 4. Add the FK referential constraint so any future insert with a
    #    non-existent user_id is rejected at the DB layer, not the app.
    op.execute(
        """
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM pg_constraint
                 WHERE conname = 'fk_job_scores_user'
            ) THEN
                EXECUTE $sql$
                    ALTER TABLE job_scores
                      ADD CONSTRAINT fk_job_scores_user
                        FOREIGN KEY (user_id)
                        REFERENCES users(id)
                        ON DELETE CASCADE
                $sql$;
            END IF;
        END
        $$
        """,
    )

    # 5. Recreate the per-tenant RLS policies dropped in step 0. Same
    #    predicate as migration 0013; ``user_id::text`` works regardless
    #    of whether ``user_id`` is varchar or uuid (Postgres casts both
    #    to text the same way).
    op.execute(
        """
        CREATE POLICY job_scores_tenant_select ON job_scores
          FOR SELECT
          USING (
            current_setting('app.current_user_is_admin', true) = 'true'
            OR user_id::text = current_setting('app.current_user_id', true)
          )
        """,
    )
    op.execute(
        """
        CREATE POLICY job_scores_tenant_modify ON job_scores
          FOR ALL
          USING (
            current_setting('app.current_user_is_admin', true) = 'true'
            OR user_id::text = current_setting('app.current_user_id', true)
          )
          WITH CHECK (
            current_setting('app.current_user_is_admin', true) = 'true'
            OR user_id::text = current_setting('app.current_user_id', true)
          )
        """,
    )


def downgrade() -> None:
    """Revert user_id to varchar(100) and remove the FK."""
    op.execute(
        "ALTER TABLE job_scores DROP CONSTRAINT IF EXISTS fk_job_scores_user",
    )
    op.execute(
        "DROP INDEX IF EXISTS ix_job_scores_user_id",
    )
    # Cast uuid → text is lossless; VARCHAR(100) is wide enough for any UUID.
    op.execute(
        """
        ALTER TABLE job_scores
          ALTER COLUMN user_id TYPE character varying(100)
            USING user_id::text
        """,
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_job_scores_user_id ON job_scores(user_id)",
    )
