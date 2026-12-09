"""Add the per-user profile backup preference.

Revision ID: 0004_profile_backup
Revises: 0003_profile
Create Date: 2026-12-08

"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004_profile_backup"
down_revision: str | None = "0003_profile"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "user_profiles",
        sa.Column(
            "backup_enabled",
            sa.Boolean(),
            server_default=sa.text("true"),
            nullable=False,
        ),
    )


def downgrade() -> None:
    op.drop_column("user_profiles", "backup_enabled")
