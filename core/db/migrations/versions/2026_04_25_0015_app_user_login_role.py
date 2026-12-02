"""MT-26: Create app_user_login — a LOGIN role that inherits app_user's RLS.

Revision ID: 2026_04_25_0015
Revises:    2026_04_25_0014
Create Date: 2026-04-25

Ticket: ``dev/tickets/open/2026-04-25-mt-26-rls-superuser-bypass.md``

The runtime DSN previously connected as ``postgres``, which is a superuser
in standard Postgres (not in the supabase image, but still not ``app_user``
— the role whose RLS policies gate per-user row visibility). Result: every
SELECT against user-scoped tables returned the full table regardless of
stamped session vars.

Fix: introduce ``app_user_login`` — a LOGIN-capable role that is a member
of ``app_user`` (NOLOGIN). Because it inherits ``app_user``'s attributes
and is NOT a superuser, Postgres evaluates RLS on every query it issues.

Role design
-----------
* ``app_user_login`` LOGIN INHERIT IN ROLE app_user
  — can authenticate (has LOGIN); inherits ``app_user``'s GRANTs.
* No SUPERUSER / BYPASSRLS attributes, so RLS fires unconditionally.
* Password is set to NULL here; the operator MUST set a real password via
  ``ALTER ROLE app_user_login PASSWORD '...'`` before switching the DSN.

Downgrade
---------
Drops ``app_user_login`` only when no active sessions hold the role.
In practice: stop the api + api-worker containers first, then downgrade.
"""

from __future__ import annotations

from alembic import op

revision = "2026_04_25_0015"
down_revision = "2026_04_25_0014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create the app_user_login role (LOGIN, IN ROLE app_user, no password)."""
    # Idempotent: skip silently if the role already exists.
    op.execute(
        """
        DO $$ BEGIN
            CREATE ROLE app_user_login
                LOGIN
                INHERIT
                IN ROLE app_user;
        EXCEPTION WHEN duplicate_object THEN NULL;
        END $$;
        """,
    )
    # Ensure SELECT privileges on all public tables that RLS covers.
    # ``app_user`` already holds USAGE on the schema from migration 0013;
    # the GRANT here is belt-and-suspenders for envs where table-level
    # grants were applied to app_user directly rather than via membership.
    op.execute("GRANT USAGE ON SCHEMA public TO app_user_login")
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE "
        "ON ALL TABLES IN SCHEMA public TO app_user_login",
    )
    op.execute(
        "GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO app_user_login",
    )


def downgrade() -> None:
    """Drop app_user_login — stop api + api-worker containers first."""
    op.execute(
        """
        DO $$ BEGIN
            DROP ROLE IF EXISTS app_user_login;
        EXCEPTION WHEN dependent_objects_still_exist THEN
            RAISE NOTICE 'app_user_login has active sessions; stop the '
                         'api containers before downgrading MT-26.';
        END $$;
        """,
    )
