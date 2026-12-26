"""Let an account be erased completely and expired records be purged.

The application role cannot delete accounts, sign-in tokens, invitations or the
append-only tables, so account deletion left the email address behind and no
retention window could be enforced. This revision adds narrow ``SECURITY
DEFINER`` operations instead of widening grants:

* ``hireex_erase_account()`` erases the calling account only;
* ``hireex_purge_user(actor, target)`` (administrators) now erases the same
  records, including the address on invitations and audit details;
* ``hireex_purge_expired(batch)`` deletes operational records about people once
  they are 29 days old, a bounded batch per table. The age is fixed here so a
  caller cannot shorten it.

The append-only triggers still refuse every update, and refuse a delete unless
one of these operations set ``app.erasure`` for its own transaction. The
application role has no ``DELETE`` grant on those tables either way.

Every table forces row-level security, which also filters the role that owns
the schema and these functions. A real install migrates as a plain role
(neither superuser nor ``BYPASSRLS``), so each table an operation touches gets
a policy for that role only, open while ``app.erasure`` is set. Each operation
sets it before its first read. ``hireex_app`` can set the same setting and
gains nothing: the policy does not apply to it.
"""

from __future__ import annotations

import importlib.util
from collections.abc import Sequence
from pathlib import Path
from types import ModuleType

from alembic import op

revision: str = "0024_erasure_retention"
down_revision: str | None = "0023_posting_observations"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "hireex_app"
SIGNATURE = "(uuid, uuid, text)"
SEARCH_PATH = "SET search_path = pg_catalog, public, pg_temp"

# Children first, so every table reports its own count instead of cascading.
ERASE_TABLES: tuple[str, ...] = (
    "agent_signal_consumptions",
    "agent_signals",
    "hunt_results",
    "agent_probes",
    "agent_queries",
    "watched_companies",
    "posting_observations",
    "discovery_run_postings",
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
    "user_login_tokens",
)

# Every table the operations read, update or delete from.
OWNER_POLICY_TABLES: tuple[str, ...] = (*ERASE_TABLES, "users", "invitations", "audit_events")
ERASING = "current_setting('app.erasure', true) = '1'"

# (table, predicate) pairs; ``v_cutoff`` is 29 days ago.
EXPIRED: tuple[tuple[str, str], ...] = (
    ("user_login_tokens", "expires_at <= now()"),
    (
        "user_sessions",
        "created_at < v_cutoff AND (revoked_at IS NOT NULL OR expires_at <= now())",
    ),
    (
        "invitations",
        "created_at < v_cutoff AND (accepted_at IS NOT NULL "
        "OR revoked_at IS NOT NULL OR expires_at <= now())",
    ),
    ("audit_events", "created_at < v_cutoff"),
    ("run_events", "created_at < v_cutoff"),
    ("notifications", "read_at < v_cutoff OR dismissed_at < v_cutoff"),
    ("users", "demo_expires_at <= now()"),
)


def _erasable_trigger(name: str, message: str) -> str:
    return f"""
    CREATE OR REPLACE FUNCTION public.{name}() RETURNS trigger
    LANGUAGE plpgsql
    AS $function$
    BEGIN
        IF TG_OP = 'DELETE' AND current_setting('app.erasure', true) = '1' THEN
            RETURN OLD;
        END IF;
        RAISE EXCEPTION {message} USING ERRCODE = '42501';
    END;
    $function$
    """


def _erase_records() -> str:
    tables = ", ".join(repr(name) for name in ERASE_TABLES)
    return f"""
    CREATE FUNCTION public.hireex_erase_records(p_user uuid) RETURNS jsonb
    LANGUAGE plpgsql
    SECURITY DEFINER
    {SEARCH_PATH}
    AS $function$
    DECLARE
        v_email text;
        v_counts jsonb := '{{}}'::jsonb;
        v_count bigint;
        v_table text;
    BEGIN
        PERFORM set_config('app.erasure', '1', true);
        SELECT email INTO v_email FROM public.users WHERE id = p_user FOR UPDATE;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'account not found' USING ERRCODE = 'P0002';
        END IF;
        FOREACH v_table IN ARRAY ARRAY[{tables}] LOOP
            EXECUTE format('DELETE FROM public.%I WHERE user_id = $1', v_table)
            USING p_user;
            GET DIAGNOSTICS v_count = ROW_COUNT;
            v_counts := v_counts || jsonb_build_object(v_table, v_count);
        END LOOP;
        DELETE FROM public.invitations
        WHERE accepted_user_id = p_user OR lower(email) = lower(v_email);
        GET DIAGNOSTICS v_count = ROW_COUNT;
        v_counts := v_counts || jsonb_build_object('invitations', v_count);
        -- The audit trail stays; only the address is removed from it.
        UPDATE public.audit_events SET detail = detail - 'email'
        WHERE lower(detail ->> 'email') = lower(v_email);
        UPDATE public.notification_preferences SET email_address = NULL
        WHERE lower(email_address) = lower(v_email);
        PERFORM set_config('app.erasure', '', true);
        RETURN v_counts;
    END
    $function$
    """


ERASE_ACCOUNT = f"""
CREATE FUNCTION public.hireex_erase_account() RETURNS jsonb
LANGUAGE plpgsql
SECURITY DEFINER
{SEARCH_PATH}
AS $function$
DECLARE
    v_user uuid := NULLIF(current_setting('app.current_user_id', true), '')::uuid;
    v_counts jsonb;
    v_owner boolean;
    v_audit bigint;
    v_count bigint;
BEGIN
    IF v_user IS NULL THEN
        RAISE EXCEPTION 'authentication required' USING ERRCODE = '42501';
    END IF;
    v_counts := public.hireex_erase_records(v_user);
    PERFORM set_config('app.erasure', '1', true);
    SELECT is_owner INTO v_owner FROM public.users WHERE id = v_user;
    SELECT count(*) INTO v_audit FROM public.audit_events
    WHERE actor_user_id = v_user OR target_user_id = v_user;
    IF v_owner THEN
        -- Local mode is this row, so it stays, without the address.
        UPDATE public.users SET email = NULL WHERE id = v_user;
    ELSE
        DELETE FROM public.users WHERE id = v_user;
    END IF;
    GET DIAGNOSTICS v_count = ROW_COUNT;
    IF v_count <> 1 THEN
        RAISE EXCEPTION 'account could not be erased' USING ERRCODE = '42501';
    END IF;
    IF NOT v_owner THEN
        v_counts := v_counts || jsonb_build_object('users', 1);
    END IF;
    PERFORM set_config('app.erasure', '', true);
    RETURN jsonb_build_object(
        'deleted', v_counts, 'owner_kept', v_owner, 'audit_events', v_audit
    );
END
$function$
"""

PURGE_USER = f"""
CREATE OR REPLACE FUNCTION public.hireex_purge_user(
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
    v_counts jsonb;
BEGIN
    IF v_role IS NULL OR v_role NOT IN ('owner', 'admin') OR v_actor IS DISTINCT FROM p_actor THEN
        RAISE EXCEPTION 'admin authorization required' USING ERRCODE = '42501';
    END IF;
    IF p_actor = p_target THEN
        RAISE EXCEPTION 'administrators cannot purge their own account' USING ERRCODE = '22023';
    END IF;
    PERFORM set_config('app.erasure', '1', true);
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
    v_counts := public.hireex_erase_records(p_target);
    PERFORM set_config('app.erasure', '1', true);
    DELETE FROM public.users WHERE id = p_target;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'account could not be erased' USING ERRCODE = '42501';
    END IF;
    PERFORM set_config('app.erasure', '', true);
    v_counts := v_counts || jsonb_build_object('users', 1);
    RETURN jsonb_build_object('id', p_target, 'deleted', v_counts);
END
$function$
"""


# An administrator deletes an account before purging it, and that step was
# filtered the same way. The 0013 function keeps its body and authorization
# checks under a new name; this opens the owner policies around it.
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
    v_result jsonb;
BEGIN
    PERFORM set_config('app.erasure', '1', true);
    v_result := public.hireex_set_user_state_rows(p_actor, p_target, p_state);
    PERFORM set_config('app.erasure', '', true);
    RETURN v_result;
END
$function$
"""


def _purge_expired() -> str:
    steps = "\n".join(
        f"""
        DELETE FROM public.{table} WHERE ctid IN (
            SELECT ctid FROM public.{table} WHERE {predicate} LIMIT p_batch
        );
        GET DIAGNOSTICS v_count = ROW_COUNT;
        v_counts := v_counts || jsonb_build_object('{table}', v_count);
        """
        for table, predicate in EXPIRED
    )
    return f"""
    CREATE FUNCTION public.hireex_purge_expired(p_batch integer) RETURNS jsonb
    LANGUAGE plpgsql
    SECURITY DEFINER
    {SEARCH_PATH}
    AS $function$
    DECLARE
        v_cutoff timestamptz := now() - interval '29 days';
        v_counts jsonb := '{{}}'::jsonb;
        v_count bigint;
    BEGIN
        IF p_batch IS NULL OR p_batch < 1 THEN
            RAISE EXCEPTION 'batch must be positive' USING ERRCODE = '22023';
        END IF;
        PERFORM set_config('app.erasure', '1', true);
        {steps}
        PERFORM set_config('app.erasure', '', true);
        RETURN v_counts;
    END
    $function$
    """


def upgrade() -> None:
    op.execute(_erasable_trigger("run_events_forbid_mutation", "'run_events is append-only'"))
    op.execute(
        _erasable_trigger(
            "agent_observations_append_only", "'% is append-only', TG_TABLE_NAME"
        )
    )
    for table in OWNER_POLICY_TABLES:
        op.execute(
            f"CREATE POLICY {table}_erasure_owner ON public.{table} FOR ALL TO CURRENT_USER "
            f"USING ({ERASING}) WITH CHECK ({ERASING})"
        )
    op.execute(_erase_records())
    op.execute(ERASE_ACCOUNT)
    op.execute(PURGE_USER)
    op.execute(_purge_expired())
    op.execute(
        f"ALTER FUNCTION public.hireex_set_user_state{SIGNATURE} "
        "RENAME TO hireex_set_user_state_rows"
    )
    op.execute(
        f"REVOKE ALL ON FUNCTION public.hireex_set_user_state_rows{SIGNATURE} "
        f"FROM PUBLIC, {APP_ROLE}"
    )
    op.execute(SET_USER_STATE)
    op.execute(f"REVOKE ALL ON FUNCTION public.hireex_set_user_state{SIGNATURE} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION public.hireex_set_user_state{SIGNATURE} TO {APP_ROLE}")
    op.execute("REVOKE ALL ON FUNCTION public.hireex_erase_records(uuid) FROM PUBLIC")
    for function in ("hireex_erase_account()", "hireex_purge_expired(integer)"):
        op.execute(f"REVOKE ALL ON FUNCTION public.{function} FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION public.{function} TO {APP_ROLE}")


def _auth_revision() -> ModuleType:
    """Load the sibling ``0013_auth`` revision, the source of the old purge."""

    path = Path(__file__).with_name("0013_auth.py")
    spec = importlib.util.spec_from_file_location("hireex_revision_0013_auth", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load migration {path.name}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def downgrade() -> None:
    op.execute(f"DROP FUNCTION public.hireex_set_user_state{SIGNATURE}")
    op.execute(
        f"ALTER FUNCTION public.hireex_set_user_state_rows{SIGNATURE} "
        "RENAME TO hireex_set_user_state"
    )
    op.execute(f"GRANT EXECUTE ON FUNCTION public.hireex_set_user_state{SIGNATURE} TO {APP_ROLE}")
    op.execute("DROP FUNCTION public.hireex_purge_expired(integer)")
    op.execute("DROP FUNCTION public.hireex_erase_account()")
    op.execute(
        _auth_revision().PURGE_USER.replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION", 1)
    )
    op.execute("DROP FUNCTION public.hireex_erase_records(uuid)")
    for table in OWNER_POLICY_TABLES:
        op.execute(f"DROP POLICY {table}_erasure_owner ON public.{table}")
    for name, message in (
        ("run_events_forbid_mutation", "'run_events is append-only'"),
        ("agent_observations_append_only", "'% is append-only', TG_TABLE_NAME"),
    ):
        op.execute(
            f"""
            CREATE OR REPLACE FUNCTION public.{name}() RETURNS trigger
            LANGUAGE plpgsql
            AS $function$
            BEGIN
                RAISE EXCEPTION {message} USING ERRCODE = '42501';
            END;
            $function$
            """
        )
