"""Bound anonymous demo identities and distinguish them from real accounts.

Demo identities expire after one hour. Issuance reaps expired identities and
serializes the global 1000-user cap in PostgreSQL, including across workers.
The application role gains only a parameterless synthetic-identity operation,
never general DELETE permission on users.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0017_demo_sessions"
down_revision = "0016_source_sync"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("demo_expires_at", sa.DateTime(timezone=True)))
    op.create_check_constraint(
        "users_demo_identity_check",
        "users",
        "demo_expires_at IS NULL OR (NOT is_owner AND email IS NULL AND role = 'member')",
    )
    op.create_index(
        "users_demo_expiry_idx", "users", ["demo_expires_at"],
        postgresql_where=sa.text("demo_expires_at IS NOT NULL"),
    )
    op.execute("""
        CREATE POLICY users_expired_demo_delete ON users FOR DELETE
        USING (demo_expires_at IS NOT NULL AND demo_expires_at <= CURRENT_TIMESTAMP)
    """)
    op.execute("""
        CREATE FUNCTION public.hireex_create_demo_user() RETURNS uuid
        LANGUAGE plpgsql SECURITY DEFINER
        SET search_path = pg_catalog, public, pg_temp
        AS $function$
        DECLARE
            new_id uuid;
        BEGIN
            PERFORM pg_advisory_xact_lock(684726193151::bigint);
            PERFORM set_config('app.invitation_signup', '1', true);
            DELETE FROM public.users
            WHERE demo_expires_at IS NOT NULL AND demo_expires_at <= CURRENT_TIMESTAMP;
            IF (SELECT count(*) FROM public.users WHERE demo_expires_at IS NOT NULL) >= 1000 THEN
                RETURN NULL;
            END IF;
            INSERT INTO public.users (is_owner, email, role, status, demo_expires_at)
            VALUES (false, NULL, 'member', 'active', CURRENT_TIMESTAMP + interval '1 hour')
            RETURNING id INTO new_id;
            RETURN new_id;
        END
        $function$;
    """)
    op.execute("REVOKE ALL ON FUNCTION public.hireex_create_demo_user() FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION public.hireex_create_demo_user() TO hireex_app")


def downgrade() -> None:
    op.execute("DROP FUNCTION public.hireex_create_demo_user()")
    op.execute("DROP POLICY users_expired_demo_delete ON users")
    op.drop_index("users_demo_expiry_idx", table_name="users")
    op.drop_constraint("users_demo_identity_check", "users", type_="check")
    op.drop_column("users", "demo_expires_at")
