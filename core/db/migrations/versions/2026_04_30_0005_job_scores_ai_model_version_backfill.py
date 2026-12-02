"""Backfill the ``job_scores.ai_model_version`` column on prod.

Revision ID: 2026_04_30_0005
Revises:    2026_04_30_0004
Create Date: 2026-04-30

The column was declared in
``2026_04_25_0001_job_scores_table.py`` (table genesis) but was missing
from the production schema as of 2026-04-30 — drain hit
``UndefinedColumnError: column "ai_model_version" of relation
"job_scores" does not exist`` on every paid-model score INSERT,
silently failing every unscored job in the
backlog.

Live hotfix on 2026-04-30 13:11 UTC was
``ALTER TABLE job_scores ADD COLUMN IF NOT EXISTS ai_model_version
VARCHAR(50)`` run as ``supabase_admin`` (the only role with table
ownership). This migration pins the live state into the alembic
chain so a fresh DB / staging branch matches prod without a manual
``psql`` step. ``IF NOT EXISTS`` keeps it idempotent on the boxes
where the live ALTER already ran.

The column itself is the OpenRouter model slug (e.g.
``x-ai/grok-4.1-fast``) recorded against each score row; readers
in :mod:`core.scoring.per_user` and :mod:`core.scoring.reuse`
already key off it for the MT-124 reuse path.
"""

from __future__ import annotations

from alembic import op

revision: str = "2026_04_30_0005"
down_revision: str | None = "2026_04_30_0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add ``job_scores.ai_model_version`` if it isn't already there."""
    op.execute(
        "ALTER TABLE job_scores ADD COLUMN IF NOT EXISTS ai_model_version VARCHAR(50)",
    )


def downgrade() -> None:
    """Drop the column — matches the (broken) pre-hotfix prod state."""
    op.execute("ALTER TABLE job_scores DROP COLUMN IF EXISTS ai_model_version")
