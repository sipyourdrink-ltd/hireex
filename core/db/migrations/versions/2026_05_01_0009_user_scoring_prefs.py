"""Batch W (MT-930/932/963) — per-user scoring preference columns on ``users``.

Revision ID: 2026_05_01_0009
Revises:    2026_05_01_0003
Create Date: 2026-05-01

Adds three nullable columns that drive the deterministic re-rank applied
on top of the LLM-emitted ``unified_score`` (no extra LLM calls):

* ``min_unified_score INT`` (CHECK 0..100) — MT-930 user-side floor.
  Rows whose ``unified_score`` falls under this value drop out of the
  user's ``/score`` list. NULL = no floor (legacy behaviour).
* ``role_preferences JSONB`` — MT-963 role-archetype catalogue selection.
  Shape: ``{"prefer": ["fde","applied_ai"], "avoid": ["mobile"]}``.
  NULL = no preference (no boost / no penalty).
* ``geo_preferences JSONB`` — MT-932 geo-bucket multi-select.
  Shape: ``{"buckets": ["remote_abroad","remote_local",...]}``.
  NULL = no filter (default = show everything, matching ticket).

All three columns ride the user's session and are read by the
deterministic re-rank step in :func:`core.scoring.per_user.apply_user_rerank`.
The migration is idempotent via ``ADD COLUMN IF NOT EXISTS`` — running
on a DB that already carries any of these columns is a no-op.
"""

from __future__ import annotations

from alembic import op


revision: str = "2026_05_01_0009"
down_revision: str | None = "2026_05_01_0003"
branch_labels = None
depends_on = None


_TABLE = "users"

_UPGRADE_DDL: tuple[str, ...] = (
    # MT-930 — per-user score floor. CHECK keeps junk (e.g. -5) out so the
    # WHERE clause downstream cannot regress. Nullable on purpose: a fresh
    # user has no opinion until they touch the slider.
    f"ALTER TABLE {_TABLE} ADD COLUMN IF NOT EXISTS min_unified_score INT NULL",
    (
        "DO $$ BEGIN "
        "IF NOT EXISTS ("
        "  SELECT 1 FROM pg_constraint WHERE conname = "
        "  'ck_users_min_unified_score_range'"
        ") THEN "
        f"  ALTER TABLE {_TABLE} ADD CONSTRAINT ck_users_min_unified_score_range "
        "  CHECK (min_unified_score IS NULL OR "
        "         (min_unified_score BETWEEN 0 AND 100)); "
        "END IF; END $$;"
    ),
    # MT-963 — role-archetype selection. JSONB so the operator can extend
    # the catalogue without a schema bump (slugs live in code; users
    # store the pick).
    f"ALTER TABLE {_TABLE} ADD COLUMN IF NOT EXISTS role_preferences JSONB NULL",
    # MT-932 — geo bucket selection. JSONB array so multi-select stays
    # natively queryable from psql / admin tooling.
    f"ALTER TABLE {_TABLE} ADD COLUMN IF NOT EXISTS geo_preferences JSONB NULL",
)


def upgrade() -> None:
    """Add the three preference columns + range check."""
    for stmt in _UPGRADE_DDL:
        op.execute(stmt)


def downgrade() -> None:
    """Drop the columns + the range check."""
    op.execute(
        f"ALTER TABLE {_TABLE} DROP CONSTRAINT IF EXISTS "
        "ck_users_min_unified_score_range",
    )
    op.execute(f"ALTER TABLE {_TABLE} DROP COLUMN IF EXISTS geo_preferences")
    op.execute(f"ALTER TABLE {_TABLE} DROP COLUMN IF EXISTS role_preferences")
    op.execute(f"ALTER TABLE {_TABLE} DROP COLUMN IF EXISTS min_unified_score")
