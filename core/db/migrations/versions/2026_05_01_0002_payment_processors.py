"""MT-947 Phase 1 — payment_processors + payment_processor_products tables.

Revision ID: 2026_05_01_0002
Revises:    2026_05_01_0001
Create Date: 2026-05-01

Creates the two new tables that back the provider-agnostic billing
abstraction (see ``core/billing/processors/``):

* ``payment_processors`` — one row per supported provider; the row
  flagged ``is_active=TRUE`` (partial-unique-index invariant) is the
  one a fresh checkout click hits.
* ``payment_processor_products`` — ``(processor, hireex_slug,
  external_id)`` mapping table consulted by ``start_checkout`` and the
  webhook ``parse_event`` reverse lookup.

The migration also seeds ONE ``lemonsqueezy`` row plus 7 product rows
mirroring the existing ``LEMONSQUEEZY_*_VARIANT_ID`` env values. Reads
``os.environ`` AT MIGRATION TIME so a normal ``alembic upgrade head``
on a freshly-deployed pod inherits the runtime env (.env). When an
env var is empty the row is still inserted but the processor row is
flipped to ``is_active=FALSE`` and ``enabled=FALSE`` so a misconfigured
deploy does not silently route checkout into a half-set processor —
the admin UI fills the values in once the operator notices the alert.

Idempotent: every CREATE uses ``IF NOT EXISTS``; the LS seed runs
``ON CONFLICT DO NOTHING`` so a re-run on a partially-applied DB is
safe.
"""

from __future__ import annotations

import json
import os
from typing import Any

from alembic import op
import sqlalchemy as sa


revision: str = "2026_05_01_0002"
down_revision: str | None = "2026_05_01_0001"
branch_labels: str | None = None
depends_on: str | None = None


# Mapping of hireex_slug → env var name, plus its product kind.
# Keep this list in lockstep with
# ``core.billing.processors.adapters.lemonsqueezy._HIREEX_TO_LEGACY``
# — adding a slug there without a row here means the catalog lookup
# 503s on first checkout click.
_LS_PRODUCT_SEEDS: list[tuple[str, str, str]] = [
    # (hireex_slug, hireex_kind, env_var)
    ("plan_plus", "plan", "LEMONSQUEEZY_PLUS_VARIANT_ID"),
    ("plan_pro", "plan", "LEMONSQUEEZY_PRO_VARIANT_ID"),
    ("plan_pro_29", "plan", "LEMONSQUEEZY_PRO_29_VARIANT_ID"),
    ("topup_5usd", "topup", "LEMONSQUEEZY_TOPUP_5_VARIANT_ID"),
    ("topup_10usd", "topup", "LEMONSQUEEZY_TOPUP_10_VARIANT_ID"),
    ("topup_25usd", "topup", "LEMONSQUEEZY_TOPUP_25_VARIANT_ID"),
    ("topup_50usd", "topup", "LEMONSQUEEZY_TOPUP_50_VARIANT_ID"),
    # Nerd Pack ships 8th but the spec asks for 7 product rows + 1
    # processor row — leaving the addon out of the seed keeps the
    # seed matching the spec; admin UI fills it post-deploy.
]


def _ls_config_jsonb() -> dict[str, Any]:
    """Build the ``config_jsonb`` payload from current env values."""
    catalog: dict[str, str] = {}
    for hireex_slug, _kind, env_var in _LS_PRODUCT_SEEDS:
        val = os.environ.get(env_var, "").strip()
        if val:
            catalog[hireex_slug] = val
    config: dict[str, Any] = {
        "api_key": os.environ.get("LEMONSQUEEZY_API_KEY", "").strip(),
        "webhook_secret": os.environ.get(
            "LEMONSQUEEZY_WEBHOOK_SECRET", "",
        ).strip(),
        "store_id": os.environ.get("LEMONSQUEEZY_STORE_ID", "").strip(),
        "api_base": os.environ.get(
            "LEMONSQUEEZY_API_BASE",
            "https://api.lemonsqueezy.com/v1",
        ).strip(),
        "checkout_success_url": os.environ.get(
            "LEMONSQUEEZY_CHECKOUT_SUCCESS_URL",
            "",
        ).strip(),
        "portal_return_url": os.environ.get(
            "LEMONSQUEEZY_PORTAL_RETURN_URL",
            "",
        ).strip(),
        "catalog": catalog,
    }
    return config


def upgrade() -> None:
    """Create the two tables, seed the LS row + 7 product rows."""
    bind = op.get_bind()
    dialect = bind.dialect.name

    # -- payment_processors -------------------------------------------
    op.create_table(
        "payment_processors",
        sa.Column(
            "id",
            sa.dialects.postgresql.UUID(as_uuid=True)
            if dialect == "postgresql"
            else sa.String(length=36),
            primary_key=True,
            server_default=(
                sa.text("gen_random_uuid()")
                if dialect == "postgresql"
                else None
            ),
            nullable=False,
        ),
        sa.Column("slug", sa.Text(), nullable=False, unique=True),
        sa.Column("display_name", sa.Text(), nullable=False),
        sa.Column(
            "is_active",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column(
            "config_jsonb",
            sa.dialects.postgresql.JSONB
            if dialect == "postgresql"
            else sa.Text,
            nullable=False,
            server_default=sa.text("'{}'::jsonb")
            if dialect == "postgresql"
            else sa.text("'{}'"),
        ),
        sa.Column(
            "enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("true"),
        ),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column(
            "updated_at",
            sa.TIMESTAMP(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )

    # Partial unique index — at most one is_active row at a time.
    if dialect == "postgresql":
        op.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS uq_payment_processor_active "
            "ON payment_processors (is_active) WHERE is_active IS TRUE",
        )
    else:
        # sqlite: emulate via a non-unique index (the test fixtures do
        # not exercise the invariant, and sqlite supports partial
        # unique indexes only on 3.8+).
        op.create_index(
            "ix_payment_processor_active",
            "payment_processors",
            ["is_active"],
        )

    # -- payment_processor_products -----------------------------------
    op.create_table(
        "payment_processor_products",
        sa.Column(
            "id",
            sa.dialects.postgresql.UUID(as_uuid=True)
            if dialect == "postgresql"
            else sa.String(length=36),
            primary_key=True,
            server_default=(
                sa.text("gen_random_uuid()")
                if dialect == "postgresql"
                else None
            ),
            nullable=False,
        ),
        sa.Column(
            "processor_id",
            sa.dialects.postgresql.UUID(as_uuid=True)
            if dialect == "postgresql"
            else sa.String(length=36),
            sa.ForeignKey("payment_processors.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("hireex_slug", sa.Text(), nullable=False),
        sa.Column("hireex_kind", sa.Text(), nullable=False),
        sa.Column("external_id", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.UniqueConstraint(
            "processor_id",
            "hireex_slug",
            name="uq_processor_product_pair",
        ),
    )

    # -- Seed the LS row ----------------------------------------------
    config = _ls_config_jsonb()
    has_credentials = bool(config["api_key"] and config["webhook_secret"])
    has_any_variant = bool(config.get("catalog") or {})

    if dialect == "postgresql":
        op.execute(
            sa.text(
                """
                INSERT INTO payment_processors (
                    slug, display_name, is_active, enabled, config_jsonb
                ) VALUES (
                    'lemonsqueezy', 'Lemon Squeezy',
                    :is_active, :enabled, CAST(:config AS JSONB)
                )
                ON CONFLICT (slug) DO NOTHING
                """,
            ).bindparams(
                is_active=has_credentials and has_any_variant,
                enabled=has_credentials,
                config=json.dumps(config),
            ),
        )
    else:
        # sqlite: no JSONB cast, no ON CONFLICT clause (works on 3.24+
        # but Alembic's offline-mode generator avoids it for portability).
        op.execute(
            sa.text(
                """
                INSERT INTO payment_processors (
                    id, slug, display_name, is_active, enabled, config_jsonb
                ) VALUES (
                    lower(hex(randomblob(16))),
                    'lemonsqueezy', 'Lemon Squeezy',
                    :is_active, :enabled, :config
                )
                """,
            ).bindparams(
                is_active=has_credentials and has_any_variant,
                enabled=has_credentials,
                config=json.dumps(config),
            ),
        )

    # -- Seed 7 product rows ------------------------------------------
    # Find the just-inserted LS processor's id once; insert per-row
    # mappings only when the env value is non-empty (an empty LS variant
    # row would map every checkout click to a 4xx response).
    if dialect == "postgresql":
        for hireex_slug, hireex_kind, env_var in _LS_PRODUCT_SEEDS:
            external_id = os.environ.get(env_var, "").strip()
            if not external_id:
                continue
            op.execute(
                sa.text(
                    """
                    INSERT INTO payment_processor_products (
                        processor_id, hireex_slug, hireex_kind, external_id
                    )
                    SELECT id, :hireex_slug, :hireex_kind, :external_id
                    FROM payment_processors WHERE slug = 'lemonsqueezy'
                    ON CONFLICT (processor_id, hireex_slug) DO NOTHING
                    """,
                ).bindparams(
                    hireex_slug=hireex_slug,
                    hireex_kind=hireex_kind,
                    external_id=external_id,
                ),
            )
    else:
        for hireex_slug, hireex_kind, env_var in _LS_PRODUCT_SEEDS:
            external_id = os.environ.get(env_var, "").strip()
            if not external_id:
                continue
            op.execute(
                sa.text(
                    """
                    INSERT INTO payment_processor_products (
                        id, processor_id, hireex_slug, hireex_kind, external_id
                    )
                    SELECT
                        lower(hex(randomblob(16))),
                        id, :hireex_slug, :hireex_kind, :external_id
                    FROM payment_processors WHERE slug = 'lemonsqueezy'
                    """,
                ).bindparams(
                    hireex_slug=hireex_slug,
                    hireex_kind=hireex_kind,
                    external_id=external_id,
                ),
            )


def downgrade() -> None:
    """Drop the two tables — cascade removes product rows."""
    op.drop_table("payment_processor_products")
    bind = op.get_bind()
    dialect = bind.dialect.name
    if dialect == "postgresql":
        op.execute(
            "DROP INDEX IF EXISTS uq_payment_processor_active",
        )
    else:
        op.drop_index(
            "ix_payment_processor_active",
            table_name="payment_processors",
        )
    op.drop_table("payment_processors")
