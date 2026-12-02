"""MT-40 Wave 1+2: invitation revoke edge + pricing_config table.

Revision ID: 2026_04_25_0016
Revises:    2026_04_25_0015
Create Date: 2026-04-25

Changes
-------
1. Widens the ``pending_invitations.status`` CHECK constraint to include
   ``'revoked'`` so the service can flip approved rows back without
   deleting the audit trail.
2. Adds ``pricing_config`` — operator-editable plan overrides stored as
   flat columns (not JSONB) for typed queries. Seeded from DEFAULT_PLANS.
   ``core.billing.plans.get_plan`` merges a row on top of DEFAULT_PLANS
   at runtime; if the table is empty the constant wins (boot safety).
"""

from __future__ import annotations

from alembic import op

# Alembic identifiers — do NOT change after the migration lands in prod.
revision = "2026_04_25_0016"
down_revision = "2026_04_25_0015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 1. Drop the old CHECK, add the new one that includes 'revoked'.
    #    PostgreSQL has no ALTER CONSTRAINT — we must drop + add.
    op.execute(
        "ALTER TABLE pending_invitations "
        "DROP CONSTRAINT IF EXISTS pending_invitations_status_check",
    )
    op.execute(
        "ALTER TABLE pending_invitations "
        "ADD CONSTRAINT pending_invitations_status_check "
        "CHECK (status IN ('pending', 'approved', 'rejected', 'spam', 'revoked'))",
    )

    # 2. pricing_config: one row per plan slug, operator-editable.
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS pricing_config (
            slug                    TEXT PRIMARY KEY,
            price_cents             INTEGER NOT NULL CHECK (price_cents >= 0),
            queries_max             INTEGER,
            runs_per_day            INTEGER NOT NULL CHECK (runs_per_day >= 1),
            ranked_jobs_per_day     INTEGER,
            agents                  BOOLEAN NOT NULL DEFAULT FALSE,
            advanced_edit           TEXT NOT NULL DEFAULT 'false'
                                      CHECK (advanced_edit IN ('true', 'false', 'partial')),
            retention_days          INTEGER NOT NULL CHECK (retention_days >= 1),
            monthly_credit_cents    INTEGER NOT NULL CHECK (monthly_credit_cents >= 0),
            plus_pro_taster_quota   INTEGER CHECK (plus_pro_taster_quota >= 0),
            updated_at              TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_by              UUID REFERENCES users (id) ON DELETE SET NULL
        )
        """,
    )

    # Seed from DEFAULT_PLANS so the operator sees current values on
    # first visit rather than an empty table. Prices are seeded as 0;
    # the operator sets real prices in the admin pricing tab.
    op.execute(
        """
        INSERT INTO pricing_config
            (slug, price_cents, queries_max, runs_per_day,
             ranked_jobs_per_day, agents, advanced_edit,
             retention_days, monthly_credit_cents)
        VALUES
            ('free',  0,    1,    1, 20,   false, 'false',   7,   0),
            ('plus',  0,    3,    2, 30,   false, 'partial', 30,  500),
            ('pro',   0,    NULL, 4, NULL, true,  'true',    180, 2500)
        ON CONFLICT (slug) DO NOTHING
        """,
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS pricing_config")
    op.execute(
        "ALTER TABLE pending_invitations "
        "DROP CONSTRAINT IF EXISTS pending_invitations_status_check",
    )
    op.execute(
        "ALTER TABLE pending_invitations "
        "ADD CONSTRAINT pending_invitations_status_check "
        "CHECK (status IN ('pending', 'approved', 'rejected', 'spam'))",
    )
