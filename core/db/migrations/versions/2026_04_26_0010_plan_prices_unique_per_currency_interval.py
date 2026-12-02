"""MT-148: replace ``plan_prices`` partial-unique with full per-currency key.

Revision ID: 2026_04_26_0010
Revises:    2026_04_26_0009
Create Date: 2026-04-26

Today's index is

    CREATE UNIQUE INDEX uq_plan_prices_active
      ON plan_prices (plan) WHERE active = TRUE;

The MT-09 amendment 3 (provider-agnostic billing, multi-currency)
correctly modelled ``currency``, ``interval`` and ``provider`` columns
on ``plan_prices`` but the partial-unique forgot all three. The first
non-USD or non-monthly active price collides with the existing row →
checkout 500s for the new market, or the operator works around by
flipping the existing row's ``active=false``, which silently breaks the
USD checkout's ``WHERE active = TRUE`` lookup.

Replace the index with a four-column key

    UNIQUE (plan, currency, interval, provider) WHERE active = TRUE

so two rows with different (plan, currency) pairs may both be active
simultaneously. The route-layer fix to require an explicit
``(plan, currency, interval)`` triple is shipped alongside in the same
wave (route code, not migration).

Also installs an ISO-4217 CHECK on ``currency`` and a closed-set CHECK
on ``interval`` so future drift is caught at the DB layer.
"""

from __future__ import annotations

from alembic import op

revision = "2026_04_26_0010"
down_revision = "2026_04_26_0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Drop the per-plan partial-unique; install the four-column key."""
    op.execute("DROP INDEX IF EXISTS uq_plan_prices_active")
    op.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS uq_plan_prices_active
          ON plan_prices (plan, currency, interval, provider)
          WHERE active = TRUE
        """,
    )

    # Closed-set CHECK on interval (today only 'month'; 'year' coming).
    op.execute(
        """
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM pg_constraint
                 WHERE conname = 'ck_plan_prices_interval'
            ) THEN
                EXECUTE $sql$
                    ALTER TABLE plan_prices
                      ADD CONSTRAINT ck_plan_prices_interval
                      CHECK (interval IN ('month','year'))
                $sql$;
            END IF;
        END
        $$
        """,
    )

    # ISO-4217 CHECK on currency. Three uppercase letters; the LS catalog
    # only emits 'USD' / 'EUR' / 'ILS' / 'GBP' today but anything in this
    # shape is valid.
    op.execute(
        """
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM pg_constraint
                 WHERE conname = 'ck_plan_prices_currency_iso4217'
            ) THEN
                EXECUTE $sql$
                    ALTER TABLE plan_prices
                      ADD CONSTRAINT ck_plan_prices_currency_iso4217
                      CHECK (currency ~ '^[A-Z]{3}$')
                $sql$;
            END IF;
        END
        $$
        """,
    )


def downgrade() -> None:
    """Restore the per-plan partial-unique (revert MT-148)."""
    op.execute(
        "ALTER TABLE plan_prices "
        "DROP CONSTRAINT IF EXISTS ck_plan_prices_currency_iso4217",
    )
    op.execute(
        "ALTER TABLE plan_prices DROP CONSTRAINT IF EXISTS ck_plan_prices_interval",
    )
    op.execute("DROP INDEX IF EXISTS uq_plan_prices_active")
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_plan_prices_active "
        "ON plan_prices (plan) WHERE active = TRUE",
    )
