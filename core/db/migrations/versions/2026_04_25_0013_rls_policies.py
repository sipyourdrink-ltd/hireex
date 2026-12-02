"""MT-24: PostgreSQL Row-Level Security policies (defence-in-depth tenant isolation).

Revision ID: 2026_04_25_0013
Revises:    2026_04_25_0010
Create Date: 2026-04-25

Ticket: ``dev/tickets/open/2026-04-25-mt-24-postgres-rls-policies.md``.

Today's tenant isolation is application-layer: every API route filters
by ``current_user.id`` in its WHERE clause. RLS is the SECOND defence
— even if the app code forgets ``WHERE user_id = …``, Postgres returns
no rows. App-layer filter + RLS = two independent guards.

Two roles share the same database:

* ``app_user``  — runtime app role (used by FastAPI / RQ workers).
                  RLS applies. Logs in with the runtime DSN.
* ``app_admin`` — privileged role (Alembic, MT-13 maintenance scheduler).
                  ``BYPASSRLS``. Reads / writes every user's data.

Every per-request session sets two session vars via
``set_config(..., true)`` (transaction-local, auto-cleared on commit):

* ``app.current_user_id``       — UUID of the resolved ``users.id``.
* ``app.current_user_is_admin`` — ``'true'`` for admins, else ``'false'``.

Each user-scoped table gets two policies:

* ``<table>_tenant_select``  — ``FOR SELECT``  using row-vs-session-user.
* ``<table>_tenant_modify``  — ``FOR ALL``     same predicate, with
                                                ``WITH CHECK`` to gate
                                                writes on the same id.

Strict additive: no ``DROP TABLE`` / ``op.drop_*`` in :func:`upgrade`.
``downgrade`` peels back the policies + role grants but leaves the
roles in place (dropping a role with active grants is destructive and
would require a full ownership re-shuffle).

Per ticket §"Tables that get RLS" the following tables are covered.
The MT-19 trio (``pending_invitations`` / ``approved_invitations`` /
``admin_audit``) and ``webhook_inbox`` get the admin-only policy. The
chain order is ``0010 → 0011 (MT-19) → 0012 (MT-23) → 0013 (RLS)``,
so the MT-19 tables exist before this migration runs; the
``to_regclass`` guards remain as a defensive belt for partial replays
and downstream environments that branch the chain.
"""

from __future__ import annotations

from alembic import op

revision = "2026_04_25_0013"
# Linear chain. Orchestrator may re-point this to ``2026_04_25_0012``
# at integration if MT-23 lands first; the policies are agnostic to the
# preceding columns.
down_revision = "2026_04_25_0012"
branch_labels = None
depends_on = None


# ---------------------------------------------------------------------
# Tables that get the per-user RLS policy. Most key off ``user_id``;
# ``score_reuse_audit`` keys off ``user_id`` (consumer view) — the
# donor view is admin-only, enforced by app code, per ticket note.
# ---------------------------------------------------------------------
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
)


# ---------------------------------------------------------------------
# Tables that exist as admin-only surfaces (no ``user_id`` column or
# semantically admin-curated) — visible to admins, opaque to users.
# Per ticket: pending_invitations / approved_invitations / admin_audit
# (MT-19) + webhook_inbox.
# ---------------------------------------------------------------------
_ADMIN_ONLY_TABLES: tuple[str, ...] = (
    "pending_invitations",
    "approved_invitations",
    "admin_audit",
    "webhook_inbox",
)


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


def _drop_policy_if_exists(table: str, policy: str) -> None:
    """``DROP POLICY IF EXISTS`` wrapped so the table-not-present case is silent.

    Postgres' ``DROP POLICY IF EXISTS`` errors on a missing TABLE (only
    the POLICY part is conditional), hence the explicit guard.
    """
    op.execute(
        f"""
        DO $$
        BEGIN
            IF to_regclass('public.{table}') IS NOT NULL THEN
                EXECUTE 'DROP POLICY IF EXISTS {policy} ON {table}';
            END IF;
        END
        $$
        """,
    )


def _create_user_scoped_policies(table: str) -> None:
    """Apply the SELECT + ALL policies keyed off ``user_id`` to ``table``.

    Wrapped in a ``DO`` block so missing tables (MT-19 not yet shipped)
    are silently skipped. ``DROP POLICY IF EXISTS`` is emitted first so
    re-running the migration is idempotent.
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


def _create_admin_only_policies(table: str) -> None:
    """Apply admin-only SELECT + ALL policies (no ``user_id`` column).

    The predicate ``current_user_is_admin = 'true'`` is the sole gate;
    every non-admin session sees an empty result set. Maintenance jobs
    bypass via ``BYPASSRLS`` on the ``app_admin`` role.
    """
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


def upgrade() -> None:
    """Create roles, enable RLS, and install the per-table policies."""
    # ---- 1. Idempotent role creation. ``app_admin`` carries
    #         ``BYPASSRLS`` so Alembic + the maintenance scheduler
    #         walk every user's rows by design.
    op.execute(
        """
        DO $$ BEGIN
            CREATE ROLE app_user NOLOGIN;
        EXCEPTION WHEN duplicate_object THEN NULL;
        END $$;
        """,
    )
    op.execute(
        """
        DO $$ BEGIN
            CREATE ROLE app_admin LOGIN BYPASSRLS;
        EXCEPTION WHEN duplicate_object THEN NULL;
        END $$;
        """,
    )
    # ---- 2. The current bootstrap superuser inherits ``app_user``
    #         so a plain ``\\c hireex postgres`` session also sees RLS.
    #         ``GRANT app_user TO CURRENT_USER`` is idempotent.
    op.execute("GRANT app_user TO CURRENT_USER")

    # ---- 3. Enable RLS + create per-user policies on every covered
    #         table. Missing tables (MT-19 not yet shipped) silently
    #         skip via the to_regclass guard.
    for table in _USER_SCOPED_TABLES:
        _enable_rls(table)
        _create_user_scoped_policies(table)

    for table in _ADMIN_ONLY_TABLES:
        _enable_rls(table)
        _create_admin_only_policies(table)


def downgrade() -> None:
    """Tear down the policies; leave the roles in place.

    Dropping a role with active grants is destructive and would require
    re-shuffling object ownership across every covered table. Roles are
    therefore retained on rollback — operators wipe them by hand if
    they really mean it (``DROP OWNED BY app_user; DROP ROLE app_user;``).
    """
    for table in _USER_SCOPED_TABLES:
        _drop_policy_if_exists(table, f"{table}_tenant_select")
        _drop_policy_if_exists(table, f"{table}_tenant_modify")
        op.execute(
            f"""
            DO $$ BEGIN
                IF to_regclass('public.{table}') IS NOT NULL THEN
                    EXECUTE 'ALTER TABLE {table} DISABLE ROW LEVEL SECURITY';
                END IF;
            END $$;
            """,
        )
    for table in _ADMIN_ONLY_TABLES:
        _drop_policy_if_exists(table, f"{table}_admin_select")
        _drop_policy_if_exists(table, f"{table}_admin_modify")
        op.execute(
            f"""
            DO $$ BEGIN
                IF to_regclass('public.{table}') IS NOT NULL THEN
                    EXECUTE 'ALTER TABLE {table} DISABLE ROW LEVEL SECURITY';
                END IF;
            END $$;
            """,
        )
