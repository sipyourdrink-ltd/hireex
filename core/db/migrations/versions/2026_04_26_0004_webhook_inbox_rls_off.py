"""MT-142 (P0): drop ``webhook_inbox`` from the admin-only RLS surface.

Revision ID: 2026_04_26_0004
Revises:    2026_04_26_0003
Create Date: 2026-04-26

The MT-24 RLS migration (``2026_04_25_0013``) classified
``webhook_inbox`` as admin-only. Lemon Squeezy webhooks land
**pre-authentication** — the route binds as ``app_user_login`` and
stamps no ``app.current_user_id`` / ``app.current_user_is_admin``. The
admin-only ``WITH CHECK`` therefore evaluates to false, the INSERT is
rejected with ``new row violates row-level security policy``, the
endpoint 500s, LS retries, eventually gives up — and a paid-plan
upgrade is silently dropped.

Mirror MT-17 (``2026_04_25_0017_preflight_rls_off.py``): disable RLS
entirely. The real security boundary is the LS HMAC signature check at
the route layer, not the table policy. Webhook payloads are audit-only
(``kind``, ``payload``, ``attempts``, ``error``) and carry no user PII
beyond an LS event id.

Also (re-)grants explicit DML on ``webhook_inbox`` to ``app_user`` and
``app_user_login`` so post-MT-26 connections can read/write without
relying on the legacy RLS-bypass-via-permissions chain.

Drops both ``webhook_inbox_admin_select`` and ``webhook_inbox_admin_modify``
policies installed by 0013 — they no longer apply once RLS is off, but
explicit ``DROP POLICY IF EXISTS`` keeps the schema clean.
"""

from __future__ import annotations

from alembic import op

revision = "2026_04_26_0004"
down_revision = "2026_04_26_0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Disable RLS on ``webhook_inbox`` and clean up admin-only policies."""
    op.execute(
        "DROP POLICY IF EXISTS webhook_inbox_admin_select ON webhook_inbox",
    )
    op.execute(
        "DROP POLICY IF EXISTS webhook_inbox_admin_modify ON webhook_inbox",
    )
    op.execute("ALTER TABLE webhook_inbox DISABLE ROW LEVEL SECURITY")

    # Belt-and-braces grants — mirror the 0017 pattern. NOOP when the
    # privileges are already present; safe to re-run.
    for role in ("app_user", "app_user_login"):
        op.execute(
            f"DO $$ BEGIN "
            f"  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname='{role}') THEN "
            f"    EXECUTE 'GRANT SELECT, INSERT, UPDATE, DELETE "
            f"             ON webhook_inbox TO {role}'; "
            f"  END IF; "
            f"END $$;",
        )


def downgrade() -> None:
    """Re-enable RLS + restore the admin-only policies (revert MT-142)."""
    op.execute("ALTER TABLE webhook_inbox ENABLE ROW LEVEL SECURITY")
    op.execute(
        """
        CREATE POLICY webhook_inbox_admin_select ON webhook_inbox
          FOR SELECT
          USING (
            current_setting('app.current_user_is_admin', true) = 'true'
          )
        """,
    )
    op.execute(
        """
        CREATE POLICY webhook_inbox_admin_modify ON webhook_inbox
          FOR ALL
          USING (
            current_setting('app.current_user_is_admin', true) = 'true'
          )
          WITH CHECK (
            current_setting('app.current_user_is_admin', true) = 'true'
          )
        """,
    )
