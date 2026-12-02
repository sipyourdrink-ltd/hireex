"""MT-517 — RLS policies for ``agent_signal_channels``, ``agent_health_snapshots``, ``email_outbox``.

Revision ID: 2026_04_27_0007
Revises:    2026_04_27_0006
Create Date: 2026-04-27

Migration ``2026_04_26_0009_rls_failclosed_predicate.py`` rewrites the
RLS predicate for every canonical user-scoped table, but two
recently-added tables that DO carry ``user_id`` slipped between the
``_USER_SCOPED_TABLES`` and ``_ADMIN_ONLY_TABLES`` lists and ended up
with ZERO policies — every cross-tenant read on them depended on the
app-side ``WHERE user_id`` filter being correct, with no Postgres-side
defence in depth (the second guard MT-24 promised).

Tables fixed:

* ``agent_signal_channels`` (MT-255 / 0013) — per-user signal-adapter
  rows. RLS policies key off ``user_id`` with the same fail-closed
  predicate from 0009. Rows with ``user_id IS NULL`` (legacy global
  channels) are visible only to admins (matches the bootstrap shape
  pre-MT-255).
* ``agent_health_snapshots`` (MT-140 / 0002) — per-user 5-min health
  captures. Same per-user predicate as above.
* ``email_outbox`` (MT-160 / 0016) — billing / transactional sends.
  Keyed off ``to_email``, no ``user_id`` column; falls under the
  admin-only template like ``webhook_inbox`` already does (uneven gap
  noted in MT-517 §5). Per-tenant DM access path is TBD with product;
  default is admin-only so a tenant cannot SELECT another tenant's
  pending password-reset / invoice mail.

Predicate parity with 0009:

The user-scoped policies use the COALESCE-fail-closed admin branch and
the IS-NOT-NULL / non-empty user-id branch; the admin-only policies
use the COALESCE-fail-closed admin branch only. Identical text to
``_replace_user_scoped_policies`` / ``_replace_admin_only_policies``
in 0009 so a future migration can call into a shared helper.
"""

from __future__ import annotations

from alembic import op

revision: str = "2026_04_27_0007"
down_revision: str | None = "2026_04_27_0006"
branch_labels = None
depends_on = None


# Tables that get the per-user policy. Both carry ``user_id``; rows
# with ``user_id IS NULL`` are visible only to admins.
_USER_SCOPED_TABLES: tuple[str, ...] = (
    "agent_signal_channels",
    "agent_health_snapshots",
)


# Tables that get the admin-only policy (no ``user_id`` or curated
# admin-only surface). ``email_outbox`` falls here until product
# defines a per-tenant DM access path.
_ADMIN_ONLY_TABLES: tuple[str, ...] = ("email_outbox",)


def _enable_rls(table: str) -> None:
    """Enable RLS on ``table`` if it exists, no-op otherwise."""
    op.execute(
        f"""
        DO $$
        BEGIN
            IF to_regclass('public.{table}') IS NOT NULL THEN
                EXECUTE 'ALTER TABLE {table} ENABLE ROW LEVEL SECURITY';
            END IF;
        END
        $$
        """,
    )


def _disable_rls(table: str) -> None:
    """Disable RLS on ``table`` if it exists (used by downgrade)."""
    op.execute(
        f"""
        DO $$
        BEGIN
            IF to_regclass('public.{table}') IS NOT NULL THEN
                EXECUTE 'ALTER TABLE {table} DISABLE ROW LEVEL SECURITY';
            END IF;
        END
        $$
        """,
    )


def _create_user_scoped_policies(table: str) -> None:
    """Apply the SELECT + ALL policies keyed off ``user_id`` to ``table``.

    Mirrors :func:`_replace_user_scoped_policies` in migration 0009 —
    same fail-closed predicate so every user-scoped table on the
    cluster shares one truth. ``DROP POLICY IF EXISTS`` first so the
    migration is idempotent; the ``DO`` block silently no-ops when
    the table is missing.
    """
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


def _create_admin_only_policies(table: str) -> None:
    """Apply admin-only SELECT + ALL policies (no ``user_id`` column)."""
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


def _drop_policies_user_scoped(table: str) -> None:
    """Drop per-user policies; called on downgrade."""
    select_pol = f"{table}_tenant_select"
    modify_pol = f"{table}_tenant_modify"
    op.execute(
        f"""
        DO $$
        BEGIN
            IF to_regclass('public.{table}') IS NOT NULL THEN
                EXECUTE 'DROP POLICY IF EXISTS {select_pol} ON {table}';
                EXECUTE 'DROP POLICY IF EXISTS {modify_pol} ON {table}';
            END IF;
        END
        $$
        """,
    )


def _drop_policies_admin_only(table: str) -> None:
    """Drop admin-only policies; called on downgrade."""
    select_pol = f"{table}_admin_select"
    modify_pol = f"{table}_admin_modify"
    op.execute(
        f"""
        DO $$
        BEGIN
            IF to_regclass('public.{table}') IS NOT NULL THEN
                EXECUTE 'DROP POLICY IF EXISTS {select_pol} ON {table}';
                EXECUTE 'DROP POLICY IF EXISTS {modify_pol} ON {table}';
            END IF;
        END
        $$
        """,
    )


def upgrade() -> None:
    """Enable RLS + install policies on the three previously-unprotected tables."""
    for table in _USER_SCOPED_TABLES:
        _enable_rls(table)
        _create_user_scoped_policies(table)
    for table in _ADMIN_ONLY_TABLES:
        _enable_rls(table)
        _create_admin_only_policies(table)


def downgrade() -> None:
    """Drop the policies and disable RLS on the three tables (matches pre-fix state)."""
    for table in _USER_SCOPED_TABLES:
        _drop_policies_user_scoped(table)
        _disable_rls(table)
    for table in _ADMIN_ONLY_TABLES:
        _drop_policies_admin_only(table)
        _disable_rls(table)
