"""staleness — snapshot posting age at scoring time on ``job_scores``.

Revision ID: 2026_04_30_0002
Revises:    2026_04_30_0001
Create Date: 2026-04-30

Step B of the age-penalty fix. ``calculate_unified_score`` in
``core/scoring/formulas.py`` now accepts a ``posting_age_days`` kwarg
that folds a staleness factor into the persisted unified score.
``flows/score.py`` derives the value from ``job_listings.posting_date``
on each scoring tick; the upsert pins the snapshot here so we can:

* tell apart a fresh-but-stable role (``unified_score`` 92, age 2 d)
  from a decayed-once-fresh role (``unified_score`` 71, age 30 d) at
  read time without joining back to ``job_listings.posting_date``,
* gate rescoring policies on "this row's age delta crossed a 7 d
  threshold since it was scored" without recomputing the LLM call,
* keep the legacy ``_FRESHNESS_BONUS_SQL`` overlay valid as a
  read-path fallback for rows scored before this column existed.

Column is nullable on purpose — pre-migration rows keep their stored
``unified_score`` as-is until the next rescore writes the snapshot,
and the API's compute-on-read freshness layer keeps them honest in
the meantime. Idempotent via ``ADD COLUMN IF NOT EXISTS``.
"""

from __future__ import annotations

from alembic import op

revision: str = "2026_04_30_0002"
down_revision: str | None = "2026_04_30_0001"
branch_labels = None
depends_on = None


_TABLE = "job_scores"
_COL = "posting_age_days_at_score"


def upgrade() -> None:
    """Add nullable ``posting_age_days_at_score`` column to ``job_scores``."""
    op.execute(
        f"ALTER TABLE {_TABLE} ADD COLUMN IF NOT EXISTS {_COL} DOUBLE PRECISION NULL",
    )


def downgrade() -> None:
    """Drop the snapshot column."""
    op.execute(f"ALTER TABLE {_TABLE} DROP COLUMN IF EXISTS {_COL}")
