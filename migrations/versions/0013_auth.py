"""Authenticated multi-user identity, invitations, magic links, and admin audit.

Revision ID: 0013_auth
Revises: 0012_notifications
Create Date: 2026-12-08

Adds the authenticated-mode identity surface on top of the local single-user
baseline:

* ``users`` gains ``email``, ``role`` (``admin`` or ``member``), ``status``,
  ``deactivated_at`` and ``deleted_at``. The local owner stays the holder of
  ``is_owner``; an account is an administrator when ``is_owner`` is true or its
  role is ``admin``.
* ``user_sessions`` gains ``csrf_hash`` so the request CSRF token is bound to
  the server-side session instead of being trusted from a cookie alone.
* ``invitations`` are owner-issued, single-use account invitations.
* ``user_login_tokens`` are single-use magic-link tokens.
* ``audit_events`` is append-only: the application role may insert (through the
  admin role stamp) and read as an administrator, never update or delete.

Row-level security stays in force. Anonymous pre-authentication lookups (session
resolution, magic-link consumption, invitation acceptance) cannot carry a user
identity, so they use a narrow policy keyed on the transaction setting
``app.auth_lookup_token`` that matches exactly one token hash. Administrative
reads and writes are gated by the transaction setting ``app.current_user_role``,
which only the application stamps after resolving a verified session (or, in
local mode, the owner). The per-user mutation functions validate both the actor
stamp and the role stamp before touching another account.

Downgrade removes every policy, function, table, index and column this revision
created; the identity baseline from ``0001_identity`` is untouched.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0013_auth"
down_revision: str | None = "0012_notifications"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "hireex_app"
SEARCH_PATH = "SET search_path = pg_catalog, public, pg_temp"
CURRENT_USER = "NULLIF(current_setting('app.current_user_id', true), '')::uuid"
CURRENT_ROLE = "NULLIF(current_setting('app.current_user_role', true), '')"
LOOKUP_TOKEN = "NULLIF(current_setting('app.auth_lookup_token', true), '')"
LOGIN_EMAIL = "NULLIF(current_setting('app.login_email', true), '')"
IS_ADMIN = f"{CURRENT_ROLE} IN ('owner', 'admin')"
# Every table the privacy deletion path removes per-user rows from. Purge and
# administrative deletion policies are added for the same fixed list; no table
# name ever comes from a request.
USER_TABLES: tuple[str, ...] = (
    "agent_signal_consumptions",
    "agent_signals",
    "hunt_results",
    "agent_probes",
    "agent_queries",
    "watched_companies",
    "run_events",
    "discovery_runs",
    "user_job_events",
    "user_job_states",
    "job_scores",
    "notifications",
    "notification_preferences",
    "user_profiles",
    "user_settings",
    "user_sessions",
)

SET_USER_STATE = f"""
CREATE FUNCTION public.hireex_set_user_state(
    p_actor uuid,
    p_target uuid,
    p_state text
) RETURNS jsonb
LANGUAGE plpgsql
SECURITY DEFINER
{SEARCH_PATH}
AS $function$
DECLARE
    v_actor uuid := NULLIF(current_setting('app.current_user_id', true), '')::uuid;
    v_role text := NULLIF(current_setting('app.current_user_role', true), '');
    v_target public.users%ROWTYPE;
BEGIN
    IF v_role IS NULL OR v_role NOT IN ('owner', 'admin') OR v_actor IS DISTINCT FROM p_actor THEN
        RAISE EXCEPTION 'admin authorization required' USING ERRCODE = '42501';
    END IF;
    IF p_actor = p_target THEN
        RAISE EXCEPTION 'administrators cannot change their own account here'
            USING ERRCODE = '22023';
    END IF;
    IF p_state NOT IN ('active', 'deactivated', 'deleted', 'restored') THEN
        RAISE EXCEPTION 'unknown account state' USING ERRCODE = '22023';
    END IF;
    SELECT * INTO v_target FROM public.users WHERE id = p_target FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'account not found' USING ERRCODE = 'P0002';
    END IF;
    IF v_target.is_owner THEN
        RAISE EXCEPTION 'the owner account cannot be changed here' USING ERRCODE = '42501';
    END IF;

    IF p_state = 'deactivated' THEN
        UPDATE public.users
        SET status = 'deactivated', deactivated_at = now()
        WHERE id = p_target;
        UPDATE public.user_sessions
        SET revoked_at = now()
        WHERE user_id = p_target AND revoked_at IS NULL;
    ELSIF p_state = 'deleted' THEN
        UPDATE public.users
        SET status = 'deactivated', deactivated_at = now(), deleted_at = now()
        WHERE id = p_target;
        UPDATE public.user_sessions
        SET revoked_at = now()
        WHERE user_id = p_target AND revoked_at IS NULL;
    ELSIF p_state = 'restored' THEN
        UPDATE public.users
        SET status = 'active', deactivated_at = NULL, deleted_at = NULL
        WHERE id = p_target;
    ELSE
        UPDATE public.users
        SET status = 'active', deactivated_at = NULL
        WHERE id = p_target;
    END IF;

    RETURN jsonb_build_object(
        'id', p_target,
        'status', (SELECT status FROM public.users WHERE id = p_target),
        'deleted', (SELECT deleted_at IS NOT NULL FROM public.users WHERE id = p_target)
    );
END
$function$;
"""

PURGE_USER = f"""
CREATE FUNCTION public.hireex_purge_user(
    p_actor uuid,
    p_target uuid
) RETURNS jsonb
LANGUAGE plpgsql
SECURITY DEFINER
{SEARCH_PATH}
AS $function$
DECLARE
    v_actor uuid := NULLIF(current_setting('app.current_user_id', true), '')::uuid;
    v_role text := NULLIF(current_setting('app.current_user_role', true), '');
    v_target public.users%ROWTYPE;
    v_counts jsonb := '{{}}'::jsonb;
    v_count bigint;
    v_table text;
BEGIN
    IF v_role IS NULL OR v_role NOT IN ('owner', 'admin') OR v_actor IS DISTINCT FROM p_actor THEN
        RAISE EXCEPTION 'admin authorization required' USING ERRCODE = '42501';
    END IF;
    IF p_actor = p_target THEN
        RAISE EXCEPTION 'administrators cannot purge their own account' USING ERRCODE = '22023';
    END IF;
    SELECT * INTO v_target FROM public.users WHERE id = p_target FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'account not found' USING ERRCODE = 'P0002';
    END IF;
    IF v_target.is_owner THEN
        RAISE EXCEPTION 'the owner account cannot be purged' USING ERRCODE = '42501';
    END IF;
    IF v_target.deleted_at IS NULL THEN
        RAISE EXCEPTION 'account must be deleted before it can be purged'
            USING ERRCODE = '22023';
    END IF;

    FOREACH v_table IN ARRAY ARRAY[{", ".join(repr(name) for name in USER_TABLES)}] LOOP
        EXECUTE format('DELETE FROM public.%I WHERE user_id = $1', v_table)
        USING p_target;
        GET DIAGNOSTICS v_count = ROW_COUNT;
        v_counts := v_counts || jsonb_build_object(v_table, v_count);
    END LOOP;
    DELETE FROM public.users WHERE id = p_target;
    v_counts := v_counts || jsonb_build_object('users', 1);

    RETURN jsonb_build_object('id', p_target, 'deleted', v_counts);
END
$function$;
"""


def _grant(sql: str) -> None:
    op.execute(sql)


def upgrade() -> None:
    op.add_column("users", sa.Column("email", sa.Text(), nullable=True))
    op.add_column(
        "users",
        sa.Column(
            "role",
            sa.String(length=16),
            server_default=sa.text("'member'"),
            nullable=False,
        ),
    )
    op.add_column(
        "users",
        sa.Column(
            "status",
            sa.String(length=16),
            server_default=sa.text("'active'"),
            nullable=False,
        ),
    )
    op.add_column(
        "users", sa.Column("deactivated_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column("users", sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True))
    op.create_check_constraint(
        "users_role_check", "users", sa.text("role IN ('admin', 'member')")
    )
    op.create_check_constraint(
        "users_status_check", "users", sa.text("status IN ('active', 'deactivated')")
    )
    op.create_index(
        "users_email_key",
        "users",
        [sa.text("lower(email)")],
        unique=True,
        postgresql_where=sa.text("email IS NOT NULL"),
    )
    op.add_column("user_sessions", sa.Column("csrf_hash", sa.Text(), nullable=True))

    op.create_table(
        "invitations",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("email", sa.Text(), nullable=False),
        sa.Column(
            "role",
            sa.String(length=16),
            server_default=sa.text("'member'"),
            nullable=False,
        ),
        sa.Column("token_hash", sa.Text(), nullable=False),
        sa.Column("created_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("accepted_user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("role IN ('admin', 'member')", name="invitations_role_check"),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name="invitations_created_by_fkey",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["accepted_user_id"],
            ["users.id"],
            name="invitations_accepted_user_id_fkey",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="invitations_pkey"),
        sa.UniqueConstraint("token_hash", name="invitations_token_hash_key"),
    )
    op.create_index("invitations_email_idx", "invitations", [sa.text("lower(email)")])

    op.create_table(
        "user_login_tokens",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("token_hash", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="user_login_tokens_user_id_fkey",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="user_login_tokens_pkey"),
        sa.UniqueConstraint("token_hash", name="user_login_tokens_token_hash_key"),
    )

    op.create_table(
        "audit_events",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("actor_user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("target_user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "detail",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="audit_events_pkey"),
    )
    op.create_index("audit_events_created_idx", "audit_events", ["created_at"])

    for table in ("invitations", "user_login_tokens", "audit_events"):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")

    # users: administrators may read every account; the login lookup may read
    # only the account matching the requested email; invitation acceptance may
    # create exactly one member account.
    op.execute(
        f"CREATE POLICY users_admin_read ON users FOR SELECT USING ({IS_ADMIN})"
    )
    op.execute(
        f"""
        CREATE POLICY users_login_lookup ON users
        FOR SELECT
        USING (email IS NOT NULL AND lower(email) = lower({LOGIN_EMAIL}))
        """
    )
    op.execute(
        """
        CREATE POLICY users_invitation_insert ON users
        FOR INSERT
        WITH CHECK (current_setting('app.invitation_signup', true) = '1')
        """
    )
    op.execute(
        """
        CREATE POLICY users_invitation_read ON users
        FOR SELECT
        USING (current_setting('app.invitation_signup', true) = '1')
        """
    )

    # Sessions: administrators see and revoke any session; the pre-auth
    # resolver sees exactly the one hashed token presented.
    op.execute(
        f"CREATE POLICY user_sessions_admin ON user_sessions FOR ALL USING ({IS_ADMIN}) "
        f"WITH CHECK ({IS_ADMIN})"
    )
    op.execute(
        f"""
        CREATE POLICY user_sessions_preauth ON user_sessions
        FOR SELECT
        USING (token_hash = {LOOKUP_TOKEN})
        """
    )

    # Invitations: administrators manage them; acceptance may update/re-read
    # exactly the presented invitation token.
    op.execute(
        f"CREATE POLICY invitations_admin ON invitations FOR ALL USING ({IS_ADMIN}) "
        f"WITH CHECK ({IS_ADMIN})"
    )
    op.execute(
        f"""
        CREATE POLICY invitations_accept ON invitations
        FOR UPDATE
        USING (token_hash = {LOOKUP_TOKEN})
        WITH CHECK (true)
        """
    )
    op.execute(
        f"""
        CREATE POLICY invitations_accept_read ON invitations
        FOR SELECT
        USING (token_hash = {LOOKUP_TOKEN})
        """
    )

    # Magic links: insert is allowed for the login request path; consumption
    # may select/update exactly the presented token.
    op.execute(
        "CREATE POLICY login_tokens_insert ON user_login_tokens FOR INSERT WITH CHECK (true)"
    )
    op.execute(
        f"""
        CREATE POLICY login_tokens_lookup ON user_login_tokens
        FOR SELECT
        USING (token_hash = {LOOKUP_TOKEN})
        """
    )
    op.execute(
        f"""
        CREATE POLICY login_tokens_consume ON user_login_tokens
        FOR UPDATE
        USING (token_hash = {LOOKUP_TOKEN} AND consumed_at IS NULL)
        WITH CHECK (token_hash = {LOOKUP_TOKEN})
        """
    )

    # Audit: administrators read and insert; nothing may update or delete.
    op.execute(
        f"CREATE POLICY audit_admin_read ON audit_events FOR SELECT USING ({IS_ADMIN})"
    )
    op.execute(
        f"CREATE POLICY audit_admin_insert ON audit_events FOR INSERT WITH CHECK ({IS_ADMIN})"
    )

    # Discovery runs: administrators read any run and may stop one, but user
    # data outside the run row is not writable through this policy.
    op.execute(
        f"CREATE POLICY discovery_runs_admin_read ON discovery_runs "
        f"FOR SELECT USING ({IS_ADMIN})"
    )
    op.execute(
        f"CREATE POLICY discovery_runs_admin_update ON discovery_runs "
        f"FOR UPDATE USING ({IS_ADMIN}) WITH CHECK ({IS_ADMIN})"
    )

    for table in USER_TABLES:
        op.execute(
            f"CREATE POLICY {table}_admin_delete ON {table} "
            f"FOR DELETE USING ({IS_ADMIN})"
        )

    # An administrative stop is a distinct actor from the user, a system limit
    # and automatic failure; widen the existing check without touching 0009.
    op.drop_constraint(
        "discovery_runs_stop_actor_check", "discovery_runs", type_="check"
    )
    op.create_check_constraint(
        "discovery_runs_stop_actor_check",
        "discovery_runs",
        sa.text(
            "stop_actor IS NULL OR stop_actor IN ('user', 'system', 'limit', 'admin')"
        ),
    )

    op.execute(SET_USER_STATE)
    op.execute(PURGE_USER)

    op.execute(f"GRANT SELECT, INSERT, UPDATE ON invitations TO {APP_ROLE}")
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON user_login_tokens TO {APP_ROLE}")
    op.execute(f"GRANT SELECT, INSERT ON audit_events TO {APP_ROLE}")
    op.execute(f"GRANT USAGE ON SEQUENCE audit_events_id_seq TO {APP_ROLE}")
    op.execute(
        "GRANT EXECUTE ON FUNCTION public.hireex_set_user_state(uuid, uuid, text) "
        f"TO {APP_ROLE}"
    )
    op.execute(f"GRANT EXECUTE ON FUNCTION public.hireex_purge_user(uuid, uuid) TO {APP_ROLE}")


def downgrade() -> None:
    op.execute(
        f"REVOKE EXECUTE ON FUNCTION public.hireex_purge_user(uuid, uuid) FROM {APP_ROLE}"
    )
    op.execute(
        "REVOKE EXECUTE ON FUNCTION public.hireex_set_user_state(uuid, uuid, text) "
        f"FROM {APP_ROLE}"
    )
    op.execute("DROP FUNCTION IF EXISTS public.hireex_purge_user(uuid, uuid)")
    op.execute("DROP FUNCTION IF EXISTS public.hireex_set_user_state(uuid, uuid, text)")

    op.execute("UPDATE discovery_runs SET stop_actor = 'user' WHERE stop_actor = 'admin'")
    op.drop_constraint(
        "discovery_runs_stop_actor_check", "discovery_runs", type_="check"
    )
    op.create_check_constraint(
        "discovery_runs_stop_actor_check",
        "discovery_runs",
        sa.text("stop_actor IS NULL OR stop_actor IN ('user', 'system', 'limit')"),
    )

    for table in USER_TABLES:
        op.execute(f"DROP POLICY IF EXISTS {table}_admin_delete ON {table}")

    op.execute("DROP POLICY IF EXISTS discovery_runs_admin_update ON discovery_runs")
    op.execute("DROP POLICY IF EXISTS discovery_runs_admin_read ON discovery_runs")
    op.execute("DROP POLICY IF EXISTS audit_admin_insert ON audit_events")
    op.execute("DROP POLICY IF EXISTS audit_admin_read ON audit_events")
    op.execute("DROP POLICY IF EXISTS login_tokens_consume ON user_login_tokens")
    op.execute("DROP POLICY IF EXISTS login_tokens_lookup ON user_login_tokens")
    op.execute("DROP POLICY IF EXISTS login_tokens_insert ON user_login_tokens")
    op.execute("DROP POLICY IF EXISTS invitations_accept_read ON invitations")
    op.execute("DROP POLICY IF EXISTS invitations_accept ON invitations")
    op.execute("DROP POLICY IF EXISTS invitations_admin ON invitations")
    op.execute("DROP POLICY IF EXISTS user_sessions_preauth ON user_sessions")
    op.execute("DROP POLICY IF EXISTS user_sessions_admin ON user_sessions")
    op.execute("DROP POLICY IF EXISTS users_invitation_read ON users")
    op.execute("DROP POLICY IF EXISTS users_invitation_insert ON users")
    op.execute("DROP POLICY IF EXISTS users_login_lookup ON users")
    op.execute("DROP POLICY IF EXISTS users_admin_read ON users")

    op.drop_index("audit_events_created_idx", table_name="audit_events")
    op.drop_table("audit_events")
    op.drop_table("user_login_tokens")
    op.drop_index("invitations_email_idx", table_name="invitations")
    op.drop_table("invitations")
    op.drop_column("user_sessions", "csrf_hash")
    op.drop_index("users_email_key", table_name="users")
    op.drop_constraint("users_status_check", "users", type_="check")
    op.drop_constraint("users_role_check", "users", type_="check")
    op.drop_column("users", "deleted_at")
    op.drop_column("users", "deactivated_at")
    op.drop_column("users", "status")
    op.drop_column("users", "role")
    op.drop_column("users", "email")
