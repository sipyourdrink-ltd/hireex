"""MT-944 — merge email_outbox_suppressed_at + ai_model_version_backfill heads.

Revision ID: 2026_05_01_0001
Revises:    2026_04_27_0013, 2026_04_30_0005
Create Date: 2026-05-01

After yesterday's batch wave (PRs #48-#52) landed, ``alembic heads``
returned two roots simultaneously and the deploy pipeline's
``alembic upgrade head`` refused to run with two heads — every batch
deploy 2026-05-01 03:00 UTC onward rolled back. The two heads are
non-conflicting (one touches ``email_outbox`` columns, the other
backfills ``job_scores.ai_model_version``); merging is safe and
schema-empty here.

This revision is a merge-only no-op — both ``upgrade`` and
``downgrade`` are intentionally empty.
"""

from alembic import op  # noqa: F401
import sqlalchemy as sa  # noqa: F401


# revision identifiers, used by Alembic.
revision = "2026_05_01_0001"
down_revision = ("2026_04_27_0013", "2026_04_30_0005")
branch_labels = None
depends_on = None


def upgrade() -> None:
    """No-op merge — both heads landed real schema work themselves."""


def downgrade() -> None:
    """No-op — alembic merges have no reverse side."""
