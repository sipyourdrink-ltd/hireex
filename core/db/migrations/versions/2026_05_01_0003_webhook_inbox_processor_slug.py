"""MT-947 Phase 2 — webhook_inbox.processor_slug + sibling tables.

Revision ID: 2026_05_01_0003
Revises:    2026_05_01_0002
Create Date: 2026-05-01

Adds the ``processor_slug`` column to the webhook inbox + three sibling
billing-snapshot tables so the dedup key on the webhook inbox becomes
``(processor_slug, raw_event_id)`` — Stripe and Lemon Squeezy can now
share an event id without colliding once Phase 1 seeds the per-processor
adapter rows.

Touched tables:

* ``webhook_inbox`` — additive ``processor_slug`` column (NOT NULL,
  default ``'lemonsqueezy'`` so the existing LS handler keeps writing
  without a code change). The legacy
  ``uq_webhook_inbox_provider_event`` index (``(provider, event_id)``)
  is replaced with ``uq_webhook_inbox_processor_event`` keyed on
  ``(processor_slug, event_id)``. New index is created BEFORE the old
  one drops so a webhook delivery mid-migration always has a live
  uniqueness gate.

* ``subscription_snapshots`` / ``wallet_ledger`` / ``invoice_snapshots``
  — additive nullable ``processor_slug`` column with default
  ``'lemonsqueezy'`` so legacy rows backfill cleanly. New rows always
  carry the active adapter's slug (Phase 1 + Phase 4 wire that).

Strict additive: no DROPs in :func:`upgrade` against existing data.
``downgrade`` reverses the column adds and re-instates the original
index keyed on ``(provider, event_id)`` (also new-before-old to keep
the dedup gate alive).

Chained behind Phase 1's revision ``2026_05_01_0002`` so ``alembic
upgrade head`` sees a single linear head.
"""

from __future__ import annotations

from alembic import op

revision: str = "2026_05_01_0003"
down_revision: str | tuple[str, ...] | None = "2026_05_01_0002"
branch_labels: tuple[str, ...] | None = None
depends_on: str | None = None


_LEGACY_DEFAULT = "lemonsqueezy"


def upgrade() -> None:
    """Add ``processor_slug`` columns + swap the inbox unique index."""
    # 1. ``webhook_inbox`` — additive column + unique-index swap.
    op.execute(
        "ALTER TABLE webhook_inbox "
        "ADD COLUMN IF NOT EXISTS processor_slug TEXT "
        f"NOT NULL DEFAULT '{_LEGACY_DEFAULT}'",
    )
    # Backfill: existing rows wrote ``provider`` not ``processor_slug``.
    # The default above stamps new rows; mirror existing ``provider``
    # values onto the new column so a future read keyed on
    # ``processor_slug`` still finds the LS history.
    op.execute(
        "UPDATE webhook_inbox SET processor_slug = COALESCE(provider, "
        f"'{_LEGACY_DEFAULT}') WHERE processor_slug = '{_LEGACY_DEFAULT}'",
    )
    # New broader unique gate. Idempotent under IF NOT EXISTS so a
    # repeated upgrade is safe.
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_webhook_inbox_processor_event "
        "ON webhook_inbox (processor_slug, event_id)",
    )
    # Drop the legacy ``(provider, event_id)`` index AFTER the new one
    # is in place so a webhook arriving mid-migration always has a live
    # uniqueness constraint.
    op.execute(
        "DROP INDEX IF EXISTS uq_webhook_inbox_provider_event",
    )

    # 2/3/4. Sibling snapshot tables — additive column only.
    for table in (
        "subscription_snapshots",
        "wallet_ledger",
        "invoice_snapshots",
    ):
        op.execute(
            f"ALTER TABLE {table} "
            "ADD COLUMN IF NOT EXISTS processor_slug TEXT "
            f"DEFAULT '{_LEGACY_DEFAULT}'",
        )
        # Backfill NULLs landed before the default applied (rolling
        # deploy window) — defensive UPDATE.
        op.execute(
            f"UPDATE {table} SET processor_slug = '{_LEGACY_DEFAULT}' "
            "WHERE processor_slug IS NULL",
        )


def downgrade() -> None:
    """Revert the index swap + drop ``processor_slug`` from all four tables."""
    # Re-instate the legacy unique index BEFORE dropping the new one so
    # at least one uniqueness gate is always in place.
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_webhook_inbox_provider_event "
        "ON webhook_inbox (provider, event_id)",
    )
    op.execute(
        "DROP INDEX IF EXISTS uq_webhook_inbox_processor_event",
    )
    op.execute(
        "ALTER TABLE webhook_inbox DROP COLUMN IF EXISTS processor_slug",
    )

    for table in (
        "subscription_snapshots",
        "wallet_ledger",
        "invoice_snapshots",
    ):
        op.execute(
            f"ALTER TABLE {table} DROP COLUMN IF EXISTS processor_slug",
        )
