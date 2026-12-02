"""MT-809 — pin ``email_outbox`` GRANT for ``app_user`` in migrations.

Revision ID: 2026_04_30_0004
Revises:    2026_04_30_0003
Create Date: 2026-04-30

Migration ``2026_04_26_0016_email_outbox`` ships the table; migration
``2026_04_27_0007_rls_agent_and_email_tables`` enables RLS + admin-only
policies on it. Neither GRANTs the runtime ``app_user`` role explicit
INSERT/UPDATE/SELECT — RLS-bypass-via-membership covered the gap on
the supabase image, but on a vanilla Postgres + ``GRANT app_user TO
CURRENT_USER`` chain the runtime role hit
``permission denied for table email_outbox`` on every
:func:`core.admin.email_client.send_email` call.

The polite-decline route (``POST /admin/invitations/{id}/reject``)
swallowed the resulting permission_denied exception in
:func:`core.admin.email_client._enqueue_outbox_row` and returned
``"failed"``. But the txn was already marked aborted, so the route's
follow-up ``write_audit`` raised ``InFailedSQLTransactionError`` and
the route 500'd. Operator saw a "Politely declined" toast (frontend
optimism) but no email arrived and no audit row landed.

The runtime hotfix was ``GRANT INSERT, UPDATE, SELECT ON email_outbox
TO app_user`` applied directly against prod. This migration makes that
the canonical schema state so a fresh DB / staging branch matches
prod without a manual ``psql`` step.

The route-side savepoint guard (MT-809 in
:func:`core.admin.email_client._enqueue_outbox_row`) is the second
line of defence — even if a future GRANT slip recurs, the savepoint
isolates the failure so the audit + status-flip still commit.
"""

from __future__ import annotations

from alembic import op

revision: str = "2026_04_30_0004"
down_revision: str | None = "2026_04_30_0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Grant DML on ``email_outbox`` to the runtime + login roles.

    Idempotent: ``GRANT`` is a no-op when the privileges are already
    present, and the ``DO`` block guards on role existence so a sqlite /
    bare-postgres test fixture without our roles defined still applies
    the migration without raising.
    """
    op.execute(
        """
        DO $$
        BEGIN
            IF to_regclass('public.email_outbox') IS NULL THEN
                RETURN;
            END IF;
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname='app_user') THEN
                EXECUTE 'GRANT SELECT, INSERT, UPDATE ON email_outbox TO app_user';
            END IF;
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname='app_user_login') THEN
                EXECUTE 'GRANT SELECT, INSERT, UPDATE ON email_outbox TO app_user_login';
            END IF;
        END
        $$
        """,
    )


def downgrade() -> None:
    """Revoke the GRANT (matches pre-MT-809 schema)."""
    op.execute(
        """
        DO $$
        BEGIN
            IF to_regclass('public.email_outbox') IS NULL THEN
                RETURN;
            END IF;
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname='app_user') THEN
                EXECUTE 'REVOKE SELECT, INSERT, UPDATE ON email_outbox FROM app_user';
            END IF;
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname='app_user_login') THEN
                EXECUTE 'REVOKE SELECT, INSERT, UPDATE ON email_outbox FROM app_user_login';
            END IF;
        END
        $$
        """,
    )
