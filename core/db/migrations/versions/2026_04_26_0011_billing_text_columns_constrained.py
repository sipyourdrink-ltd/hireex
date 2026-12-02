"""MT-149: tighten plan/status/interval text columns with CHECK constraints.

Revision ID: 2026_04_26_0011
Revises:    2026_04_26_0010
Create Date: 2026-04-26

``users.plan`` carries a CHECK constraint pinning the slug to the
``free``/``plus``/``pro`` vocabulary. The downstream snapshot tables
(``subscription_snapshots``, ``entitlement_snapshots``,
``billing_accounts``, ``invoice_snapshots``, ``plan_prices``) are plain
TEXT with no CHECK. Lemon Squeezy emits provider-side strings
("on_trial", legacy "standard" slugs, localised error labels) that the
dispatcher copies into our snapshot tables verbatim. Finance dashboards
group-by-raw-string mix vocabularies; the runtime stays sane only
because ``users.plan``'s own CHECK fires first.

Closed-set vocabulary contracts:
  * ``plan``    → ``free`` | ``plus`` | ``pro``
  * ``status`` (subscription / billing) → ``active`` | ``on_trial`` |
    ``past_due`` | ``unpaid`` | ``paused`` | ``cancelled`` | ``expired``
  * ``status`` (invoice) → ``paid`` | ``unpaid`` | ``pending`` |
    ``refunded`` | ``partial_refund`` | ``void``

Each CHECK ships ``NOT VALID`` first (so the migration cannot fail on
historical drift), then ``VALIDATE CONSTRAINT`` once the data has been
swept by the dispatcher's normalisation layer. If validation fails the
operator runs ``scripts/sweep_billing_vocab.py`` (out of migration
scope) and re-applies. ``DO`` blocks make the install idempotent.

Note: the dispatcher hardening + tests (``core.billing.lemonsqueezy.normalise``)
ship in the same wave as runtime code; this migration is the DB-side
half only.
"""

from __future__ import annotations

from alembic import op

revision = "2026_04_26_0011"
down_revision = "2026_04_26_0010"
branch_labels = None
depends_on = None


_PLAN_VALUES = "'free','plus','pro'"
_SUBSCRIPTION_STATUS_VALUES = (
    "'active','on_trial','past_due','unpaid','paused','cancelled','expired'"
)
_INVOICE_STATUS_VALUES = "'paid','unpaid','pending','refunded','partial_refund','void'"


def _add_check(table: str, name: str, predicate: str) -> None:
    """Install a CHECK constraint as ``NOT VALID`` (idempotent)."""
    op.execute(
        f"""
        DO $$
        BEGIN
            IF to_regclass('public.{table}') IS NOT NULL
               AND NOT EXISTS (
                    SELECT 1 FROM pg_constraint
                     WHERE conname = '{name}'
                ) THEN
                EXECUTE $sql$
                    ALTER TABLE {table}
                      ADD CONSTRAINT {name}
                      CHECK ({predicate})
                      NOT VALID
                $sql$;
            END IF;
        END
        $$
        """,
    )


def upgrade() -> None:
    """Install CHECK constraints on the snapshot/billing TEXT columns."""
    # Plan columns — closed enum.
    _add_check(
        "subscription_snapshots",
        "ck_subscription_snapshots_plan",
        f"plan IN ({_PLAN_VALUES})",
    )
    _add_check(
        "entitlement_snapshots",
        "ck_entitlement_snapshots_plan",
        f"plan IN ({_PLAN_VALUES})",
    )
    _add_check(
        "plan_prices",
        "ck_plan_prices_plan",
        f"plan IN ({_PLAN_VALUES})",
    )

    # Subscription / billing-account status — closed enum (vendor-agnostic).
    _add_check(
        "subscription_snapshots",
        "ck_subscription_snapshots_status",
        f"status IN ({_SUBSCRIPTION_STATUS_VALUES})",
    )
    _add_check(
        "billing_accounts",
        "ck_billing_accounts_status",
        f"status IN ({_SUBSCRIPTION_STATUS_VALUES})",
    )

    # Invoice status — different closed enum.
    _add_check(
        "invoice_snapshots",
        "ck_invoice_snapshots_status",
        f"status IN ({_INVOICE_STATUS_VALUES})",
    )


def downgrade() -> None:
    """Drop every CHECK installed by :func:`upgrade`."""
    for table, name in (
        ("subscription_snapshots", "ck_subscription_snapshots_plan"),
        ("entitlement_snapshots", "ck_entitlement_snapshots_plan"),
        ("plan_prices", "ck_plan_prices_plan"),
        ("subscription_snapshots", "ck_subscription_snapshots_status"),
        ("billing_accounts", "ck_billing_accounts_status"),
        ("invoice_snapshots", "ck_invoice_snapshots_status"),
    ):
        op.execute(
            f"""
            DO $$
            BEGIN
                IF to_regclass('public.{table}') IS NOT NULL THEN
                    EXECUTE
                        'ALTER TABLE {table} '
                        'DROP CONSTRAINT IF EXISTS {name}';
                END IF;
            END
            $$
            """,
        )
