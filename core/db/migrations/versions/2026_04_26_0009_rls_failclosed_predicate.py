"""MT-147 (P0): make every RLS predicate fail-closed when session vars unset.

Revision ID: 2026_04_26_0009
Revises:    2026_04_26_0008
Create Date: 2026-04-26

Today's policies use the bare ``current_setting('app.current_user_is_admin', true) = 'true'``
form. With the second arg ``true``, an unset session var returns NULL;
``NULL = 'true'`` is NULL → policy denies. So far so safe. But the
*combination* with pgbouncer transaction-pool inheritance and the fact
that ``set_config(..., false)`` was used in some envs (see
``core/db/rls.py``) creates a real leak: a connection that once had
``app.current_user_is_admin = 'true'`` stamped on it (a stray admin
request) keeps that var until something explicitly clears it. The next
client reusing the pooled connection inherits the admin context.

Fix the policy half by tightening the predicate so:
  * "unset / NULL" still means "no access" (already true),
  * **but** the user-id branch now requires the var to be NON-NULL
    before comparing — eliminates the NULL-vs-NULL trap that returns
    NULL (safe today but brittle),
  * and the admin branch wraps in ``COALESCE(..., 'false')`` so the
    behaviour is explicitly fail-closed rather than relying on the
    NULL=text-literal short-circuit.

This is the policy-layer half of the fix. The connection-pool half
(``set_config(..., true)`` everywhere, ``DISCARD ALL`` on pool return,
or pgbouncer session-pool DSN) lives in ``core/db/rls.py`` plus the
deployment notes — out of migration scope.

Per ticket §"Tables that get RLS" the user-scoped + admin-only tables
mirror migration 0013. The list is duplicated here so the migration is
self-contained and order-of-application stays linear.
"""

from __future__ import annotations

from alembic import op

revision = "2026_04_26_0009"
down_revision = "2026_04_26_0008"
branch_labels = None
depends_on = None


# Mirrors 0013 + 0023 + 0007 (this wave). Tables not present at apply
# time are silently skipped via ``to_regclass``.
_USER_SCOPED_TABLES: tuple[str, ...] = (
    "job_scores",
    "score_reuse_audit",
    "agent_runs",
    "billing_accounts",
    "subscription_snapshots",
    "entitlement_snapshots",
    "invoice_snapshots",
    "model_calls",
    "wallet_ledger",
    "user_sessions",
    "user_settings",
)


_ADMIN_ONLY_TABLES: tuple[str, ...] = (
    "pending_invitations",
    "approved_invitations",
    "admin_audit",
    "pricing_config",
    "pricing_config_audit",
    "app_settings",
    "free_pool_cache",
)


def _replace_user_scoped_policies(table: str) -> None:
    """Rewrite the ``{table}_tenant_*`` policies with fail-closed predicate."""
    select_pol = f"{table}_tenant_select"
    modify_pol = f"{table}_tenant_modify"
    op.execute(
        f"""
        DO $$
        BEGIN
            IF to_regclass('public.{table}') IS NOT NULL THEN
                EXECUTE 'DROP POLICY IF EXISTS {select_pol} ON {table}';
                EXECUTE 'DROP POLICY IF EXISTS {modify_pol} ON {table}';
                EXECUTE $POLICY$
                    CREATE POLICY {select_pol} ON {table}
                      FOR SELECT
                      USING (
                        COALESCE(
                            current_setting('app.current_user_is_admin', true),
                            'false'
                        ) = 'true'
                        OR (
                            current_setting('app.current_user_id', true) IS NOT NULL
                            AND current_setting('app.current_user_id', true) <> ''
                            AND user_id::text =
                                current_setting('app.current_user_id', true)
                        )
                      )
                $POLICY$;
                EXECUTE $POLICY$
                    CREATE POLICY {modify_pol} ON {table}
                      FOR ALL
                      USING (
                        COALESCE(
                            current_setting('app.current_user_is_admin', true),
                            'false'
                        ) = 'true'
                        OR (
                            current_setting('app.current_user_id', true) IS NOT NULL
                            AND current_setting('app.current_user_id', true) <> ''
                            AND user_id::text =
                                current_setting('app.current_user_id', true)
                        )
                      )
                      WITH CHECK (
                        COALESCE(
                            current_setting('app.current_user_is_admin', true),
                            'false'
                        ) = 'true'
                        OR (
                            current_setting('app.current_user_id', true) IS NOT NULL
                            AND current_setting('app.current_user_id', true) <> ''
                            AND user_id::text =
                                current_setting('app.current_user_id', true)
                        )
                      )
                $POLICY$;
            END IF;
        END
        $$
        """,
    )


def _replace_admin_only_policies(table: str) -> None:
    """Rewrite admin-only policies with the COALESCE-fail-closed predicate."""
    select_pol = f"{table}_admin_select"
    modify_pol = f"{table}_admin_modify"
    op.execute(
        f"""
        DO $$
        BEGIN
            IF to_regclass('public.{table}') IS NOT NULL THEN
                EXECUTE 'DROP POLICY IF EXISTS {select_pol} ON {table}';
                EXECUTE 'DROP POLICY IF EXISTS {modify_pol} ON {table}';
                EXECUTE $POLICY$
                    CREATE POLICY {select_pol} ON {table}
                      FOR SELECT
                      USING (
                        COALESCE(
                            current_setting('app.current_user_is_admin', true),
                            'false'
                        ) = 'true'
                      )
                $POLICY$;
                EXECUTE $POLICY$
                    CREATE POLICY {modify_pol} ON {table}
                      FOR ALL
                      USING (
                        COALESCE(
                            current_setting('app.current_user_is_admin', true),
                            'false'
                        ) = 'true'
                      )
                      WITH CHECK (
                        COALESCE(
                            current_setting('app.current_user_is_admin', true),
                            'false'
                        ) = 'true'
                      )
                $POLICY$;
            END IF;
        END
        $$
        """,
    )


def _replace_user_settings_self() -> None:
    """Refresh the dedicated ``user_settings_self`` policy from MT-50."""
    op.execute(
        """
        DO $$
        BEGIN
            IF to_regclass('public.user_settings') IS NOT NULL THEN
                EXECUTE 'DROP POLICY IF EXISTS user_settings_self ON user_settings';
                EXECUTE $POLICY$
                    CREATE POLICY user_settings_self ON user_settings
                      USING (
                        COALESCE(
                            current_setting('app.current_user_is_admin', true),
                            'false'
                        ) = 'true'
                        OR (
                            current_setting('app.current_user_id', true) IS NOT NULL
                            AND current_setting('app.current_user_id', true) <> ''
                            AND user_id::text =
                                current_setting('app.current_user_id', true)
                        )
                      )
                      WITH CHECK (
                        COALESCE(
                            current_setting('app.current_user_is_admin', true),
                            'false'
                        ) = 'true'
                        OR (
                            current_setting('app.current_user_id', true) IS NOT NULL
                            AND current_setting('app.current_user_id', true) <> ''
                            AND user_id::text =
                                current_setting('app.current_user_id', true)
                        )
                      )
                $POLICY$;
            END IF;
        END
        $$
        """,
    )


def upgrade() -> None:
    """Replace every RLS policy with the fail-closed predicate."""
    for table in _USER_SCOPED_TABLES:
        # ``user_settings`` uses a single self-policy from MT-50; handled
        # separately below.
        if table == "user_settings":
            continue
        _replace_user_scoped_policies(table)
    for table in _ADMIN_ONLY_TABLES:
        _replace_admin_only_policies(table)
    _replace_user_settings_self()


def downgrade() -> None:
    """Restore the legacy permissive predicate from 0013 / 0023 / 0007."""
    # Re-installs the original predicate text. We do NOT drop the
    # tightened policies first — the CREATE POLICY below replaces them
    # via DROP IF EXISTS so the downgrade is idempotent.
    for table in _USER_SCOPED_TABLES:
        if table == "user_settings":
            continue
        select_pol = f"{table}_tenant_select"
        modify_pol = f"{table}_tenant_modify"
        op.execute(
            f"""
            DO $$
            BEGIN
                IF to_regclass('public.{table}') IS NOT NULL THEN
                    EXECUTE 'DROP POLICY IF EXISTS {select_pol} ON {table}';
                    EXECUTE 'DROP POLICY IF EXISTS {modify_pol} ON {table}';
                    EXECUTE $POLICY$
                        CREATE POLICY {select_pol} ON {table}
                          FOR SELECT
                          USING (
                            current_setting('app.current_user_is_admin', true) = 'true'
                            OR user_id::text = current_setting('app.current_user_id', true)
                          )
                    $POLICY$;
                    EXECUTE $POLICY$
                        CREATE POLICY {modify_pol} ON {table}
                          FOR ALL
                          USING (
                            current_setting('app.current_user_is_admin', true) = 'true'
                            OR user_id::text = current_setting('app.current_user_id', true)
                          )
                          WITH CHECK (
                            current_setting('app.current_user_is_admin', true) = 'true'
                            OR user_id::text = current_setting('app.current_user_id', true)
                          )
                    $POLICY$;
                END IF;
            END
            $$
            """,
        )
    for table in _ADMIN_ONLY_TABLES:
        select_pol = f"{table}_admin_select"
        modify_pol = f"{table}_admin_modify"
        op.execute(
            f"""
            DO $$
            BEGIN
                IF to_regclass('public.{table}') IS NOT NULL THEN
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
    op.execute(
        """
        DO $$
        BEGIN
            IF to_regclass('public.user_settings') IS NOT NULL THEN
                EXECUTE 'DROP POLICY IF EXISTS user_settings_self ON user_settings';
                EXECUTE $POLICY$
                    CREATE POLICY user_settings_self ON user_settings
                      USING (
                        current_setting('app.current_user_is_admin', true) = 'true'
                        OR user_id::text = current_setting('app.current_user_id', true)
                      )
                      WITH CHECK (
                        current_setting('app.current_user_is_admin', true) = 'true'
                        OR user_id::text = current_setting('app.current_user_id', true)
                      )
                $POLICY$;
            END IF;
        END
        $$
        """,
    )
