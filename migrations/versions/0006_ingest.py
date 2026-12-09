"""Nullable work type and near-duplicate links.

Revision ID: 0006_ingest
Revises: 0005_jobs
Create Date: 2026-12-08

Sources that do not state a work mode must not be given an invented one, so
``job_postings.work_type`` becomes nullable and its check accepts NULL while
still rejecting unknown strings. ``job_duplicate_links`` records one optional
near-duplicate pointer per posting. It is readable by every authenticated user,
but direct application-role writes are denied: the only write path is the
narrow SECURITY DEFINER ``public.link_job_duplicate`` function, which enforces a
distinct, non-self pair and the same 0.97 similarity floor the application uses.
A conflicting link is resolved monotonically: a better target and similarity
replace the incumbent, while a worse or equal one leaves it untouched.
This revision also replaces the 0005 upsert body so a newer sparse observation
preserves a known work type instead of clearing it; a mode still refreshes when
the incoming observation states one.

Downgrade restores the previous NOT NULL constraint. That is honest rather than
inventing a mode: if rows with an unknown work type exist, the downgrade fails
and the operator must decide what to do with them.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0006_ingest"
down_revision: str | None = "0005_jobs"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "hireex_app"
LINK_ARGUMENTS = "uuid, uuid, numeric"
LINK_FUNCTION = f"public.link_job_duplicate({LINK_ARGUMENTS})"



UPSERT_ARGUMENTS = (
    "text, text, text, text, text, text, text, text, "
    "numeric, numeric, text, text, jsonb, text, text, "
    "timestamptz, timestamptz, timestamptz, timestamptz"
)
UPSERT_FUNCTION = f"public.upsert_job_posting({UPSERT_ARGUMENTS})"

UPSERT_HEAD = """
CREATE OR REPLACE FUNCTION public.upsert_job_posting(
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
"""

UPSERT_TAIL = """
$function$;
"""

# The 0005 body refreshes work_type unconditionally on a newer observation.
UPSERT_ORIGINAL_BODY = (
    UPSERT_HEAD
    + """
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
"""
    + UPSERT_TAIL
)

# 0006 keeps a known mode when a newer observation is sparse.
UPSERT_PRESERVE_BODY = UPSERT_ORIGINAL_BODY.replace(
    "            work_type = p_work_type,\n",
    "            work_type = COALESCE(p_work_type, existing.work_type),\n",
)


LINK_BODY = """
CREATE FUNCTION public.link_job_duplicate(
    p_posting_id uuid,
    p_duplicate_of uuid,
    p_similarity numeric
) RETURNS boolean
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public, pg_temp
AS $function$
DECLARE
    v_existing uuid;
    v_similarity numeric;
    v_inserted uuid;
BEGIN
    IF p_posting_id IS NULL OR p_duplicate_of IS NULL THEN
        RAISE EXCEPTION 'duplicate link ids must be present'
            USING ERRCODE = '22023';
    END IF;
    IF p_posting_id = p_duplicate_of THEN
        RAISE EXCEPTION 'a posting cannot duplicate itself'
            USING ERRCODE = '22023';
    END IF;
    IF p_similarity IS NULL OR p_similarity < 0.97 OR p_similarity > 1.0 THEN
        RAISE EXCEPTION 'duplicate similarity must be between 0.97 and 1.0'
            USING ERRCODE = '22023';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM public.job_postings WHERE id = p_posting_id)
        OR NOT EXISTS (SELECT 1 FROM public.job_postings WHERE id = p_duplicate_of) THEN
        RAISE EXCEPTION 'duplicate link must reference canonical postings'
            USING ERRCODE = '23503';
    END IF;

    SELECT duplicate_of, similarity INTO v_existing, v_similarity
    FROM public.job_duplicate_links
    WHERE posting_id = p_posting_id
    FOR UPDATE;

    IF FOUND THEN
        IF v_existing = p_duplicate_of THEN
            UPDATE public.job_duplicate_links
            SET similarity = GREATEST(similarity, p_similarity)
            WHERE posting_id = p_posting_id;
            RETURN false;
        END IF;
        IF p_similarity > v_similarity THEN
            UPDATE public.job_duplicate_links
            SET duplicate_of = p_duplicate_of, similarity = p_similarity
            WHERE posting_id = p_posting_id;
            RETURN true;
        END IF;
        RETURN false;
    END IF;

    INSERT INTO public.job_duplicate_links (posting_id, duplicate_of, similarity)
    VALUES (p_posting_id, p_duplicate_of, p_similarity)
    ON CONFLICT (posting_id) DO NOTHING
    RETURNING posting_id INTO v_inserted;
    RETURN v_inserted IS NOT NULL;
END;
$function$;
"""


def upgrade() -> None:
    op.alter_column("job_postings", "work_type", existing_type=sa.String(length=16), nullable=True)
    op.drop_constraint("job_postings_work_type_check", "job_postings", type_="check")
    op.create_check_constraint(
        "job_postings_work_type_check",
        "job_postings",
        "work_type IS NULL OR work_type IN ('onsite', 'hybrid', 'remote')",
    )

    op.create_table(
        "job_duplicate_links",
        sa.Column("posting_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("duplicate_of", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("similarity", sa.Numeric(precision=5, scale=4), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "posting_id <> duplicate_of",
            name="job_duplicate_links_distinct_check",
        ),
        sa.CheckConstraint(
            "similarity >= 0.97 AND similarity <= 1.0",
            name="job_duplicate_links_similarity_check",
        ),
        sa.ForeignKeyConstraint(
            ["posting_id"],
            ["job_postings.id"],
            name="job_duplicate_links_posting_id_fkey",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["duplicate_of"],
            ["job_postings.id"],
            name="job_duplicate_links_duplicate_of_fkey",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("posting_id", name="job_duplicate_links_pkey"),
    )
    op.create_index(
        "job_duplicate_links_duplicate_of_idx", "job_duplicate_links", ["duplicate_of"]
    )

    if "COALESCE(p_work_type, existing.work_type)" not in UPSERT_PRESERVE_BODY:
        raise RuntimeError("0006 upsert body lost the work-type preservation clause")
    op.execute(UPSERT_PRESERVE_BODY)
    op.execute(f"REVOKE ALL ON FUNCTION {UPSERT_FUNCTION} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {UPSERT_FUNCTION} TO {APP_ROLE}")

    op.execute(LINK_BODY)
    op.execute(f"REVOKE ALL ON FUNCTION {LINK_FUNCTION} FROM PUBLIC")

    op.execute("ALTER TABLE job_duplicate_links ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE job_duplicate_links FORCE ROW LEVEL SECURITY")

    bind = op.get_bind()
    owner = bind.execute(sa.text("SELECT current_user")).scalar_one()
    owner_identifier = bind.dialect.identifier_preparer.quote(owner)
    op.execute(
        """
        CREATE POLICY job_duplicate_links_public_read ON job_duplicate_links
        FOR SELECT
        USING (true)
        """
    )
    op.execute(
        f"""
        CREATE POLICY job_duplicate_links_owner_link ON job_duplicate_links
        FOR ALL
        TO {owner_identifier}
        USING (true)
        WITH CHECK (true)
        """
    )

    op.execute(f"GRANT SELECT ON job_duplicate_links TO {APP_ROLE}")
    op.execute(f"GRANT EXECUTE ON FUNCTION {LINK_FUNCTION} TO {APP_ROLE}")


def downgrade() -> None:
    op.execute(f"DROP FUNCTION IF EXISTS {LINK_FUNCTION}")
    op.execute("DROP POLICY IF EXISTS job_duplicate_links_owner_link ON job_duplicate_links")
    op.execute("DROP POLICY IF EXISTS job_duplicate_links_public_read ON job_duplicate_links")
    op.drop_index("job_duplicate_links_duplicate_of_idx", table_name="job_duplicate_links")
    op.drop_table("job_duplicate_links")

    # Restore the exact 0005 merge behavior with the nullable column still in place.
    op.execute(UPSERT_ORIGINAL_BODY)
    op.execute(f"REVOKE ALL ON FUNCTION {UPSERT_FUNCTION} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {UPSERT_FUNCTION} TO {APP_ROLE}")

    op.drop_constraint("job_postings_work_type_check", "job_postings", type_="check")
    op.create_check_constraint(
        "job_postings_work_type_check",
        "job_postings",
        "work_type IN ('onsite', 'hybrid', 'remote')",
    )
    op.alter_column(
        "job_postings", "work_type", existing_type=sa.String(length=16), nullable=False
    )
