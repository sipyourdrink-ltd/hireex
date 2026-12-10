"""Plans, entitlements, wallet ledger, signed webhooks, and referrals.

Revision ID: 0014_billing
Revises: 0013_auth
Create Date: 2026-12-08

Adds the optional commercial layer. Nothing here charges a card or talks to a
provider by itself: ``billing_plans`` starts empty, so billing is disabled until
an operator publishes plan rows and supplies provider credentials through
configuration.

* ``billing_plans`` is the operator-owned plan matrix: price, included monthly
  credit, currency, interval, provider variant and entitlement document.
* ``billing_accounts`` holds one row per user with the current plan and
  provider identifiers.
* ``billing_ledger`` is the append-only money record. ``bucket`` separates plan
  credit from purchased wallet credit; ``amount_cents`` is signed. A partial
  unique index on ``(user_id, reference)`` makes grants, orders, refunds and
  usage charges idempotent.
* ``billing_webhook_events`` stores processed provider events by event id so a
  replayed delivery is acknowledged without applying it twice.
* ``referral_codes`` / ``referral_redemptions`` record referrals. No credit is
  paid unless the operator configures a payout amount.

Row-level security: user rows are visible only to their owner. Public pricing
reads plans; the webhook handler runs with the transaction-local
``app.billing_worker='1'`` capability stamp that is set by application code
only after the request signature has been verified. Administrators use the
``app.current_user_role`` stamp from ``0013_auth``.

Downgrade removes every table, policy and grant this revision created.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0014_billing"
down_revision: str | None = "0013_auth"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "hireex_app"
CURRENT_USER = "NULLIF(current_setting('app.current_user_id', true), '')::uuid"
CURRENT_ROLE = "NULLIF(current_setting('app.current_user_role', true), '')"
IS_ADMIN = f"{CURRENT_ROLE} IN ('owner', 'admin')"
WORKER = "current_setting('app.billing_worker', true) = '1'"
OWNER_OR_WORKER = f"(user_id = {CURRENT_USER} OR {WORKER})"


def upgrade() -> None:
    op.create_table(
        "billing_plans",
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), server_default=sa.text("''"), nullable=False),
        sa.Column("price_cents", sa.BigInteger(), nullable=False),
        sa.Column("credit_cents", sa.BigInteger(), nullable=False),
        sa.Column(
            "currency",
            sa.String(length=3),
            server_default=sa.text("'USD'"),
            nullable=False,
        ),
        sa.Column("interval", sa.String(length=8), nullable=False),
        sa.Column("features", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("limits", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("provider_variant_id", sa.Text(), nullable=True),
        sa.Column(
            "active", sa.Boolean(), server_default=sa.text("true"), nullable=False
        ),
        sa.Column(
            "sort_order", sa.Integer(), server_default=sa.text("0"), nullable=False
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("price_cents >= 0", name="billing_plans_price_check"),
        sa.CheckConstraint("credit_cents >= 0", name="billing_plans_credit_check"),
        sa.CheckConstraint(
            "interval IN ('month', 'quarter')", name="billing_plans_interval_check"
        ),
        sa.CheckConstraint(
            "jsonb_typeof(features) = 'array'", name="billing_plans_features_check"
        ),
        sa.CheckConstraint(
            "jsonb_typeof(limits) = 'object'", name="billing_plans_limits_check"
        ),
        sa.PrimaryKeyConstraint("key", name="billing_plans_pkey"),
    )

    op.create_table(
        "billing_accounts",
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("plan_key", sa.Text(), nullable=True),
        sa.Column(
            "status",
            sa.String(length=16),
            server_default=sa.text("'none'"),
            nullable=False,
        ),
        sa.Column("provider_customer_id", sa.Text(), nullable=True),
        sa.Column("provider_subscription_id", sa.Text(), nullable=True),
        sa.Column("period_start", sa.DateTime(timezone=True), nullable=True),
        sa.Column("period_end", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN ('none', 'active', 'past_due', 'canceled')",
            name="billing_accounts_status_check",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="billing_accounts_user_id_fkey",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("user_id", name="billing_accounts_pkey"),
        sa.UniqueConstraint(
            "provider_subscription_id",
            name="billing_accounts_provider_subscription_key",
        ),
    )

    op.create_table(
        "billing_ledger",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("bucket", sa.String(length=8), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("amount_cents", sa.BigInteger(), nullable=False),
        sa.Column("reference", sa.Text(), nullable=True),
        sa.Column("description", sa.Text(), server_default=sa.text("''"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "bucket IN ('credit', 'wallet')", name="billing_ledger_bucket_check"
        ),
        sa.CheckConstraint(
            "kind IN ('grant', 'topup', 'usage', 'refund', 'referral', 'adjustment')",
            name="billing_ledger_kind_check",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="billing_ledger_user_id_fkey",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="billing_ledger_pkey"),
    )
    op.create_index(
        "billing_ledger_user_created_idx", "billing_ledger", ["user_id", "created_at"]
    )
    op.create_index(
        "billing_ledger_user_reference_key",
        "billing_ledger",
        ["user_id", "reference"],
        unique=True,
        postgresql_where=sa.text("reference IS NOT NULL"),
    )

    op.create_table(
        "billing_webhook_events",
        sa.Column("event_id", sa.Text(), nullable=False),
        sa.Column("provider", sa.Text(), nullable=False),
        sa.Column("event_name", sa.Text(), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "received_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("event_id", name="billing_webhook_events_pkey"),
    )
    op.create_index(
        "billing_webhook_events_received_idx",
        "billing_webhook_events",
        ["received_at"],
    )

    op.create_table(
        "referral_codes",
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("code", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="referral_codes_user_id_fkey",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("user_id", name="referral_codes_pkey"),
        sa.UniqueConstraint("code", name="referral_codes_code_key"),
    )

    op.create_table(
        "referral_redemptions",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("code", sa.Text(), nullable=False),
        sa.Column("referrer_user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("referred_user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "payout_cents", sa.BigInteger(), server_default=sa.text("0"), nullable=False
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "payout_cents >= 0", name="referral_redemptions_payout_check"
        ),
        sa.ForeignKeyConstraint(
            ["referrer_user_id"],
            ["users.id"],
            name="referral_redemptions_referrer_fkey",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["referred_user_id"],
            ["users.id"],
            name="referral_redemptions_referred_fkey",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="referral_redemptions_pkey"),
        sa.UniqueConstraint(
            "referred_user_id", name="referral_redemptions_referred_key"
        ),
    )

    for table in (
        "billing_plans",
        "billing_accounts",
        "billing_ledger",
        "billing_webhook_events",
        "referral_codes",
        "referral_redemptions",
    ):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")

    op.execute(
        "CREATE POLICY billing_plans_public_read ON billing_plans FOR SELECT USING (true)"
    )
    # The webhook handler must resolve the affected account after verifying its
    # signature; it runs with the worker stamp, never with a user identity.
    op.execute(
        f"CREATE POLICY users_billing_worker_read ON users FOR SELECT USING ({WORKER})"
    )
    op.execute(
        f"CREATE POLICY billing_plans_admin ON billing_plans FOR ALL USING ({IS_ADMIN}) "
        f"WITH CHECK ({IS_ADMIN})"
    )

    for table in ("billing_accounts", "billing_ledger"):
        op.execute(
            f"CREATE POLICY {table}_owner ON {table} FOR ALL "
            f"USING ({OWNER_OR_WORKER}) WITH CHECK ({OWNER_OR_WORKER})"
        )
        op.execute(
            f"CREATE POLICY {table}_admin_read ON {table} FOR SELECT USING ({IS_ADMIN})"
        )

    op.execute(
        f"CREATE POLICY billing_webhook_events_worker ON billing_webhook_events "
        f"FOR ALL USING ({WORKER}) WITH CHECK ({WORKER})"
    )
    op.execute(
        f"CREATE POLICY billing_webhook_events_admin ON billing_webhook_events "
        f"FOR SELECT USING ({IS_ADMIN})"
    )

    op.execute(
        "CREATE POLICY referral_codes_public_read ON referral_codes FOR SELECT USING (true)"
    )
    op.execute(
        f"CREATE POLICY referral_codes_owner ON referral_codes FOR INSERT "
        f"WITH CHECK (user_id = {CURRENT_USER})"
    )
    op.execute(
        f"CREATE POLICY referral_redemptions_owner ON referral_redemptions FOR ALL "
        f"USING (referred_user_id = {CURRENT_USER} OR referrer_user_id = {CURRENT_USER} "
        f"OR {WORKER}) "
        f"WITH CHECK (referred_user_id = {CURRENT_USER} OR {WORKER})"
    )
    op.execute(
        f"CREATE POLICY referral_redemptions_admin ON referral_redemptions "
        f"FOR SELECT USING ({IS_ADMIN})"
    )

    op.execute(f"GRANT SELECT, INSERT, UPDATE ON billing_plans TO {APP_ROLE}")
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON billing_accounts TO {APP_ROLE}")
    op.execute(f"GRANT SELECT, INSERT ON billing_ledger TO {APP_ROLE}")
    op.execute(f"GRANT SELECT, INSERT ON billing_webhook_events TO {APP_ROLE}")
    op.execute(f"GRANT SELECT, INSERT ON referral_codes TO {APP_ROLE}")
    op.execute(f"GRANT SELECT, INSERT ON referral_redemptions TO {APP_ROLE}")


POLICIES: tuple[tuple[str, str], ...] = (
    ("users", "users_billing_worker_read"),
    ("billing_plans", "billing_plans_public_read"),
    ("billing_plans", "billing_plans_admin"),
    ("billing_accounts", "billing_accounts_owner"),
    ("billing_accounts", "billing_accounts_admin_read"),
    ("billing_ledger", "billing_ledger_owner"),
    ("billing_ledger", "billing_ledger_admin_read"),
    ("billing_webhook_events", "billing_webhook_events_worker"),
    ("billing_webhook_events", "billing_webhook_events_admin"),
    ("referral_codes", "referral_codes_public_read"),
    ("referral_codes", "referral_codes_owner"),
    ("referral_redemptions", "referral_redemptions_owner"),
    ("referral_redemptions", "referral_redemptions_admin"),
)


def downgrade() -> None:
    for table, policy in POLICIES:
        op.execute(f"DROP POLICY IF EXISTS {policy} ON {table}")

    op.drop_table("referral_redemptions")
    op.drop_table("referral_codes")
    op.drop_index(
        "billing_webhook_events_received_idx", table_name="billing_webhook_events"
    )
    op.drop_table("billing_webhook_events")
    op.drop_index("billing_ledger_user_reference_key", table_name="billing_ledger")
    op.drop_index("billing_ledger_user_created_idx", table_name="billing_ledger")
    op.drop_table("billing_ledger")
    op.drop_table("billing_accounts")
    op.drop_table("billing_plans")
