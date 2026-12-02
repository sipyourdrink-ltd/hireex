"""MT-635 — snapshot the visitor's locale on ``pending_invitations``.

Revision ID: 2026_04_27_0005
Revises:    2026_04_27_0004
Create Date: 2026-04-27

The polite-decline email previously hard-coded ``DEFAULT_LOCALE = 'en'``
because the row carried no record of which locale the visitor was using
when they signed up. ``preferred_locale`` snapshots the upstream
cookie / ``Accept-Language`` header value at insert time so the
rejector can render the body in the recipient's language. Default
``en`` keeps the existing behaviour for already-pending rows.

Strict additive — ``ADD COLUMN IF NOT EXISTS`` so a partial
roll-forward is idempotent. Downgrade drops the column.
"""

from __future__ import annotations

from alembic import op

revision: str = "2026_04_27_0005"
down_revision: str | None = "2026_04_27_0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add ``preferred_locale TEXT`` to ``pending_invitations``."""
    op.execute(
        "ALTER TABLE pending_invitations "
        "ADD COLUMN IF NOT EXISTS preferred_locale TEXT NOT NULL DEFAULT 'en'",
    )


def downgrade() -> None:
    """Drop the column on rollback."""
    op.execute(
        "ALTER TABLE pending_invitations DROP COLUMN IF EXISTS preferred_locale",
    )
