"""MT-631 — add ``email_outbox.delivered_at`` for Resend delivery events.

Revision ID: 2026_04_27_0003
Revises:    2026_04_27_0002
Create Date: 2026-04-27

The Resend webhook ingest (``api/routes/webhooks_resend.py``) records a
``email.delivered`` event by stamping the matching outbox row's
``delivered_at`` so an operator can see end-to-end SLA on ``/admin/
maintenance``. The column did not exist on the original outbox table
(``2026_04_26_0016_email_outbox.py``); this migration adds it.

Strict additive — ``ADD COLUMN IF NOT EXISTS`` so a partial roll-forward
is idempotent. Downgrade drops the column.
"""

from __future__ import annotations

from alembic import op

revision: str = "2026_04_27_0003"
down_revision: str | None = "2026_04_27_0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add ``delivered_at TIMESTAMPTZ`` to ``email_outbox``."""
    op.execute(
        "ALTER TABLE email_outbox ADD COLUMN IF NOT EXISTS delivered_at TIMESTAMPTZ",
    )


def downgrade() -> None:
    """Drop the column on rollback."""
    op.execute("ALTER TABLE email_outbox DROP COLUMN IF EXISTS delivered_at")
