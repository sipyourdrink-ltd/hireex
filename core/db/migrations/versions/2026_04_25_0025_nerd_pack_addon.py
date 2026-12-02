"""MT-51: Nerd Pack addon — paid sub-flag on Plus/Pro.

Revision ID: 2026_04_25_0025
Revises:    2026_04_25_0024
Create Date: 2026-04-25

Nerd Pack is an optional paid addon (~$1.99/mo, 15% off when bundled
with Plus/Pro at checkout) that unlocks read-only views of the
engineering surfaces (Ingest, Scoring axes, Agent runs) for the
curious technical user. It is NOT a fourth plan tier — it rides on
top of an existing Plus or Pro subscription. Free-tier users cannot
buy the addon; they upgrade first.

Schema change:
- ``users.has_nerd_pack BOOL NOT NULL DEFAULT FALSE`` — the entitlement
  flag.
- ``users.nerd_pack_until TIMESTAMPTZ NULL`` — subscription end-date
  from Lemon Squeezy. NULL means active until cancelled (or the user
  has never subscribed).

The /auth/session route reads both columns and exposes
``entitlements.nerd_pack: bool`` (true iff has_nerd_pack AND
nerd_pack_until is null-or-future). Admins implicitly bypass the gate
in the frontend ``useEntitlement('nerd_pack')`` hook, so we don't
flip the column for admin users on signup.

Additive only; downgrade drops both columns cleanly.
"""

from __future__ import annotations

from alembic import op

revision = "2026_04_25_0025"
down_revision = "2026_04_25_0024"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add ``has_nerd_pack`` + ``nerd_pack_until`` to users."""
    op.execute(
        """
        ALTER TABLE users
            ADD COLUMN IF NOT EXISTS has_nerd_pack BOOLEAN NOT NULL DEFAULT FALSE
        """,
    )
    op.execute(
        """
        ALTER TABLE users
            ADD COLUMN IF NOT EXISTS nerd_pack_until TIMESTAMPTZ NULL
        """,
    )
    # Partial index — only rows with the flag set are interesting for
    # the entitlement count + the LS webhook reconciliation pass.
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_users_has_nerd_pack
            ON users (id) WHERE has_nerd_pack = TRUE
        """,
    )


def downgrade() -> None:
    """Drop the addon columns."""
    op.execute("DROP INDEX IF EXISTS ix_users_has_nerd_pack")
    op.execute("ALTER TABLE users DROP COLUMN IF EXISTS nerd_pack_until")
    op.execute("ALTER TABLE users DROP COLUMN IF EXISTS has_nerd_pack")
