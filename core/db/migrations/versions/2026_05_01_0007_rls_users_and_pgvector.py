"""MT-910 / MT-919 / MT-915 — RLS for ``users`` + ``agent_job_postings``.

Revision ID: 2026_05_01_0007
Revises:    2026_05_01_0003
Create Date: 2026-05-01

* ``users`` (MT-910): self-row policy keyed off ``id`` (PK), mirrors
  the COALESCE fail-closed predicate from 0009. Admins see every row.
* ``agent_job_postings`` (MT-919): admin-only. Dedup callers stamp
  admin context; non-admin request paths see an empty result.
* MT-956 GRANT pattern for the runtime role on both tables.
* MT-915: codifies ``ALTER ROLE app_user_login BYPASSRLS`` so a
  fresh-DB deploy holds the score-worker contract.
"""

from __future__ import annotations

from alembic import op

revision: str = "2026_05_01_0007"
down_revision: str | None = "2026_05_01_0003"
branch_labels = None
depends_on = None


# Reusable SQL fragments — admin branch is COALESCE-fail-closed; user
# branch requires the session var to be non-NULL and non-empty before
# comparing. Inner single quotes are written directly because the
# enclosing EXECUTE statement uses Postgres dollar-quoting ($cmd$…$cmd$),
# not single quotes — no escaping ambiguity.
_ADMIN = (
    "COALESCE(current_setting('app.current_user_is_admin', true), 'false') "
    "= 'true'"
)
_USER_ID_NONEMPTY = (
    "current_setting('app.current_user_id', true) IS NOT NULL "
    "AND current_setting('app.current_user_id', true) <> ''"
)


def _exec_if_table(table: str, sql: str) -> None:
    """Execute ``sql`` only when ``table`` exists — idempotent guard.

    Wraps the statements in a DO block; inner statements use
    dollar-quoted EXECUTE so embedded single quotes never collide with
    the SQL quoting layer.
    """
    op.execute(
        f"DO $$ BEGIN IF to_regclass('public.{table}') IS NOT NULL THEN "
        f"{sql} END IF; END $$"
    )


def _exec_if_role(role: str, sql: str) -> None:
    """Execute ``sql`` only when ``role`` exists in ``pg_roles``."""
    op.execute(
        f"DO $$ BEGIN IF EXISTS (SELECT 1 FROM pg_roles "
        f"WHERE rolname = '{role}') THEN {sql} END IF; END $$"
    )


def _users_self_predicate() -> str:
    """``users`` PK is ``id`` — predicate compares ``id::text``."""
    return (
        f"({_ADMIN} OR ({_USER_ID_NONEMPTY} "
        f"AND id::text = current_setting('app.current_user_id', true)))"
    )


def upgrade() -> None:
    """Enable RLS, install policies, codify BYPASSRLS."""
    # MT-910: users self-row policy keyed off ``id`` (the PK).
    pred = _users_self_predicate()
    _exec_if_table(
        "users",
        "EXECUTE $cmd$ALTER TABLE users ENABLE ROW LEVEL SECURITY$cmd$;"
        "EXECUTE $cmd$DROP POLICY IF EXISTS users_self_select ON users$cmd$;"
        "EXECUTE $cmd$DROP POLICY IF EXISTS users_self_modify ON users$cmd$;"
        f"EXECUTE $cmd$CREATE POLICY users_self_select ON users "
        f"FOR SELECT USING ({pred})$cmd$;"
        f"EXECUTE $cmd$CREATE POLICY users_self_modify ON users "
        f"FOR ALL USING ({pred}) WITH CHECK ({pred})$cmd$;",
    )
    # MT-956: explicit GRANT — the 0005 default-priv fix only covers
    # tables CREATED after it ran; ``users`` predates that.
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON users TO app_user_login;",
    )

    # MT-919: agent_job_postings admin-only. Non-admin contexts see empty.
    _exec_if_table(
        "agent_job_postings",
        "EXECUTE $cmd$ALTER TABLE agent_job_postings ENABLE ROW LEVEL "
        "SECURITY$cmd$;"
        "EXECUTE $cmd$DROP POLICY IF EXISTS agent_job_postings_admin_select "
        "ON agent_job_postings$cmd$;"
        "EXECUTE $cmd$DROP POLICY IF EXISTS agent_job_postings_admin_modify "
        "ON agent_job_postings$cmd$;"
        f"EXECUTE $cmd$CREATE POLICY agent_job_postings_admin_select "
        f"ON agent_job_postings FOR SELECT USING ({_ADMIN})$cmd$;"
        f"EXECUTE $cmd$CREATE POLICY agent_job_postings_admin_modify "
        f"ON agent_job_postings FOR ALL USING ({_ADMIN}) "
        f"WITH CHECK ({_ADMIN})$cmd$;",
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON agent_job_postings "
        "TO app_user_login;",
    )

    # MT-915: codify BYPASSRLS so a fresh DB holds the worker contract.
    _exec_if_role(
        "app_user_login",
        "EXECUTE $cmd$ALTER ROLE app_user_login BYPASSRLS$cmd$;",
    )


def downgrade() -> None:
    """Drop policies + revoke GRANTs; keep BYPASSRLS in place."""
    # BYPASSRLS NOT cleared — operators rely on it outside the chain.
    _exec_if_table(
        "users",
        "EXECUTE $cmd$DROP POLICY IF EXISTS users_self_select ON users$cmd$;"
        "EXECUTE $cmd$DROP POLICY IF EXISTS users_self_modify ON users$cmd$;"
        "EXECUTE $cmd$ALTER TABLE users DISABLE ROW LEVEL SECURITY$cmd$;",
    )
    op.execute(
        "REVOKE SELECT, INSERT, UPDATE, DELETE ON users FROM app_user_login;",
    )
    _exec_if_table(
        "agent_job_postings",
        "EXECUTE $cmd$DROP POLICY IF EXISTS agent_job_postings_admin_select "
        "ON agent_job_postings$cmd$;"
        "EXECUTE $cmd$DROP POLICY IF EXISTS agent_job_postings_admin_modify "
        "ON agent_job_postings$cmd$;"
        "EXECUTE $cmd$ALTER TABLE agent_job_postings DISABLE ROW LEVEL "
        "SECURITY$cmd$;",
    )
    op.execute(
        "REVOKE SELECT, INSERT, UPDATE, DELETE ON agent_job_postings "
        "FROM app_user_login;",
    )
