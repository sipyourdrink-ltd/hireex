"""MT-141: retype ``user_sessions.ip`` from TEXT to INET.

Revision ID: 2026_04_26_0003
Revises:    2026_04_26_0002
Create Date: 2026-04-26

The MT-02 migration shipped ``ip TEXT``; the runtime SQLModel was
patched to ``Column(INET)`` to fix the asyncpg type-tag mismatch on
``/auth/callback`` writes, but the schema was never realigned. New
deployments (CI ephemerals, fresh staging) re-create the broken state
and 500 on every fresh session insert.

Cast ``text → inet`` is loss-free for any well-formed IPv4/IPv6 string.
A stray malformed IP is the right loud failure mode — the migration
raises and the operator fixes the row.
"""

from __future__ import annotations

from alembic import op

revision = "2026_04_26_0003"
down_revision = "2026_04_26_0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Retype ``user_sessions.ip`` to INET in-place."""
    op.execute(
        "ALTER TABLE user_sessions ALTER COLUMN ip TYPE inet USING ip::inet",
    )


def downgrade() -> None:
    """Revert ``user_sessions.ip`` to TEXT."""
    op.execute(
        "ALTER TABLE user_sessions ALTER COLUMN ip TYPE text USING ip::text",
    )
