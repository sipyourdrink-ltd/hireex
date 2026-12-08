"""Canonical shared job postings and per-user job action state.

Revision ID: 0005_jobs
Revises: 0004_profile_backup
Create Date: 2026-12-08

``job_postings`` is a shared corpus readable by every authenticated user. It is
not directly writable by the application role: the only write path is the
narrow, fixed ``public.upsert_job_posting`` SECURITY DEFINER function owned by
the migration owner and guarded by an owner-only RLS policy. ``user_job_states``
is the per-user pivot and is constrained by row-level security to the identity
stamped as ``app.current_user_id``.

Deployment privilege requirement: this revision creates and grants a role.
The migration owner must either hold CREATEROLE plus ADMIN OPTION on
``hireex_app`` (or be a superuser), or the deployment must pre-provision a
NOLOGIN ``hireex_app`` whose membership already includes the migration owner.
Task 49 owns deployment role provisioning. The application never silently falls
back to the migration-owner runtime identity when this cannot be provisioned;
boot readiness stays false.

Downgrade note: the ``hireex_app`` group role, its membership, and grants on the
pre-existing identity/settings/profile tables intentionally survive a downgrade
so those accepted application privileges are not revoked merely by rolling back
jobs. The job tables, the definer function, and their object grants belong to
this revision and disappear on downgrade; re-upgrade recreates and regrants them.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0005_jobs"
down_revision: str | None = "0004_profile_backup"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CURRENT_USER = "NULLIF(current_setting('app.current_user_id', true), '')::uuid"
APP_ROLE = "hireex_app"
UPSERT_ARGUMENTS = (
    "text, text, text, text, text, text, text, text, "
    "numeric, numeric, text, text, jsonb, text, text, "
    "timestamptz, timestamptz, timestamptz, timestamptz"
)
UPSERT_FUNCTION = f"public.upsert_job_posting({UPSERT_ARGUMENTS})"
JOB_ACTIONS = "'open', 'saved', 'applied', 'interview', 'offer', 'rejected', 'skipped'"

UPSERT_BODY = """
CREATE FUNCTION public.upsert_job_posting(
    p_dedup_key text,
    p_source text,
    p_source_job_id text,
    p_url text,
    p_title text,
    p_company text,
    p_location text,
    p_work_type text,
    p_salary_min numeric,
    p_salary_max numeric,
    p_salary_currency text,
    p_salary_period text,
    p_keywords jsonb,
    p_description text,
    p_attribution text,
    p_posted_at timestamptz,
    p_collected_at timestamptz,
    p_first_seen_at timestamptz,
    p_last_seen_at timestamptz
) RETURNS uuid
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $function$
DECLARE
    v_existing public.job_postings%ROWTYPE;
    v_id uuid;
    v_salary_partial boolean;
BEGIN
    PERFORM pg_advisory_xact_lock(hashtextextended(p_dedup_key, 0));

    SELECT * INTO v_existing
    FROM public.job_postings
    WHERE dedup_key = p_dedup_key;

    IF NOT FOUND THEN
        INSERT INTO public.job_postings (
            dedup_key, source, source_job_id, url, title, company, location,
            work_type, salary_min, salary_max, salary_currency, salary_period,
            keywords, description, attribution, posted_at, collected_at,
            first_seen_at, last_seen_at
        )
        VALUES (
            p_dedup_key, p_source, p_source_job_id, p_url, p_title, p_company,
            p_location, p_work_type, p_salary_min, p_salary_max,
            p_salary_currency, p_salary_period, p_keywords, p_description,
            p_attribution, p_posted_at, p_collected_at, p_first_seen_at,
            p_last_seen_at
        )
        RETURNING id INTO v_id;
        RETURN v_id;
    END IF;

    IF p_collected_at > v_existing.collected_at THEN
        v_salary_partial := (p_salary_min IS NULL) <> (p_salary_max IS NULL);
        IF v_salary_partial THEN
            IF p_salary_currency IS NOT NULL
                AND v_existing.salary_currency IS NOT NULL
                AND p_salary_currency <> v_existing.salary_currency THEN
                RAISE EXCEPTION 'partial salary update changes currency'
                    USING ERRCODE = '22023';
            END IF;
            IF p_salary_period IS NOT NULL
                AND v_existing.salary_period IS NOT NULL
                AND p_salary_period <> v_existing.salary_period THEN
                RAISE EXCEPTION 'partial salary update changes period'
                    USING ERRCODE = '22023';
            END IF;
        END IF;

        UPDATE public.job_postings AS existing SET
            last_seen_at = GREATEST(existing.last_seen_at, p_last_seen_at),
            collected_at = GREATEST(existing.collected_at, p_collected_at),
            title = p_title,
            company = p_company,
            location = COALESCE(NULLIF(p_location, ''), existing.location),
            work_type = p_work_type,
            posted_at = COALESCE(p_posted_at, existing.posted_at),
            keywords = CASE
                WHEN jsonb_array_length(p_keywords) > 0 THEN p_keywords
                ELSE existing.keywords
            END,
            salary_min = CASE
                WHEN p_salary_min IS NOT NULL OR p_salary_max IS NOT NULL
                    THEN COALESCE(p_salary_min, existing.salary_min)
                ELSE existing.salary_min
            END,
            salary_max = CASE
                WHEN p_salary_min IS NOT NULL OR p_salary_max IS NOT NULL
                    THEN COALESCE(p_salary_max, existing.salary_max)
                ELSE existing.salary_max
            END,
            salary_currency = CASE
                WHEN p_salary_min IS NOT NULL AND p_salary_max IS NOT NULL
                    THEN p_salary_currency
                WHEN p_salary_min IS NOT NULL OR p_salary_max IS NOT NULL
                    THEN COALESCE(p_salary_currency, existing.salary_currency)
                ELSE existing.salary_currency
            END,
            salary_period = CASE
                WHEN p_salary_min IS NOT NULL OR p_salary_max IS NOT NULL
                    THEN COALESCE(p_salary_period, existing.salary_period)
                ELSE existing.salary_period
            END,
            description = p_description
        WHERE existing.dedup_key = p_dedup_key
        RETURNING existing.id INTO v_id;
        RETURN v_id;
    END IF;

    UPDATE public.job_postings AS existing SET
        last_seen_at = GREATEST(existing.last_seen_at, p_last_seen_at),
        collected_at = GREATEST(existing.collected_at, p_collected_at)
    WHERE existing.dedup_key = p_dedup_key
    RETURNING existing.id INTO v_id;
    RETURN v_id;
END;
$function$;
"""


def _migration_owner(connection: sa.Connection) -> tuple[str, str]:
    owner = connection.execute(sa.text("SELECT current_user")).scalar_one()
    return owner, connection.dialect.identifier_preparer.quote(owner)


def _provision_app_role(connection: sa.Connection) -> str:
    """Create the NOLOGIN group role and membership only when needed.

    A pre-provisioned role with existing membership needs neither CREATEROLE nor
    ADMIN OPTION; skipping the redundant GRANT keeps a less-privileged migration
    owner working. Missing role or membership privileges fail here honestly.
    """

    owner, owner_identifier = _migration_owner(connection)
    connection.execute(
        sa.text(
            f"""
            DO $$
            BEGIN
                IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{APP_ROLE}') THEN
                    CREATE ROLE {APP_ROLE} NOLOGIN;
                END IF;
            END
            $$;
            """
        )
    )
    role_flags = connection.execute(
        sa.text(
            "SELECT rolcanlogin, rolsuper, rolbypassrls "
            "FROM pg_roles WHERE rolname = :role"
        ),
        {"role": APP_ROLE},
    ).one()
    if role_flags[0]:
        raise RuntimeError(
            f"role {APP_ROLE} must be pre-provisioned as NOLOGIN; "
            "a pre-existing LOGIN role is refused"
        )
    if role_flags[1] or role_flags[2]:
        raise RuntimeError(
            f"role {APP_ROLE} must be pre-provisioned as NOLOGIN without "
            "SUPERUSER or BYPASSRLS"
        )
    if owner != APP_ROLE:
        already_member = connection.execute(
            sa.text("SELECT pg_has_role(current_user, :role, 'MEMBER')"),
            {"role": APP_ROLE},
        ).scalar_one()
        if not already_member:
            connection.execute(sa.text(f"GRANT {APP_ROLE} TO {owner_identifier}"))
    return owner


def upgrade() -> None:
    op.create_table(
        "job_postings",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("dedup_key", sa.String(length=64), nullable=False),
        sa.Column("source", sa.String(length=64), nullable=False),
        sa.Column("source_job_id", sa.String(length=255), nullable=True),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("company", sa.Text(), nullable=False),
        sa.Column("location", sa.Text(), nullable=True),
        sa.Column("work_type", sa.String(length=16), nullable=False),
        sa.Column("salary_min", sa.Numeric(precision=12, scale=2), nullable=True),
        sa.Column("salary_max", sa.Numeric(precision=12, scale=2), nullable=True),
        sa.Column("salary_currency", sa.String(length=3), nullable=True),
        sa.Column("salary_period", sa.String(length=16), nullable=True),
        sa.Column(
            "keywords",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("attribution", sa.Text(), nullable=False),
        sa.Column("posted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("collected_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "work_type IN ('onsite', 'hybrid', 'remote')",
            name="job_postings_work_type_check",
        ),
        sa.CheckConstraint(
            "char_length(btrim(url)) > 0 AND url ~* '^https?://[^[:space:]]+$'",
            name="job_postings_url_check",
        ),
        sa.CheckConstraint(
            "char_length(regexp_replace(description, '[[:space:]]', '', 'g')) >= 10",
            name="job_postings_description_check",
        ),
        sa.CheckConstraint(
            "(salary_min IS NULL OR salary_min > 0) "
            "AND (salary_max IS NULL OR salary_max > 0) "
            "AND (salary_min IS NULL OR salary_max IS NULL OR salary_min <= salary_max) "
            "AND ((salary_min IS NULL AND salary_max IS NULL) OR salary_currency IS NOT NULL) "
            "AND (salary_min IS NOT NULL OR salary_max IS NOT NULL OR salary_currency IS NULL) "
            "AND (salary_min IS NOT NULL OR salary_max IS NOT NULL OR salary_period IS NULL)",
            name="job_postings_salary_check",
        ),
        sa.CheckConstraint(
            "salary_currency IS NULL OR salary_currency ~ '^[A-Z]{3}$'",
            name="job_postings_salary_currency_check",
        ),
        sa.CheckConstraint(
            "salary_period IS NULL OR salary_period IN ('year', 'month', 'hour', 'day')",
            name="job_postings_salary_period_check",
        ),
        sa.CheckConstraint(
            "source ~ '^[a-z0-9][a-z0-9_-]{0,63}$'",
            name="job_postings_source_check",
        ),
        sa.CheckConstraint(
            "dedup_key ~ '^[0-9a-f]{64}$'",
            name="job_postings_dedup_key_shape_check",
        ),
        sa.CheckConstraint(
            "first_seen_at <= last_seen_at",
            name="job_postings_seen_order_check",
        ),
        sa.PrimaryKeyConstraint("id", name="job_postings_pkey"),
        sa.UniqueConstraint("dedup_key", name="job_postings_dedup_key_key"),
    )
    op.create_index("job_postings_company_idx", "job_postings", ["company"])
    op.create_index("job_postings_collected_at_idx", "job_postings", ["collected_at"])

    op.create_table(
        "user_job_states",
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("posting_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "action",
            sa.String(length=16),
            server_default=sa.text("'open'"),
            nullable=False,
        ),
        sa.Column(
            "archived",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            f"action IN ({JOB_ACTIONS})",
            name="user_job_states_action_check",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="user_job_states_user_id_fkey",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["posting_id"],
            ["job_postings.id"],
            name="user_job_states_posting_id_fkey",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("user_id", "posting_id", name="user_job_states_pkey"),
    )
    op.create_index(
        "user_job_states_posting_id_idx", "user_job_states", ["posting_id"]
    )

    op.execute(UPSERT_BODY)
    op.execute(f"REVOKE ALL ON FUNCTION {UPSERT_FUNCTION} FROM PUBLIC")

    op.execute("ALTER TABLE job_postings ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE job_postings FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE user_job_states ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE user_job_states FORCE ROW LEVEL SECURITY")

    bind = op.get_bind()
    owner, owner_identifier = _migration_owner(bind)
    op.execute(
        """
        CREATE POLICY job_postings_public_read ON job_postings
        FOR SELECT
        USING (true)
        """
    )
    op.execute(
        f"""
        CREATE POLICY job_postings_owner_ingest ON job_postings
        FOR ALL
        TO {owner_identifier}
        USING (true)
        WITH CHECK (true)
        """
    )
    op.execute(
        f"""
        CREATE POLICY user_job_states_self ON user_job_states
        FOR ALL
        USING (user_id = {CURRENT_USER})
        WITH CHECK (user_id = {CURRENT_USER})
        """
    )

    _provision_app_role(bind)
    op.execute(f"GRANT USAGE ON SCHEMA public TO {APP_ROLE}")
    op.execute(f"GRANT SELECT, INSERT ON users TO {APP_ROLE}")
    op.execute(
        f"GRANT SELECT, INSERT, UPDATE, DELETE ON user_sessions TO {APP_ROLE}"
    )
    op.execute(
        f"GRANT SELECT, INSERT, UPDATE, DELETE ON user_settings TO {APP_ROLE}"
    )
    op.execute(
        f"GRANT SELECT, INSERT, UPDATE, DELETE ON user_profiles TO {APP_ROLE}"
    )
    op.execute(f"GRANT SELECT ON job_postings TO {APP_ROLE}")
    op.execute(
        f"GRANT SELECT, INSERT, UPDATE, DELETE ON user_job_states TO {APP_ROLE}"
    )
    op.execute(f"GRANT EXECUTE ON FUNCTION {UPSERT_FUNCTION} TO {APP_ROLE}")


def downgrade() -> None:
    op.execute(f"DROP FUNCTION IF EXISTS {UPSERT_FUNCTION}")
    op.execute("DROP POLICY IF EXISTS user_job_states_self ON user_job_states")
    op.execute("DROP POLICY IF EXISTS job_postings_owner_ingest ON job_postings")
    op.execute("DROP POLICY IF EXISTS job_postings_public_read ON job_postings")
    op.drop_index("user_job_states_posting_id_idx", table_name="user_job_states")
    op.drop_table("user_job_states")
    op.drop_index("job_postings_collected_at_idx", table_name="job_postings")
    op.drop_index("job_postings_company_idx", table_name="job_postings")
    op.drop_table("job_postings")
