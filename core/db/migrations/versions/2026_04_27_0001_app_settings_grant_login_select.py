"""HOTFIX — restore SELECT on app_settings to app_user_login.

Revision ID: 2026_04_27_0001
Revises:    2026_04_26_0018
Create Date: 2026-04-27

MT-145 (migration 0007) revoked ALL on ``app_settings`` from
``app_user_login`` so that admin-only writes to pricing_config + audit
got the hard "fail-closed" guarantee. That swing was over-broad:
``api/routes/auth.py::login`` calls ``get_mode()`` which reads
``SELECT value FROM app_settings WHERE key = 'mode'`` BEFORE the
caller has authenticated. Without this read, every /auth/login 500s
with ``permission denied for table app_settings`` — which is the
shape of the 2026-04-27 prod incident (login totally broken right
after the post-leak deploy).

The platform-mode value is not sensitive (it's "live" or
"maintenance"; the maintenance banner is rendered from the same
value, anonymously). Granting SELECT (read-only) back to
``app_user_login`` restores login while keeping the WRITE-only
restriction on the same role for pricing_config + audit + free_pool_cache.

Downgrade is a REVOKE — we re-break login if rolled back, but the
operator manually toggles mode anyway.
"""

from __future__ import annotations

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "2026_04_27_0001"
down_revision: str | None = "2026_04_26_0018"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    if op.get_context().dialect.name != "postgresql":
        return  # sqlite tests do not enforce RLS / role grants
    # Idempotent: re-running the GRANT is a no-op once the row in
    # ``information_schema.role_table_grants`` exists.
    op.execute("GRANT SELECT ON TABLE app_settings TO app_user_login")
    op.execute("GRANT SELECT ON TABLE app_settings TO app_user")


def downgrade() -> None:
    if op.get_context().dialect.name != "postgresql":
        return
    op.execute("REVOKE SELECT ON TABLE app_settings FROM app_user_login")
    op.execute("REVOKE SELECT ON TABLE app_settings FROM app_user")
