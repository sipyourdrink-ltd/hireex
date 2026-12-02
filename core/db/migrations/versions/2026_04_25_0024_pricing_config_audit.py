"""MT-44: pricing_config_audit table for plan-change regulatory trail.

Revision ID: 2026_04_25_0024
Revises:    2026_04_25_0023
Create Date: 2026-04-25

Append-only audit log written by PATCH /admin/pricing/{plan_name}.
Admin-only read via RLS; insert is performed by the app role that
owns the route (no RLS restriction on INSERT needed — the route's
require_admin dep enforces identity before the write).
"""

from __future__ import annotations

from alembic import op

revision = "2026_04_25_0024"
down_revision = "2026_04_25_0023"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create pricing_config_audit."""
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS pricing_config_audit (
            id          BIGSERIAL   PRIMARY KEY,
            changed_by  UUID        REFERENCES users(id) ON DELETE SET NULL,
            changed_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
            plan_name   TEXT        NOT NULL,
            before_json JSONB       NOT NULL DEFAULT '{}',
            after_json  JSONB       NOT NULL DEFAULT '{}'
        )
        """,
    )
    # Index for operator queries: "show me all changes to Plus".
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_pricing_config_audit_plan_name "
        "ON pricing_config_audit (plan_name, changed_at DESC)",
    )


def downgrade() -> None:
    """Drop pricing_config_audit."""
    op.execute("DROP TABLE IF EXISTS pricing_config_audit")
