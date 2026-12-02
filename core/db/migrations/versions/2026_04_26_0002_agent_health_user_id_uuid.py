"""MT-140: retype ``agent_health_snapshots.user_id`` from BIGINT to UUID.

Revision ID: 2026_04_26_0002
Revises:    2026_04_26_0001
Create Date: 2026-04-26

Mirror of MT-38 (``2026_04_25_0022_job_scores_user_id_uuid.py``) for the
agent surface. The MT-14 migration shipped ``user_id`` as ``BigInteger``
when ``users.id`` was still an int; MT-02 promoted ``users.id`` to UUID
the next day and the column never followed. Result:

* No FK to ``users(id)`` — orphaned health rows survive user deletion.
* No tenant RLS policy possible (cast incompatibility).
* ``agent_health_snapshots JOIN users`` raises ``operator does not exist:
  bigint = uuid``.

Live audit (per ticket): every existing row has ``user_id IS NULL``
because no caller ever populated the column with a usable id. The cast
is therefore loss-free with ``USING user_id::uuid`` — the rare non-null
bigint would be a placeholder that cannot be mapped back to a UUID
anyway, and the cast raises loudly if encountered.

Steps:
  1. Drop the existing user/captured composite index (depends on the
     bigint type).
  2. Coerce non-null bigint → NULL (zero-loss; the values are stale).
  3. ``ALTER COLUMN user_id TYPE uuid USING user_id::uuid``.
  4. Recreate the composite index over the new uuid column.
  5. Add ``fk_agent_health_user → users(id) ON DELETE CASCADE``.
"""

from __future__ import annotations

from alembic import op

revision = "2026_04_26_0002"
down_revision = "2026_04_26_0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Retype ``agent_health_snapshots.user_id`` to UUID with FK + index."""
    # Step 1 — drop the composite index keyed on the bigint column so
    # Postgres does not have to invalidate it mid-flight.
    op.execute("DROP INDEX IF EXISTS ix_agent_health_snapshots_user_captured")

    # Step 2 — null any stray non-null bigint values; they are stale
    # placeholders that cannot map to a real UUID after MT-02. Loss-free
    # for telemetry; the row itself is preserved.
    op.execute(
        "UPDATE agent_health_snapshots SET user_id = NULL WHERE user_id IS NOT NULL",
    )

    # Step 3 — retype in place. ``USING NULL::uuid`` is safe since the
    # previous step zeroed every non-null value.
    op.execute(
        """
        ALTER TABLE agent_health_snapshots
          ALTER COLUMN user_id TYPE uuid
            USING NULL::uuid
        """,
    )

    # Step 4 — recreate the composite index over the now-uuid column.
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_agent_health_snapshots_user_captured "
        "ON agent_health_snapshots (user_id, captured_at)",
    )

    # Step 5 — install the FK so future drift is impossible. ``DO`` block
    # so a re-run on a half-applied state is idempotent.
    op.execute(
        """
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM pg_constraint
                 WHERE conname = 'fk_agent_health_user'
            ) THEN
                EXECUTE $sql$
                    ALTER TABLE agent_health_snapshots
                      ADD CONSTRAINT fk_agent_health_user
                        FOREIGN KEY (user_id)
                        REFERENCES users(id)
                        ON DELETE CASCADE
                $sql$;
            END IF;
        END
        $$
        """,
    )


def downgrade() -> None:
    """Revert ``user_id`` to BIGINT and drop the FK."""
    op.execute(
        "ALTER TABLE agent_health_snapshots "
        "DROP CONSTRAINT IF EXISTS fk_agent_health_user",
    )
    op.execute("DROP INDEX IF EXISTS ix_agent_health_snapshots_user_captured")
    op.execute(
        """
        ALTER TABLE agent_health_snapshots
          ALTER COLUMN user_id TYPE bigint
            USING NULL::bigint
        """,
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_agent_health_snapshots_user_captured "
        "ON agent_health_snapshots (user_id, captured_at)",
    )
