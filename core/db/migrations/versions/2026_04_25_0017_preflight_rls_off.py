"""Disable RLS on the preflight invitation tables.

Revision ID: 2026_04_25_0017
Revises:    2026_04_25_0016
Create Date: 2026-04-25

The pre-auth login flow inserts into ``pending_invitations`` (Branch 3:
unknown emails request access) and reads ``approved_invitations``
(Branch 2: live mode or already-approved emails). Both happen BEFORE
the user has a session, so ``app.current_user_is_admin`` is unset and
the RLS policies installed by 0013 reject the operation:

* SELECT on ``approved_invitations`` returns 0 rows → ``is_email_approved``
  returns False → flow falls into Branch 3.
* INSERT into ``pending_invitations`` raises
  ``InsufficientPrivilegeError: new row violates row-level security
  policy for table "pending_invitations"`` → /auth/login 500s.

Disable RLS on these two tables. The data they hold is just email
addresses + approval timestamps — not sensitive, and the security
boundary lives in:
  - the gating logic of /auth/login itself (Branch 1 ultra-admin check
    via env-pinned allowlist; not DB-trusted),
  - the require_ultra_admin dep on every /admin/invitations/* mutation
    route.

Also explicitly GRANT the table privileges to ``app_user`` and
``app_user_login`` so post-MT-26 connections can read/write without
relying on the legacy RLS-bypass-via-permissions chain.
"""

from __future__ import annotations

from alembic import op

revision = "2026_04_25_0017"
down_revision = "2026_04_25_0016"
branch_labels = None
depends_on = None


_TABLES = ("pending_invitations", "approved_invitations")


def upgrade() -> None:
    for tbl in _TABLES:
        op.execute(f"ALTER TABLE {tbl} DISABLE ROW LEVEL SECURITY")
    # Grant explicit DML to the runtime + login roles. NOOP when the
    # privileges are already present; safe to re-run.
    for role in ("app_user", "app_user_login"):
        op.execute(
            f"DO $$ BEGIN "
            f"  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname='{role}') THEN "
            f"    EXECUTE 'GRANT SELECT, INSERT, UPDATE, DELETE ON pending_invitations TO {role}'; "
            f"    EXECUTE 'GRANT SELECT ON approved_invitations TO {role}'; "
            f"  END IF; "
            f"END $$;",
        )


def downgrade() -> None:
    for tbl in _TABLES:
        op.execute(f"ALTER TABLE {tbl} ENABLE ROW LEVEL SECURITY")
