"""MT-132 + MT-137: Resync ``pricing_config`` seed; harden admin audit actor.

Revision ID: 2026_04_26_0015
Revises:    2026_04_26_0014
Create Date: 2026-04-26

Two related fixes:

1. MT-132 — re-sync ``pricing_config`` rows whose values were seeded
   from an older draft of ``DEFAULT_PLANS``. Only touches columns
   whose value diverges from the current ``DEFAULT_PLANS`` AND whose
   ``updated_by`` is NULL (i.e. the operator hasn't edited the row).
2. MT-137 — audit trails (``admin_audit`` + ``pricing_config_audit``)
   now persist the actor's email as immutable text. The previous FK
   with ``ON DELETE SET NULL`` nulled the actor reference whenever an
   ultra-admin row was hard-deleted, breaking the "who did what"
   audit guarantee.

Both pieces ride together because they touch the same admin substrate
and are deployed in the same wave.
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "2026_04_26_0015"
down_revision = "2026_04_26_0014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Run both the pricing resync and the audit-actor hardening."""
    # ------------------------------------------------------------------
    # Part 1 — MT-132: pricing_config seed resync
    # ------------------------------------------------------------------
    # Only touch rows the operator has not edited (``updated_by IS NULL``).
    # Matches DEFAULT_PLANS in core/billing/plans.py; prices stay 0
    # (operator-set).
    op.execute(
        """
        UPDATE pricing_config
           SET price_cents = 0,
               queries_max = 1,
               runs_per_day = 1,
               ranked_jobs_per_day = 3,
               agents = FALSE,
               advanced_edit = 'false',
               retention_days = 7,
               monthly_credit_cents = 0
         WHERE slug = 'free' AND updated_by IS NULL
        """,
    )
    op.execute(
        """
        UPDATE pricing_config
           SET price_cents = 0,
               queries_max = 3,
               runs_per_day = 2,
               ranked_jobs_per_day = 30,
               agents = FALSE,
               advanced_edit = 'partial',
               retention_days = 30,
               monthly_credit_cents = 500
         WHERE slug = 'plus' AND updated_by IS NULL
        """,
    )
    op.execute(
        """
        UPDATE pricing_config
           SET price_cents = 0,
               queries_max = NULL,
               runs_per_day = 4,
               ranked_jobs_per_day = NULL,
               agents = TRUE,
               advanced_edit = 'true',
               retention_days = 180,
               monthly_credit_cents = 2500
         WHERE slug = 'pro' AND updated_by IS NULL
        """,
    )

    # ------------------------------------------------------------------
    # Part 2 — MT-137: audit actor hardening (admin_audit)
    # ------------------------------------------------------------------
    # Add ``actor_email`` (immutable text). Initially nullable for the
    # backfill, then promoted to NOT NULL with a tombstone for orphan rows.
    op.add_column(
        "admin_audit",
        sa.Column("actor_email", sa.Text(), nullable=True),
    )
    # Backfill from joined users row.
    op.execute(
        """
        UPDATE admin_audit AS a
           SET actor_email = u.email::text
          FROM users AS u
         WHERE a.actor_user_id = u.id
           AND a.actor_email IS NULL
        """,
    )
    # Any rows whose actor was already nulled out (FK SET NULL fired) get
    # the tombstone marker. This is the cohort the previous schema lost.
    op.execute(
        """
        UPDATE admin_audit
           SET actor_email = '<unknown>'
         WHERE actor_email IS NULL
        """,
    )
    op.alter_column("admin_audit", "actor_email", nullable=False)

    # Drop the FK so a future hard-delete cannot null the column.
    # Postgres assigns the FK a constraint name automatically; we look it
    # up via information_schema to keep the migration name-agnostic.
    op.execute(
        """
        DO $$
        DECLARE
            cname TEXT;
        BEGIN
            SELECT con.conname INTO cname
              FROM pg_constraint AS con
              JOIN pg_class AS rel ON rel.oid = con.conrelid
             WHERE rel.relname = 'admin_audit'
               AND con.contype = 'f'
               AND con.conkey = (
                   SELECT array_agg(att.attnum::int2 ORDER BY att.attnum)
                     FROM pg_attribute AS att
                    WHERE att.attrelid = rel.oid
                      AND att.attname = 'actor_user_id'
               )
             LIMIT 1;
            IF cname IS NOT NULL THEN
                EXECUTE 'ALTER TABLE admin_audit DROP CONSTRAINT ' || quote_ident(cname);
            END IF;
        END $$;
        """,
    )

    # ------------------------------------------------------------------
    # Same shape for pricing_config_audit
    # ------------------------------------------------------------------
    op.add_column(
        "pricing_config_audit",
        sa.Column("actor_email", sa.Text(), nullable=True),
    )
    op.execute(
        """
        UPDATE pricing_config_audit AS a
           SET actor_email = u.email::text
          FROM users AS u
         WHERE a.changed_by = u.id
           AND a.actor_email IS NULL
        """,
    )
    op.execute(
        """
        UPDATE pricing_config_audit
           SET actor_email = '<unknown>'
         WHERE actor_email IS NULL
        """,
    )
    op.alter_column("pricing_config_audit", "actor_email", nullable=False)
    op.execute(
        """
        DO $$
        DECLARE
            cname TEXT;
        BEGIN
            SELECT con.conname INTO cname
              FROM pg_constraint AS con
              JOIN pg_class AS rel ON rel.oid = con.conrelid
             WHERE rel.relname = 'pricing_config_audit'
               AND con.contype = 'f'
               AND con.conkey = (
                   SELECT array_agg(att.attnum::int2 ORDER BY att.attnum)
                     FROM pg_attribute AS att
                    WHERE att.attrelid = rel.oid
                      AND att.attname = 'changed_by'
               )
             LIMIT 1;
            IF cname IS NOT NULL THEN
                EXECUTE 'ALTER TABLE pricing_config_audit DROP CONSTRAINT '
                        || quote_ident(cname);
            END IF;
        END $$;
        """,
    )


def downgrade() -> None:
    """Reverse the column additions; pricing values stay re-synced."""
    op.drop_column("pricing_config_audit", "actor_email")
    op.drop_column("admin_audit", "actor_email")
    # FK reinstatement is intentionally omitted — the constraint was a
    # bug (data-loss vector) and we do not want to recreate it.
    # Pricing rows stay at the corrected values; the operator can edit
    # via the admin UI if a downgrade is required.
