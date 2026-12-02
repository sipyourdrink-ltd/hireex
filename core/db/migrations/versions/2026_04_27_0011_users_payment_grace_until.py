"""MT-524 — add ``users.payment_grace_until`` for dunning grace tracking.

Revision ID: 2026_04_27_0011
Revises:    2026_04_27_0010
Create Date: 2026-04-27

LS emits ``subscription_payment_failed`` when a renewal card declines.
Pre-fix the webhook only wrote an ``invoice_snapshots`` row and left
``users.plan`` active for the LS retry window (~7 days, 4 attempts).
That meant a paid surface on a declined card with zero user-visible
warning. The user got a sudden plan downgrade on day 7 with no UI
breadcrumb.

This column gives the webhook a stamp it can write, the UI can read
to surface a "Your last payment failed; we'll retry on YYYY-MM-DD"
banner, and the dunning sweeper can act on. ``NULL`` = healthy (no
grace timer running). A non-NULL future timestamp = LS retry window
in progress; pasting now means demote to Free.

LS's existing dunning policy (4 retries over 7 days, then
``subscription_expired``) handles the actual recovery loop, so we do
NOT need a parallel cron — the LS-driven downgrade still fires on
``subscription_expired``. This column is the breadcrumb that closes
the gap between the failed charge and the eventual downgrade.

Strict additive: ``ADD COLUMN IF NOT EXISTS`` keeps a partial roll-
forward idempotent. Downgrade drops the column.
"""

from __future__ import annotations

from alembic import op

revision: str = "2026_04_27_0011"
down_revision: str | None = "2026_04_27_0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add ``payment_grace_until TIMESTAMPTZ`` to ``users``."""
    op.execute(
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS payment_grace_until TIMESTAMPTZ",
    )
    # Partial index on rows in the grace window — keeps the dunning
    # sweep / banner-eligible query bounded to a handful of users
    # rather than a full table scan. Steady state has zero rows.
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_users_payment_grace_until "
        "ON users (payment_grace_until) "
        "WHERE payment_grace_until IS NOT NULL",
    )


def downgrade() -> None:
    """Drop the column on rollback."""
    op.execute("DROP INDEX IF EXISTS idx_users_payment_grace_until")
    op.execute(
        "ALTER TABLE users DROP COLUMN IF EXISTS payment_grace_until",
    )
