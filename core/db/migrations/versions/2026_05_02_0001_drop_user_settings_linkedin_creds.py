"""Drop the unused job-board credential columns from ``user_settings``.

Revision ID: 2026_05_02_0001
Revises:    2026_05_01_0010
Create Date: 2026-05-02

The login-based job source that read ``linkedin_username`` /
``linkedin_password`` was removed, and ``core.settings_store`` no longer
reads or writes either column. Dropping them removes stored third-party
account credentials from the database.

Downgrade re-adds both columns as nullable ``TEXT`` with no data; the
dropped values are not recoverable. Both directions are idempotent
(``IF EXISTS`` / ``IF NOT EXISTS``).
"""

from __future__ import annotations

from alembic import op


revision: str = "2026_05_02_0001"
down_revision: str | None = "2026_05_01_0010"
branch_labels = None
depends_on = None


_TABLE = "user_settings"
_COLUMNS: tuple[str, ...] = ("linkedin_username", "linkedin_password")


def upgrade() -> None:
    """Drop the credential columns."""
    for column in _COLUMNS:
        op.execute(f"ALTER TABLE {_TABLE} DROP COLUMN IF EXISTS {column}")


def downgrade() -> None:
    """Re-add the columns as nullable TEXT (values are not restored)."""
    for column in _COLUMNS:
        op.execute(f"ALTER TABLE {_TABLE} ADD COLUMN IF NOT EXISTS {column} TEXT")
