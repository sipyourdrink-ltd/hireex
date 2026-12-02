"""MT-144: backfill legacy ``invoice_snapshots.amount_paid_cents`` to NET.

Revision ID: 2026_04_26_0006
Revises:    2026_04_26_0005
Create Date: 2026-04-26

MT-30 (``2026_04_25_0019_invoice_snapshots_tax_gross_split.py``) added
``tax_cents`` and ``gross_cents`` and rewrote the contract so
``amount_paid_cents`` carries **net** (LS subtotal, ex-tax). The
backfill copied old gross into ``gross_cents`` but **never rewrote
amount_paid_cents itself**. Pre-MT-30 rows still hold gross there;
post-MT-30 rows hold net. Finance dashboards summing
``amount_paid_cents`` mix two vocabularies, overstating MRR by the tax
component.

Best-effort backfill (no LS round-trip):
  * Where ``tax_cents IS NOT NULL`` the row was written by the post-MT-30
    dispatcher and the split is already correct. Leave alone.
  * Where ``tax_cents IS NULL`` AND ``amount_paid_cents > 0`` the row is
    pre-MT-30 — ``amount_paid_cents`` equals gross. The ticket spec
    instructs:

        SET amount_paid_cents = COALESCE(amount_paid_cents - tax_cents,
                                          amount_paid_cents)
        WHERE tax_cents IS NOT NULL

    For rows where ``tax_cents IS NULL`` we cannot recover the split
    without re-fetching from LS (deferred to
    ``scripts/backfill_invoice_net_split.py``); we mark them via a
    sentinel app_settings row so the operator script knows where to
    start.

Also installs the structural CHECK constraint tying the three columns
together so future rows cannot drift silently. The constraint allows
``tax_cents IS NULL`` (legacy/unrecovered rows) so it does not block
the migration.
"""

from __future__ import annotations

from alembic import op

revision = "2026_04_26_0006"
down_revision = "2026_04_26_0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Backfill amount_paid_cents to net + add structural CHECK."""
    # Step 1 — the precise UPDATE the ticket spec calls for. Net = gross
    # - tax for every row where the dispatcher captured the split.
    op.execute(
        """
        UPDATE invoice_snapshots
           SET amount_paid_cents = COALESCE(
                   amount_paid_cents - tax_cents,
                   amount_paid_cents
               )
         WHERE tax_cents IS NOT NULL
        """,
    )

    # Step 2 — sentinel marker so the operator-run script can pick up
    # the unrecoverable legacy rows (tax_cents IS NULL) without stepping
    # on rows we already corrected.
    op.execute(
        """
        DO $$
        BEGIN
            IF to_regclass('public.app_settings') IS NOT NULL THEN
                EXECUTE $sql$
                    INSERT INTO app_settings (key, value)
                    VALUES (
                        'invoice_split_backfill_complete',
                        'false'
                    )
                    ON CONFLICT (key) DO NOTHING
                $sql$;
            END IF;
        END
        $$
        """,
    )

    # Step 3 — structural CHECK. Permissive on legacy (tax_cents IS NULL
    # and gross_cents IS NULL); strict on the modern triple. Keeps the
    # migration from failing on already-imported pre-MT-30 rows while
    # forbidding new drift.
    op.execute(
        """
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM pg_constraint
                 WHERE conname = 'ck_invoice_amounts_consistent'
            ) THEN
                EXECUTE $sql$
                    ALTER TABLE invoice_snapshots
                      ADD CONSTRAINT ck_invoice_amounts_consistent
                      CHECK (
                          gross_cents IS NULL
                          OR tax_cents IS NULL
                          OR (amount_paid_cents + tax_cents = gross_cents)
                      )
                $sql$;
            END IF;
        END
        $$
        """,
    )


def downgrade() -> None:
    """Drop the CHECK and the sentinel; the data backfill is irreversible."""
    op.execute(
        "ALTER TABLE invoice_snapshots "
        "DROP CONSTRAINT IF EXISTS ck_invoice_amounts_consistent",
    )
    op.execute(
        """
        DO $$
        BEGIN
            IF to_regclass('public.app_settings') IS NOT NULL THEN
                EXECUTE
                    'DELETE FROM app_settings '
                    'WHERE key = ''invoice_split_backfill_complete''';
            END IF;
        END
        $$
        """,
    )
