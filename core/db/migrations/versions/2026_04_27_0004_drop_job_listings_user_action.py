"""MT-551 — backfill + drop legacy ``job_listings.user_action*``.

Revision ID: 2026_04_27_0004
Revises:    2026_04_27_0003
Create Date: 2026-04-27

MT-510 moved triage actions onto the per-user ``job_scores`` row but
left the legacy ``job_listings.user_action`` / ``user_action_ts`` /
``user_action_reason`` columns writable. They are now dead weight: every
read path uses ``job_scores`` and every write path UPSERTs there. This
migration:

1. Best-effort backfills any non-null legacy action onto the calling
   user's ``job_scores`` row (legacy single-tenant install: every
   action belongs to the admin user). The UPSERT is keyed on
   ``(user_id, job_id)`` and only fires when ``job_scores.user_action``
   is NULL — never overwrite an explicit per-user action.
2. Drops the three legacy columns. Re-applying against a clean DB is a
   no-op (``DROP COLUMN IF EXISTS``).

Downgrade re-adds the columns NULL-able. The backfilled rows remain on
``job_scores`` so a roll-back keeps both tables consistent.
"""

from __future__ import annotations

from alembic import op

revision: str = "2026_04_27_0004"
down_revision: str | None = "2026_04_27_0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Backfill legacy actions onto job_scores; drop the legacy columns."""
    # Backfill — admin tenant only (legacy single-user install). The
    # subquery picks any user with ``is_admin = TRUE`` so a deploy that
    # already migrated to multi-tenant retains the historical action.
    op.execute(
        """
        INSERT INTO job_scores (
            user_id, job_id,
            user_action, user_action_ts, user_action_reason,
            created_at, updated_at
        )
        SELECT (SELECT id FROM users WHERE is_admin = TRUE
                ORDER BY created_at LIMIT 1) AS user_id,
               jl.id, jl.user_action, jl.user_action_ts, jl.user_action_reason,
               (now() AT TIME ZONE 'UTC'), (now() AT TIME ZONE 'UTC')
          FROM job_listings jl
         WHERE jl.user_action IS NOT NULL
           AND EXISTS (SELECT 1 FROM users WHERE is_admin = TRUE)
        ON CONFLICT (user_id, job_id) DO UPDATE
            SET user_action = COALESCE(
                    job_scores.user_action, EXCLUDED.user_action),
                user_action_ts = COALESCE(
                    job_scores.user_action_ts, EXCLUDED.user_action_ts),
                user_action_reason = COALESCE(
                    job_scores.user_action_reason, EXCLUDED.user_action_reason),
                updated_at = (now() AT TIME ZONE 'UTC')
        """,
    )
    # Drop the legacy columns. ``IF EXISTS`` keeps the migration
    # idempotent against partially-migrated DBs.
    op.execute(
        "ALTER TABLE job_listings "
        "DROP COLUMN IF EXISTS user_action, "
        "DROP COLUMN IF EXISTS user_action_ts, "
        "DROP COLUMN IF EXISTS user_action_reason",
    )


def downgrade() -> None:
    """Re-add the columns NULL-able. Backfilled rows in job_scores stay."""
    op.execute(
        "ALTER TABLE job_listings "
        "ADD COLUMN IF NOT EXISTS user_action TEXT, "
        "ADD COLUMN IF NOT EXISTS user_action_ts TIMESTAMPTZ, "
        "ADD COLUMN IF NOT EXISTS user_action_reason TEXT",
    )
