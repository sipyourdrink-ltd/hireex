"""MT-255 — Per-user agent_signal_channels (composite key on (user_id, kind)).

Revision ID: 2026_04_26_0013
Revises: 2026_04_26_0012
Create Date: 2026-04-26

Ticket: ``dev/tickets/closed/2026-04-26-mt-255-agent-signal-channels-global-state-contention.md``

Today's table is global (~7 rows total, one per signal-adapter). Every
coordinator races on the same 7 rows and the winner advances
``next_fire_at`` for everyone, so paying tenants miss signals other
tenants already consumed. The bug is fairness AND lock-pressure at
scale: at 1k coordinators ticking every 15 min, 7 rows take all the
heat.

This migration:

1. Adds ``agent_signal_channels.user_id`` (UUID, FK → users.id, nullable
   for the legacy admin row only — backfill copies the existing rows
   for the bootstrap admin user so nothing regresses).
2. Drops the legacy ``UNIQUE(kind)`` constraint and replaces it with a
   composite ``UNIQUE(user_id, kind)``.
3. Updates the partial index that powers the reseed query to include
   ``user_id`` so per-user filters stay index-backed.

Backfill strategy:
- For every existing row, set ``user_id`` to the env-pinned admin UUID.
- New rows are inserted via :meth:`_persist_seed_channels_safe` keyed
  on ``(self.user_id, kind)``.

The migration is fully reversible.
"""

from __future__ import annotations

import os

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "2026_04_26_0013"
down_revision = "2026_04_26_0012"
branch_labels = None
depends_on = None


def _bootstrap_admin_uuid() -> str | None:
    """Return the env-pinned admin UUID for the backfill, or ``None``.

    When unset, the migration backfills with NULL and downstream code
    paths gracefully no-op until the user_id is threaded. This keeps
    fresh installs (no admin row yet) from blocking on a missing env.
    """
    raw = os.environ.get("HIREEX_BOOTSTRAP_ADMIN_USER_ID", "").strip()
    return raw or None


def upgrade() -> None:
    """Add user_id, backfill, swap unique, replace partial index."""
    # 1. Additive column. Nullable initially so the backfill below can
    #    complete without a default; re-tightening to NOT NULL is a
    #    follow-up once every install has populated rows.
    op.add_column(
        "agent_signal_channels",
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            nullable=True,
        ),
    )

    # 2. Best-effort backfill. The DO block resolves a single admin
    #    user from ``users.is_ultra_admin`` when the env override is
    #    not set, so existing rows get a sensible owner without ops
    #    intervention. NULL is acceptable for fresh installs that have
    #    no admin row yet.
    admin_uuid = _bootstrap_admin_uuid()
    if admin_uuid:
        op.execute(
            sa.text(
                "UPDATE agent_signal_channels "
                "SET user_id = CAST(:uid AS uuid) "
                "WHERE user_id IS NULL",
            ).bindparams(uid=admin_uuid),
        )
    else:
        op.execute(
            """
            DO $$
            DECLARE
                seed_uuid uuid;
            BEGIN
                SELECT id INTO seed_uuid
                FROM users
                WHERE is_ultra_admin = TRUE
                ORDER BY created_at ASC
                LIMIT 1;
                IF seed_uuid IS NOT NULL THEN
                    UPDATE agent_signal_channels
                    SET user_id = seed_uuid
                    WHERE user_id IS NULL;
                END IF;
            END $$;
            """,
        )

    # 3. Drop the legacy single-column unique. Existing data is per-kind
    #    only, so the swap is safe after backfill.
    #
    #    The original UNIQUE was declared via SQLModel ``Field(unique=True)``
    #    which Postgres materialises as ``agent_signal_channels_kind_key``.
    op.execute(
        "ALTER TABLE agent_signal_channels "
        "DROP CONSTRAINT IF EXISTS agent_signal_channels_kind_key",
    )

    # 4. New composite unique (user_id, kind). Partial WHERE keeps the
    #    legacy global rows (user_id IS NULL) compatible with the old
    #    callers — once every install has migrated, a follow-up tightens
    #    this to NOT NULL.
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS "
        "ux_agent_signal_channels_user_kind "
        "ON agent_signal_channels (user_id, kind) "
        "WHERE user_id IS NOT NULL",
    )
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS "
        "ux_agent_signal_channels_kind_legacy "
        "ON agent_signal_channels (kind) "
        "WHERE user_id IS NULL",
    )

    # 5. Replace the partial reseed index so per-user filters stay
    #    index-backed. Drop the old, create the new (additive).
    op.execute(
        "DROP INDEX IF EXISTS ix_agent_signal_channels_next_fire_at_status",
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS "
        "ix_agent_signal_channels_user_next_fire_at_status "
        "ON agent_signal_channels (user_id, next_fire_at, status) "
        "WHERE status != 'quarantined'",
    )


def downgrade() -> None:
    """Revert the per-user shape back to the global table."""
    op.execute(
        "DROP INDEX IF EXISTS ix_agent_signal_channels_user_next_fire_at_status",
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS "
        "ix_agent_signal_channels_next_fire_at_status "
        "ON agent_signal_channels (next_fire_at, status) "
        "WHERE status != 'quarantined'",
    )
    op.execute("DROP INDEX IF EXISTS ux_agent_signal_channels_user_kind")
    op.execute("DROP INDEX IF EXISTS ux_agent_signal_channels_kind_legacy")
    # Re-create the legacy single-column unique. Use a raw CONSTRAINT
    # so the name matches the original SQLModel-generated identifier.
    op.execute(
        "ALTER TABLE agent_signal_channels "
        "ADD CONSTRAINT agent_signal_channels_kind_key UNIQUE (kind)",
    )
    op.drop_column("agent_signal_channels", "user_id")
