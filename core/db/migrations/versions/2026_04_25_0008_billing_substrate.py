"""MT-09: Lemon Squeezy billing substrate (snapshots + webhook inbox).

Revision ID: 2026_04_25_0008
Revises:    2026_04_25_0006
Create Date: 2026-04-25

Wave 4-2 / MT-09 — self-serve billing for HireEx via Lemon Squeezy
(Merchant of Record, supports Israeli founders without a US/UK/EU
entity; see ticket amendment 2026-04-25-c).

Ports the table shapes from Kreon's ``004_billing_substrate_foundation``
and ``006_outbox_events_and_webhook_inbox`` migrations, renaming
``org_id`` → ``user_id`` (HireEx is single-tenant per user) and trimming
fields the v1 surface does not need (pricing books, plans table —
HireEx's plan slugs live in ``core.billing.plans:DEFAULT_PLANS``).

Strict additive: no ``DROP``s in :func:`upgrade`. Snapshot tables are
the immutable audit log feeding finance / reconciliation; the runtime
``users.plan`` column (MT-08) remains the live source of truth.
``downgrade`` tears the new artefacts down — billing snapshots are
audit telemetry, dropping is acceptable on rollback (no corpus loss).

Per ticket footnote #4 the orchestrator may re-point ``down_revision``
to ``2026_04_25_0007`` at integration if MT-07 ships first; the
operator owns the chain stitch.
"""

from __future__ import annotations

from alembic import op

revision = "2026_04_25_0008"
# Re-pointed at integration: MT-07 (0007) shipped first; this chains
# behind it to keep the linear `0001 → 0002 → … → 0008` order.
down_revision = "2026_04_25_0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create the six new billing-substrate tables (additive only)."""
    # 1. ``billing_accounts`` — 1:1 with ``users``. The ``provider``
    #    column lets us pivot to native Stripe later (post-Atlas LLC)
    #    without renaming the table; ``external_customer_id`` mirrors
    #    ``users.billing_customer_id`` for join-free reconciliation.
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS billing_accounts (
            id                    UUID PRIMARY KEY
                                       DEFAULT gen_random_uuid(),
            user_id               UUID NOT NULL UNIQUE
                                       REFERENCES users (id)
                                       ON DELETE CASCADE,
            provider              TEXT NOT NULL DEFAULT 'lemonsqueezy',
            external_customer_id  TEXT,
            status                TEXT NOT NULL DEFAULT 'active',
            presentment_currency  TEXT NOT NULL DEFAULT 'USD',
            metadata_json         JSONB NOT NULL DEFAULT '{}'::jsonb,
            created_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at            TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """,
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_billing_accounts_provider_cust "
        "ON billing_accounts (provider, external_customer_id)",
    )

    # 2. ``subscription_snapshots`` — append-only history. Each LS
    #    ``subscription_*`` event lands one row; the latest row per
    #    ``user_id`` is the current state, but the column on ``users``
    #    is what gating reads.
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS subscription_snapshots (
            id                       UUID PRIMARY KEY
                                          DEFAULT gen_random_uuid(),
            user_id                  UUID NOT NULL
                                          REFERENCES users (id)
                                          ON DELETE CASCADE,
            external_subscription_id TEXT,
            plan                     TEXT NOT NULL,
            status                   TEXT NOT NULL,
            current_period_start     TIMESTAMPTZ,
            current_period_end       TIMESTAMPTZ,
            cancel_at_period_end     BOOLEAN NOT NULL DEFAULT FALSE,
            raw_event_id             TEXT,
            metadata_json            JSONB NOT NULL DEFAULT '{}'::jsonb,
            captured_at              TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """,
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_sub_snapshots_user_captured "
        "ON subscription_snapshots (user_id, captured_at DESC)",
    )

    # 3. ``entitlement_snapshots`` — derived feature matrix per cycle.
    #    The runtime entitlement check still goes through
    #    :mod:`core.billing.features`; this table is the audit copy so
    #    a "what did this user have on date X?" query is one SQL away.
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS entitlement_snapshots (
            id             UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            user_id        UUID NOT NULL
                                REFERENCES users (id) ON DELETE CASCADE,
            plan           TEXT NOT NULL,
            features_json  JSONB NOT NULL DEFAULT '{}'::jsonb,
            captured_at    TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """,
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_ent_snapshots_user_captured "
        "ON entitlement_snapshots (user_id, captured_at DESC)",
    )

    # 4. ``invoice_snapshots`` — one row per LS invoice. Used for
    #    finance reporting and the customer's billing history view.
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS invoice_snapshots (
            id                   UUID PRIMARY KEY
                                      DEFAULT gen_random_uuid(),
            user_id              UUID NOT NULL
                                      REFERENCES users (id)
                                      ON DELETE CASCADE,
            external_invoice_id  TEXT,
            amount_due_cents     INTEGER NOT NULL DEFAULT 0,
            amount_paid_cents    INTEGER NOT NULL DEFAULT 0,
            currency             TEXT NOT NULL DEFAULT 'USD',
            status               TEXT NOT NULL,
            hosted_invoice_url   TEXT,
            metadata_json        JSONB NOT NULL DEFAULT '{}'::jsonb,
            captured_at          TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """,
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_invoice_snapshots_user_captured "
        "ON invoice_snapshots (user_id, captured_at DESC)",
    )

    # 5. ``plan_prices`` — one row per (plan, active=true) tuple. The
    #    seed script (``scripts/seed_lemonsqueezy.py``) writes the LS
    #    variant IDs here so the checkout endpoint can map ``plan`` →
    #    ``external_price_id`` without a second LS round-trip per click.
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS plan_prices (
            id                   UUID PRIMARY KEY
                                      DEFAULT gen_random_uuid(),
            plan                 TEXT NOT NULL,
            provider             TEXT NOT NULL DEFAULT 'lemonsqueezy',
            external_product_id  TEXT,
            external_price_id    TEXT NOT NULL,
            currency             TEXT NOT NULL DEFAULT 'USD',
            amount_cents         INTEGER NOT NULL,
            interval             TEXT NOT NULL DEFAULT 'month',
            active               BOOLEAN NOT NULL DEFAULT TRUE,
            created_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at           TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """,
    )
    # Partial unique on (plan, active=true): the ticket's invariant
    # "never two active prices for one plan". Multiple inactive rows
    # are allowed (price-history audit trail).
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_plan_prices_active "
        "ON plan_prices (plan) WHERE active = TRUE",
    )

    # 6. ``webhook_inbox`` — outbox/inbox idempotency for at-least-once
    #    LS webhook delivery. ``(provider, event_id)`` UNIQUE means a
    #    re-delivered event is a no-op INSERT and the route returns
    #    200 immediately. ``error`` + ``attempts`` carry retry
    #    bookkeeping for the MT-13 reconcile sweep.
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS webhook_inbox (
            id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            provider      TEXT NOT NULL,
            event_id      TEXT NOT NULL,
            kind          TEXT,
            payload       JSONB NOT NULL DEFAULT '{}'::jsonb,
            received_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
            processed_at  TIMESTAMPTZ,
            error         TEXT,
            attempts      INTEGER NOT NULL DEFAULT 0
        )
        """,
    )
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_webhook_inbox_provider_event "
        "ON webhook_inbox (provider, event_id)",
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_webhook_inbox_received "
        "ON webhook_inbox (received_at DESC)",
    )


def downgrade() -> None:
    """Tear down the six tables (audit-only; no corpus loss)."""
    op.execute("DROP INDEX IF EXISTS idx_webhook_inbox_received")
    op.execute("DROP INDEX IF EXISTS uq_webhook_inbox_provider_event")
    op.execute("DROP TABLE IF EXISTS webhook_inbox")

    op.execute("DROP INDEX IF EXISTS uq_plan_prices_active")
    op.execute("DROP TABLE IF EXISTS plan_prices")

    op.execute("DROP INDEX IF EXISTS idx_invoice_snapshots_user_captured")
    op.execute("DROP TABLE IF EXISTS invoice_snapshots")

    op.execute("DROP INDEX IF EXISTS idx_ent_snapshots_user_captured")
    op.execute("DROP TABLE IF EXISTS entitlement_snapshots")

    op.execute("DROP INDEX IF EXISTS idx_sub_snapshots_user_captured")
    op.execute("DROP TABLE IF EXISTS subscription_snapshots")

    op.execute("DROP INDEX IF EXISTS idx_billing_accounts_provider_cust")
    op.execute("DROP TABLE IF EXISTS billing_accounts")
