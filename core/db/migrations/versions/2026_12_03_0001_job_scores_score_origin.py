"""Add ``job_scores.score_origin`` where a fresh database lacks it.

Revision ID: 2026_12_03_0001
Revises:    2026_12_02_0001
Create Date: 2026-12-03

On a fresh database the pre-genesis layer creates the legacy
``job_scores`` skeleton, so ``2026_04_25_0001``'s
``create_table(if_not_exists=True)`` does nothing and no later layer adds
``score_origin``. Every score upsert (``core.scoring.per_user``) writes
that column, so scoring failed on every new install, including each new
lite volume. This revision adds the column with the shape the ORM model
and ``2026_04_25_0001`` declare: ``VARCHAR(64)``, nullable, default
``'native'``. It is idempotent; databases that already have the column
are unchanged.

Downgrade is a no-op: the column belongs to the ``job_scores`` shape that
earlier revisions already declare, so dropping it would break databases
that took the other path.
"""

from __future__ import annotations

from alembic import op


revision: str = "2026_12_03_0001"
down_revision: str | None = "2026_12_02_0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add ``score_origin`` if it is missing."""
    op.execute(
        "ALTER TABLE job_scores "
        "ADD COLUMN IF NOT EXISTS score_origin VARCHAR(64) DEFAULT 'native'"
    )


def downgrade() -> None:
    """Keep the column (see the module docstring)."""
