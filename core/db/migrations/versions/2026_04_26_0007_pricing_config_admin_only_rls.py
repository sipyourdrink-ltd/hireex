"""MT-145 (P0): admin-only RLS on ``pricing_config`` and friends.

Revision ID: 2026_04_26_0007
Revises:    2026_04_26_0006
Create Date: 2026-04-26

``pricing_config``, ``pricing_config_audit``, ``app_settings`` and
``free_pool_cache`` carry operator-internal economics (plan price,
monthly credit allowance, retention windows, free-pool reservations).
None had RLS enabled; the blanket
``GRANT ... ON ALL TABLES IN SCHEMA public`` from
``2026_04_25_0015_app_user_login_role.py`` left them readable AND
writable by any logged-in user.

This migration:

1. Enables RLS on each table.
2. Installs admin-only ``SELECT`` and ``ALL`` policies keyed on
   ``app.current_user_is_admin = 'true'`` (matches the MT-24 pattern
   for ``pending_invitations`` etc.).
3. Revokes the runtime ``app_user`` / ``app_user_login`` DML — the
   only path to these tables is via ``app_admin`` (BYPASSRLS) or via
   an admin-stamped session.

The ``PATCH /admin/pricing/{slug}`` route already runs as admin and
stamps ``app.current_user_is_admin = 'true'`` so it continues to work.
Alembic / maintenance jobs use ``app_admin`` so they continue to work.
"""

from __future__ import annotations

from alembic import op

revision = "2026_04_26_0007"
down_revision = "2026_04_26_0006"
branch_labels = None
depends_on = None


_TABLES: tuple[str, ...] = (
    "pricing_config",
    "pricing_config_audit",
    "app_settings",
    "free_pool_cache",
)


def _create_admin_only_policies(table: str) -> None:
    """Install admin-only RLS policies on ``table`` (idempotent)."""
    select_pol = f"{table}_admin_select"
    modify_pol = f"{table}_admin_modify"
    op.execute(
        f"""
        DO $$
        BEGIN
            IF to_regclass('public.{table}') IS NOT NULL THEN
                EXECUTE 'ALTER TABLE {table} ENABLE ROW LEVEL SECURITY';
                EXECUTE 'DROP POLICY IF EXISTS {select_pol} ON {table}';
                EXECUTE 'DROP POLICY IF EXISTS {modify_pol} ON {table}';
                EXECUTE $POLICY$
                    CREATE POLICY {select_pol} ON {table}
                      FOR SELECT
                      USING (
                        current_setting('app.current_user_is_admin', true) = 'true'
                      )
                $POLICY$;
                EXECUTE $POLICY$
                    CREATE POLICY {modify_pol} ON {table}
                      FOR ALL
                      USING (
                        current_setting('app.current_user_is_admin', true) = 'true'
                      )
                      WITH CHECK (
                        current_setting('app.current_user_is_admin', true) = 'true'
                      )
                $POLICY$;
            END IF;
        END
        $$
        """,
    )


def upgrade() -> None:
    """Enable admin-only RLS on operator-internal config tables."""
    for tbl in _TABLES:
        _create_admin_only_policies(tbl)
    # Belt-and-braces: revoke the broad ``app_user_login`` / ``app_user``
    # DML that the 0015 blanket grant handed out. The admin-stamped
    # session still goes through (RLS allows admin); ``app_admin``
    # bypasses RLS entirely. Net: regular logged-in users have neither
    # privilege nor policy, double-locked.
    for tbl in _TABLES:
        op.execute(
            f"""
            DO $$
            BEGIN
                IF to_regclass('public.{tbl}') IS NOT NULL THEN
                    EXECUTE 'REVOKE ALL ON {tbl} FROM PUBLIC';
                    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname='app_user') THEN
                        EXECUTE 'REVOKE ALL ON {tbl} FROM app_user';
                    END IF;
                    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname='app_user_login') THEN
                        EXECUTE 'REVOKE ALL ON {tbl} FROM app_user_login';
                    END IF;
                END IF;
            END
            $$
            """,
        )


def downgrade() -> None:
    """Drop policies + disable RLS on the four tables (revert MT-145)."""
    for tbl in _TABLES:
        op.execute(
            f"""
            DO $$
            BEGIN
                IF to_regclass('public.{tbl}') IS NOT NULL THEN
                    EXECUTE 'DROP POLICY IF EXISTS {tbl}_admin_select ON {tbl}';
                    EXECUTE 'DROP POLICY IF EXISTS {tbl}_admin_modify ON {tbl}';
                    EXECUTE 'ALTER TABLE {tbl} DISABLE ROW LEVEL SECURITY';
                END IF;
            END
            $$
            """,
        )
