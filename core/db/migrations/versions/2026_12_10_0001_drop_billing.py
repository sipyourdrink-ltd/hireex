"""Drop the billing tables and the plan columns of ``users``.

Revision ID: 2026_12_10_0001
Revises:    2026_12_03_0005
Create Date: 2026-12-10

The code no longer has plans, checkout or payment webhooks: every user
gets the same limits (``core/limits.py``). This revision removes the
schema that only that code used.

What upgrade removes
--------------------
* Nine tables, with their indexes, constraints, row-level security
  policies, grants and seed rows: ``billing_accounts``,
  ``subscription_snapshots``, ``entitlement_snapshots``,
  ``invoice_snapshots``, ``plan_prices``, ``pricing_config``,
  ``pricing_config_audit``, ``payment_processors`` and
  ``payment_processor_products``.
* Eight ``users`` columns: ``plan``, ``has_nerd_pack``,
  ``nerd_pack_until``, ``billing_customer_id``,
  ``billing_subscription_id``, ``plan_started_at``, ``plan_renews_at``
  and ``payment_grace_until``; the ``ck_users_plan_slug`` CHECK
  constraint; and the indexes ``idx_users_plan_created_at``,
  ``idx_users_payment_grace_until`` and ``ix_users_has_nerd_pack``.

The rows in those tables and the values in those columns are deleted.
Take a backup first if they are still needed.

``webhook_inbox`` is not changed: the mail delivery webhook uses it. Its
``processor_slug`` column and that column's default stay as the baseline
created them.

The tables are dropped without ``CASCADE``, so an object outside this
list that depends on one of them stops the upgrade instead of being
removed silently. Every statement is idempotent.

Downgrade
---------
Recreates the columns, the constraint, the indexes and the nine tables
with the shape, policies, grants and seed rows of ``baseline_0001``.
Deleted data is not restored: every user gets ``plan = 'free'`` and the
tables hold only the seed rows.
"""

from __future__ import annotations

import textwrap
from collections.abc import Iterable

from alembic import op


revision: str = "2026_12_10_0001"
down_revision: str | None = "2026_12_03_0005"
branch_labels = None
depends_on = None


RUNTIME_ROLE = "app_user_login"

# Order matters only for the downgrade: ``payment_processor_products``
# references ``payment_processors``.
_TABLES: tuple[str, ...] = (
    "billing_accounts",
    "subscription_snapshots",
    "entitlement_snapshots",
    "invoice_snapshots",
    "plan_prices",
    "pricing_config",
    "pricing_config_audit",
    "payment_processors",
    "payment_processor_products",
)

_USER_INDEXES: tuple[str, ...] = (
    "idx_users_plan_created_at",
    "idx_users_payment_grace_until",
    "ix_users_has_nerd_pack",
)

_USER_COLUMNS: tuple[tuple[str, str], ...] = (
    ("plan", "text DEFAULT 'free'::text NOT NULL"),
    ("has_nerd_pack", "boolean DEFAULT false NOT NULL"),
    ("nerd_pack_until", "timestamp with time zone"),
    ("billing_customer_id", "text"),
    ("billing_subscription_id", "text"),
    ("plan_started_at", "timestamp with time zone"),
    ("plan_renews_at", "timestamp with time zone"),
    ("payment_grace_until", "timestamp with time zone"),
)

_IS_ADMIN = (
    "(( SELECT current_setting('app.current_user_is_admin'::text, true) "
    "AS current_setting) = 'true'::text)"
)
_IS_OWNER = (
    "(user_id = (NULLIF(( SELECT current_setting('app.current_user_id'::text, true) "
    "AS current_setting), ''::text))::uuid)"
)
_TENANT_PREDICATE = f"({_IS_ADMIN} OR {_IS_OWNER})"
_ADMIN_PREDICATE = (
    "((COALESCE(current_setting('app.current_user_is_admin'::text, true), "
    "'false'::text) = 'true'::text))"
)


def _policies(table: str, kind: str, predicate: str) -> tuple[str, ...]:
    # DROP first so a rerun after a partial downgrade does not fail on an
    # existing policy.
    return (
        f"ALTER TABLE public.{table} ENABLE ROW LEVEL SECURITY",
        f"DROP POLICY IF EXISTS {table}_{kind}_modify ON public.{table}",
        f"CREATE POLICY {table}_{kind}_modify ON public.{table} "
        f"USING {predicate} WITH CHECK {predicate}",
        f"DROP POLICY IF EXISTS {table}_{kind}_select ON public.{table}",
        f"CREATE POLICY {table}_{kind}_select ON public.{table} "
        f"FOR SELECT USING {predicate}",
    )


_RESTORE_USERS: tuple[str, ...] = (
    *(
        f"ALTER TABLE public.users ADD COLUMN IF NOT EXISTS {name} {definition}"
        for name, definition in _USER_COLUMNS
    ),
    "ALTER TABLE public.users DROP CONSTRAINT IF EXISTS ck_users_plan_slug",
    """
        ALTER TABLE public.users
            ADD CONSTRAINT ck_users_plan_slug CHECK ((plan = ANY (ARRAY['free'::text, 'plus'::text, 'pro'::text])))
    """,
    """
        CREATE INDEX IF NOT EXISTS idx_users_plan_created_at
            ON public.users USING btree (plan, created_at DESC)
    """,
    """
        CREATE INDEX IF NOT EXISTS idx_users_payment_grace_until
            ON public.users USING btree (payment_grace_until)
            WHERE (payment_grace_until IS NOT NULL)
    """,
    """
        CREATE INDEX IF NOT EXISTS ix_users_has_nerd_pack
            ON public.users USING btree (id) WHERE (has_nerd_pack = true)
    """,
)

_RESTORE_TABLES: tuple[str, ...] = (
    """
        CREATE TABLE IF NOT EXISTS public.billing_accounts (
            id uuid DEFAULT gen_random_uuid() NOT NULL,
            user_id uuid NOT NULL,
            provider text DEFAULT 'lemonsqueezy'::text NOT NULL,
            external_customer_id text,
            status text DEFAULT 'active'::text NOT NULL,
            presentment_currency text DEFAULT 'USD'::text NOT NULL,
            metadata_json jsonb DEFAULT '{}'::jsonb NOT NULL,
            created_at timestamp with time zone DEFAULT now() NOT NULL,
            updated_at timestamp with time zone DEFAULT now() NOT NULL,
            CONSTRAINT billing_accounts_pkey PRIMARY KEY (id),
            CONSTRAINT billing_accounts_user_id_key UNIQUE (user_id),
            CONSTRAINT billing_accounts_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE,
            CONSTRAINT ck_billing_accounts_status CHECK ((status = ANY (ARRAY['active'::text, 'on_trial'::text, 'past_due'::text, 'unpaid'::text, 'paused'::text, 'cancelled'::text, 'expired'::text])))
        )
    """,
    """
        CREATE INDEX IF NOT EXISTS idx_billing_accounts_provider_cust
            ON public.billing_accounts USING btree (provider, external_customer_id)
    """,
    """
        CREATE TABLE IF NOT EXISTS public.subscription_snapshots (
            id uuid DEFAULT gen_random_uuid() NOT NULL,
            user_id uuid NOT NULL,
            external_subscription_id text,
            plan text NOT NULL,
            status text NOT NULL,
            current_period_start timestamp with time zone,
            current_period_end timestamp with time zone,
            cancel_at_period_end boolean DEFAULT false NOT NULL,
            raw_event_id text,
            metadata_json jsonb DEFAULT '{}'::jsonb NOT NULL,
            captured_at timestamp with time zone DEFAULT now() NOT NULL,
            processor_slug text DEFAULT 'lemonsqueezy'::text,
            CONSTRAINT subscription_snapshots_pkey PRIMARY KEY (id),
            CONSTRAINT subscription_snapshots_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE,
            CONSTRAINT ck_subscription_snapshots_plan CHECK ((plan = ANY (ARRAY['free'::text, 'plus'::text, 'pro'::text]))),
            CONSTRAINT ck_subscription_snapshots_status CHECK ((status = ANY (ARRAY['active'::text, 'on_trial'::text, 'past_due'::text, 'unpaid'::text, 'paused'::text, 'cancelled'::text, 'expired'::text])))
        )
    """,
    """
        CREATE INDEX IF NOT EXISTS idx_sub_snapshots_user_captured
            ON public.subscription_snapshots USING btree (user_id, captured_at DESC)
    """,
    """
        CREATE TABLE IF NOT EXISTS public.entitlement_snapshots (
            id uuid DEFAULT gen_random_uuid() NOT NULL,
            user_id uuid NOT NULL,
            plan text NOT NULL,
            features_json jsonb DEFAULT '{}'::jsonb NOT NULL,
            captured_at timestamp with time zone DEFAULT now() NOT NULL,
            CONSTRAINT entitlement_snapshots_pkey PRIMARY KEY (id),
            CONSTRAINT entitlement_snapshots_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE,
            CONSTRAINT ck_entitlement_snapshots_plan CHECK ((plan = ANY (ARRAY['free'::text, 'plus'::text, 'pro'::text])))
        )
    """,
    """
        CREATE INDEX IF NOT EXISTS idx_ent_snapshots_user_captured
            ON public.entitlement_snapshots USING btree (user_id, captured_at DESC)
    """,
    """
        CREATE TABLE IF NOT EXISTS public.invoice_snapshots (
            id uuid DEFAULT gen_random_uuid() NOT NULL,
            user_id uuid NOT NULL,
            external_invoice_id text,
            amount_due_cents integer DEFAULT 0 NOT NULL,
            amount_paid_cents integer DEFAULT 0 NOT NULL,
            currency text DEFAULT 'USD'::text NOT NULL,
            status text NOT NULL,
            hosted_invoice_url text,
            metadata_json jsonb DEFAULT '{}'::jsonb NOT NULL,
            captured_at timestamp with time zone DEFAULT now() NOT NULL,
            tax_cents integer,
            gross_cents integer,
            processor_slug text DEFAULT 'lemonsqueezy'::text,
            CONSTRAINT invoice_snapshots_pkey PRIMARY KEY (id),
            CONSTRAINT invoice_snapshots_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE,
            CONSTRAINT ck_invoice_amounts_consistent CHECK (((gross_cents IS NULL) OR (tax_cents IS NULL) OR ((amount_paid_cents + tax_cents) = gross_cents))),
            CONSTRAINT ck_invoice_snapshots_status CHECK ((status = ANY (ARRAY['paid'::text, 'unpaid'::text, 'pending'::text, 'refunded'::text, 'partial_refund'::text, 'void'::text])))
        )
    """,
    """
        CREATE INDEX IF NOT EXISTS idx_invoice_snapshots_user_captured
            ON public.invoice_snapshots USING btree (user_id, captured_at DESC)
    """,
    """
        CREATE TABLE IF NOT EXISTS public.plan_prices (
            id uuid DEFAULT gen_random_uuid() NOT NULL,
            plan text NOT NULL,
            provider text DEFAULT 'lemonsqueezy'::text NOT NULL,
            external_product_id text,
            external_price_id text NOT NULL,
            currency text DEFAULT 'USD'::text NOT NULL,
            amount_cents integer NOT NULL,
            "interval" text DEFAULT 'month'::text NOT NULL,
            active boolean DEFAULT true NOT NULL,
            created_at timestamp with time zone DEFAULT now() NOT NULL,
            updated_at timestamp with time zone DEFAULT now() NOT NULL,
            CONSTRAINT plan_prices_pkey PRIMARY KEY (id),
            CONSTRAINT ck_plan_prices_currency_iso4217 CHECK ((currency ~ '^[A-Z]{3}$'::text)),
            CONSTRAINT ck_plan_prices_interval CHECK (("interval" = ANY (ARRAY['month'::text, 'year'::text]))),
            CONSTRAINT ck_plan_prices_plan CHECK ((plan = ANY (ARRAY['free'::text, 'plus'::text, 'pro'::text])))
        )
    """,
    """
        CREATE UNIQUE INDEX IF NOT EXISTS uq_plan_prices_active
            ON public.plan_prices USING btree (plan, currency, "interval", provider)
            WHERE (active = true)
    """,
    """
        CREATE TABLE IF NOT EXISTS public.pricing_config (
            slug text NOT NULL,
            price_cents integer NOT NULL,
            queries_max integer,
            runs_per_day integer NOT NULL,
            ranked_jobs_per_day integer,
            agents boolean DEFAULT false NOT NULL,
            advanced_edit text DEFAULT 'false'::text NOT NULL,
            retention_days integer NOT NULL,
            updated_at timestamp with time zone DEFAULT now() NOT NULL,
            updated_by uuid,
            CONSTRAINT pricing_config_pkey PRIMARY KEY (slug),
            CONSTRAINT pricing_config_updated_by_fkey FOREIGN KEY (updated_by) REFERENCES public.users(id) ON DELETE SET NULL,
            CONSTRAINT pricing_config_advanced_edit_check CHECK ((advanced_edit = ANY (ARRAY['true'::text, 'false'::text, 'partial'::text]))),
            CONSTRAINT pricing_config_price_cents_check CHECK ((price_cents >= 0)),
            CONSTRAINT pricing_config_retention_days_check CHECK ((retention_days >= 1)),
            CONSTRAINT pricing_config_runs_per_day_check CHECK ((runs_per_day >= 1))
        )
    """,
    """
        CREATE TABLE IF NOT EXISTS public.pricing_config_audit (
            id bigserial NOT NULL,
            changed_by uuid,
            changed_at timestamp with time zone DEFAULT now() NOT NULL,
            plan_name text NOT NULL,
            before_json jsonb DEFAULT '{}'::jsonb NOT NULL,
            after_json jsonb DEFAULT '{}'::jsonb NOT NULL,
            actor_email text NOT NULL,
            CONSTRAINT pricing_config_audit_pkey PRIMARY KEY (id)
        )
    """,
    """
        CREATE INDEX IF NOT EXISTS ix_pricing_config_audit_plan_name
            ON public.pricing_config_audit USING btree (plan_name, changed_at DESC)
    """,
    """
        CREATE TABLE IF NOT EXISTS public.payment_processors (
            id uuid DEFAULT gen_random_uuid() NOT NULL,
            slug text NOT NULL,
            display_name text NOT NULL,
            is_active boolean DEFAULT false NOT NULL,
            config_jsonb jsonb DEFAULT '{}'::jsonb NOT NULL,
            enabled boolean DEFAULT true NOT NULL,
            created_at timestamp with time zone DEFAULT now() NOT NULL,
            updated_at timestamp with time zone DEFAULT now() NOT NULL,
            CONSTRAINT payment_processors_pkey PRIMARY KEY (id),
            CONSTRAINT payment_processors_slug_key UNIQUE (slug)
        )
    """,
    """
        CREATE UNIQUE INDEX IF NOT EXISTS uq_payment_processor_active
            ON public.payment_processors USING btree (is_active) WHERE (is_active IS TRUE)
    """,
    """
        CREATE TABLE IF NOT EXISTS public.payment_processor_products (
            id uuid DEFAULT gen_random_uuid() NOT NULL,
            processor_id uuid NOT NULL,
            hireex_slug text NOT NULL,
            hireex_kind text NOT NULL,
            external_id text NOT NULL,
            created_at timestamp with time zone DEFAULT now() NOT NULL,
            CONSTRAINT payment_processor_products_pkey PRIMARY KEY (id),
            CONSTRAINT uq_processor_product_pair UNIQUE (processor_id, hireex_slug),
            CONSTRAINT payment_processor_products_processor_id_fkey FOREIGN KEY (processor_id) REFERENCES public.payment_processors(id) ON DELETE CASCADE
        )
    """,
)

_RESTORE_POLICIES: tuple[str, ...] = (
    *_policies("billing_accounts", "tenant", _TENANT_PREDICATE),
    *_policies("subscription_snapshots", "tenant", _TENANT_PREDICATE),
    *_policies("entitlement_snapshots", "tenant", _TENANT_PREDICATE),
    *_policies("invoice_snapshots", "tenant", _TENANT_PREDICATE),
    *_policies("pricing_config", "admin", _ADMIN_PREDICATE),
    *_policies("pricing_config_audit", "admin", _ADMIN_PREDICATE),
)

_RESTORE_SEED_ROWS: tuple[str, ...] = (
    """
        INSERT INTO public.pricing_config
            (slug, price_cents, queries_max, runs_per_day, ranked_jobs_per_day,
             agents, advanced_edit, retention_days)
        VALUES
            ('free', 0, 1, 1, 3, false, 'false', 7),
            ('plus', 0, 3, 2, 30, false, 'partial', 30),
            ('pro', 0, NULL, 4, NULL, true, 'true', 180)
        ON CONFLICT (slug) DO NOTHING
    """,
    """
        INSERT INTO public.payment_processors
            (slug, display_name, is_active, enabled, config_jsonb)
        VALUES (
            'lemonsqueezy', 'Lemon Squeezy', false, false,
            '{"api_key": "", "catalog": {}, "api_base": "https://api.lemonsqueezy.com/v1", "store_id": "", "webhook_secret": "", "portal_return_url": "", "checkout_success_url": ""}'::jsonb
        )
        ON CONFLICT (slug) DO NOTHING
    """,
)

# ``pricing_config_audit`` is append-only for the runtime role, as in the
# baseline; the other tables get the full DML set.
_NARROW_GRANTS: dict[str, str] = {"pricing_config_audit": "SELECT, INSERT"}
_TABLE_DML = "SELECT, INSERT, UPDATE, DELETE"


def _grant_statements() -> list[str]:
    stmts: list[str] = []
    for table in _TABLES:
        stmts.append(f"REVOKE ALL ON TABLE public.{table} FROM {RUNTIME_ROLE}")
        privileges = _NARROW_GRANTS.get(table, _TABLE_DML)
        stmts.append(f"GRANT {privileges} ON TABLE public.{table} TO {RUNTIME_ROLE}")
    stmts.append(
        "GRANT USAGE, SELECT ON SEQUENCE public.pricing_config_audit_id_seq "
        f"TO {RUNTIME_ROLE}",
    )
    return stmts


def _run(statements: Iterable[str]) -> None:
    for stmt in statements:
        op.execute(textwrap.dedent(stmt).strip())


def upgrade() -> None:
    """Drop the billing tables, then the plan columns of ``users``."""
    op.execute(
        "DROP TABLE IF EXISTS " + ", ".join(f"public.{table}" for table in _TABLES),
    )
    for index in _USER_INDEXES:
        op.execute(f"DROP INDEX IF EXISTS public.{index}")
    op.execute("ALTER TABLE public.users DROP CONSTRAINT IF EXISTS ck_users_plan_slug")
    for column, _definition in _USER_COLUMNS:
        op.execute(f"ALTER TABLE public.users DROP COLUMN IF EXISTS {column}")


def downgrade() -> None:
    """Recreate the baseline shape; deleted data is not restored."""
    _run(_RESTORE_USERS)
    _run(_RESTORE_TABLES)
    _run(_RESTORE_POLICIES)
    _run(_RESTORE_SEED_ROWS)
    _run(_grant_statements())
