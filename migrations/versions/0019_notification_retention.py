"""Permit notification retention under the existing per-user RLS policy."""

from __future__ import annotations

from alembic import op

revision = "0019_notification_retention"
down_revision = "0018_model_config_fingerprint"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("GRANT DELETE ON TABLE notifications TO hireex_app")


def downgrade() -> None:
    op.execute("REVOKE DELETE ON TABLE notifications FROM hireex_app")
