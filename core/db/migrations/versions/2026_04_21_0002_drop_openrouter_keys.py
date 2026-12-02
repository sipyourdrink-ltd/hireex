"""drop openrouter_keys

Revision ID: 2026_04_21_0002
Revises: 2026_04_21_0001
Create Date: 2026-04-21

Ticket 220: the key-rotation manager was deleted in ticket 210 along
with the single-key ``OPENROUTER_API_KEY`` cutover. The ``openrouter_keys``
table is now unused. This migration drops it.

Data loss warning: ``downgrade()`` recreates the table with the
original shape but **cannot** restore any rows that existed at the
time of ``upgrade()``. Back up the table manually if you need the
historical key metadata.
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "2026_04_21_0002"
down_revision = "2026_04_21_0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Drop the now-unused ``openrouter_keys`` table.

    Uses ``IF EXISTS`` so re-running on a DB that predates the table
    (or has already had it dropped out-of-band) is a no-op rather than
    a hard failure.
    """
    op.execute("DROP TABLE IF EXISTS openrouter_keys CASCADE")


def downgrade() -> None:
    """Recreate an empty ``openrouter_keys`` table.

    The original schema is reconstructed from the pre-T210 model; no
    historical rows are restored.
    """
    op.create_table(
        "openrouter_keys",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("key_hash", sa.Text(), nullable=False, unique=True),
        sa.Column("label", sa.Text(), nullable=True),
        sa.Column(
            "is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")
        ),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error_code", sa.Integer(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("NOW()"),
        ),
    )
