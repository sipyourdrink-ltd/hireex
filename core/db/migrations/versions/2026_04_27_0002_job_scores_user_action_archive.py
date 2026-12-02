"""MT-510 — move per-user triage state onto ``job_scores``.

Revision ID: 2026_04_27_0002
Revises:    2026_04_27_0001
Create Date: 2026-04-27

The ``user_action`` / ``user_action_ts`` / ``user_action_reason`` columns
already exist on ``job_scores`` (added by 2026_04_21_0001) but the
``is_archived`` flag does not — it lived only on the SHARED
``job_listings`` row, which made every mutation cross-tenant. This
migration adds:

* ``job_scores.is_archived BOOLEAN NOT NULL DEFAULT FALSE``
* a partial index ``(user_id, is_archived) WHERE is_archived = FALSE``
  to keep the default ``js.is_archived = FALSE`` query path
  index-friendly.

Idempotent via ``ADD COLUMN IF NOT EXISTS`` / ``CREATE INDEX IF NOT
EXISTS`` so re-applying against a partially-migrated DB is a no-op.
"""

from __future__ import annotations

from alembic import op

revision: str = "2026_04_27_0002"
down_revision: str | None = "2026_04_27_0001"
branch_labels = None
depends_on = None


_TABLE = "job_scores"
_COL = "is_archived"
_IDX = "idx_job_scores_user_archived"


def upgrade() -> None:
    """Add per-user is_archived flag and supporting partial index."""
    op.execute(
        f"ALTER TABLE {_TABLE} "
        f"ADD COLUMN IF NOT EXISTS {_COL} BOOLEAN NOT NULL DEFAULT FALSE",
    )
    op.execute(
        f"CREATE INDEX IF NOT EXISTS {_IDX} "
        f"ON {_TABLE} (user_id, {_COL}) WHERE {_COL} = FALSE",
    )


def downgrade() -> None:
    """Drop index first, then column."""
    op.execute(f"DROP INDEX IF EXISTS {_IDX}")
    op.execute(f"ALTER TABLE {_TABLE} DROP COLUMN IF EXISTS {_COL}")
