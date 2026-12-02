"""MT-30: Split invoice_snapshots.amount_paid_cents into net/tax/gross.

Revision ID: 2026_04_25_0019
Revises:    2026_04_25_0018
Create Date: 2026-04-25

LS sends three money fields per invoice:
- ``subtotal`` — net revenue (ex-tax), what we actually keep
- ``tax``      — LS-remitted tax, not ours but needed for reconciliation
- ``total``    — gross customer charge (subtotal + tax)

Prior to this migration ``amount_paid_cents`` silently stored the gross
(``total``), making finance dashboards overstate revenue by the tax
component. This migration adds the two new columns (``tax_cents``,
``gross_cents``) and leaves ``amount_paid_cents`` as the net column going
forward. Existing rows get ``gross_cents = amount_paid_cents`` and
``tax_cents = NULL`` — they predate the fix and we cannot recover the
split retroactively without re-fetching from LS.

Additive only; ``downgrade`` drops the two new columns.
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "2026_04_25_0019"
down_revision = "2026_04_25_0018"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add tax_cents + gross_cents columns to invoice_snapshots."""
    # tax_cents: LS-remitted tax component; NULL on pre-migration rows.
    op.add_column(
        "invoice_snapshots",
        sa.Column("tax_cents", sa.Integer(), nullable=True),
    )
    # gross_cents: full customer charge (net + tax). Backfill existing rows
    # with the old amount_paid_cents value (was gross before this fix).
    op.add_column(
        "invoice_snapshots",
        sa.Column("gross_cents", sa.Integer(), nullable=True),
    )
    op.execute(
        "UPDATE invoice_snapshots "
        "SET gross_cents = amount_paid_cents "
        "WHERE gross_cents IS NULL AND amount_paid_cents > 0",
    )


def downgrade() -> None:
    """Remove the two new columns."""
    op.drop_column("invoice_snapshots", "gross_cents")
    op.drop_column("invoice_snapshots", "tax_cents")
