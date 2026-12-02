"""MT-22 — Pre-genesis migration: materialise the schema that 0001 assumes.

Revision ID: 2026_04_21_0000
Revises:
Create Date: 2026-04-25

Background
----------
The historical root of the chain (``2026_04_21_0001``) assumed ``job_listings``
and ``job_scores`` already existed on disk — populated by
``SQLModel.metadata.create_all`` against an operator-managed Postgres. Fresh
development databases have no such pre-state, so ``alembic upgrade head`` from
empty died on ``2026_04_21_0001``'s ``op.add_column`` calls.

This migration is the new chain root (``down_revision = None``). It creates the
minimum schema state ``2026_04_21_0001`` expects:

* extensions ``vector`` (pgvector), ``citext``, ``pgcrypto`` — required by
  later migrations (0002 / 0005 / MT-02 / MT-09) and cheap to install up front.
* ``job_listings`` with the *pre-0001* column set (legacy single-user score
  columns + the SQLModel-managed metadata columns). The nine columns that
  ``2026_04_21_0001`` adds (five 0-10 axes + ``tailoring_hint`` + three
  ``user_action_*`` columns) intentionally OMITTED here so 0001's
  ``op.add_column`` succeeds.
* ``filtered_jobs`` — twin of ``job_listings``, never extended by later
  additive migrations (their ``TARGET_TABLES`` is ``("job_listings",
  "job_scores")``).
* ``job_scores`` with the *legacy single-user* shape (the deleted
  2025-10-30 genesis migration's ``op.create_table`` body) — the
  pre-0001 skeleton that lets ``2026_04_21_0001``'s ``op.add_column``
  loop succeed. The wider per-user shape lands later in the chain via
  ``2026_04_25_0001`` (MT-01); on a fresh DB the additive migrations
  between 0000 and MT-01 will already have grown the table to the
  same final column set, so MT-01's ``op.create_table`` is a no-op
  guarded by ``if_not_exists=True``.

History rewrite
---------------
This is the ONE-TIME re-stitch the MT-22 ticket explicitly authorises.
``2026_04_21_0001``'s ``down_revision`` is also flipped from ``None`` to
``"2026_04_21_0000"`` so the new root takes effect. **No further edits to
closed migrations are permitted post-launch** — the ticket marks the chain
frozen the moment the first prod DB has been migrated from-zero.

Idempotence
-----------
Every DDL is wrapped in ``IF NOT EXISTS`` so a partial replay (or a fresh
start against a DB that already has some of the tables from a previous
``SQLModel.metadata.create_all`` run) is a no-op rather than a hard failure.
``downgrade`` drops every artefact this migration created in reverse FK
order; the three extensions are deliberately left in place because they
may be referenced by sibling tables (e.g. ``vector(384)`` in
``agent_job_postings``).
"""

from __future__ import annotations

from alembic import op

revision = "2026_04_21_0000"
down_revision = None
branch_labels = None
depends_on = None


# ---- DDL bodies kept as helper functions so `downgrade` can reverse the
# order without re-typing every table name. ------------------------------


def _create_job_listings() -> None:
    """Create ``job_listings`` in its pre-``2026_04_21_0001`` shape.

    The 0-10 scoring axes, ``tailoring_hint`` and the three
    ``user_action_*`` columns are intentionally absent — those are
    appended by ``2026_04_21_0001``'s ``op.add_column`` loop.
    Stack-optimisation columns (``job_type`` / ``seniority_level`` /
    ``industries`` / ``job_functions`` / ``first_seen`` / ``last_seen``
    / ``search_query`` / ``search_location`` / ``dedup_hash`` /
    ``low_competition``) are likewise added later by
    ``2026_04_22_0001``.
    """
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS job_listings (
            id                   BIGSERIAL PRIMARY KEY,
            uuid                 UUID NOT NULL UNIQUE,
            source               VARCHAR(50)  NOT NULL,
            external_id          VARCHAR(100) NOT NULL,
            role_title           VARCHAR(500) NOT NULL,
            company_title        VARCHAR(200) NOT NULL,
            role_location        VARCHAR(200) NOT NULL,
            role_description     TEXT         NOT NULL,
            work_type            VARCHAR(20)  NOT NULL DEFAULT 'unknown',
            job_posting_url      VARCHAR(2000) NOT NULL,
            posting_date         TIMESTAMPTZ,
            collection_date      TIMESTAMPTZ NOT NULL DEFAULT now(),
            expiry_date          TIMESTAMPTZ,
            application_status   VARCHAR(40)  NOT NULL DEFAULT 'not_applied',
            applied_date         TIMESTAMPTZ,
            rejection_date       TIMESTAMPTZ,
            tags                 JSONB        NOT NULL DEFAULT '[]'::jsonb,
            applicants_count     INTEGER,
            easyapply            BOOLEAN      NOT NULL DEFAULT FALSE,
            salary_min           NUMERIC,
            salary_max           NUMERIC,
            salary_currency      VARCHAR(3),
            is_being_scored      BOOLEAN      NOT NULL DEFAULT FALSE,
            prefilter_match_score DOUBLE PRECISION,
            ai_model_version     VARCHAR(50),
            scoring_date         TIMESTAMPTZ,
            compressed_summary   TEXT,
            keywords_extracted   JSONB        NOT NULL DEFAULT '[]'::jsonb,
            raw_payload          JSONB        NOT NULL DEFAULT '{}'::jsonb,
            created_at           TIMESTAMPTZ  NOT NULL DEFAULT now(),
            updated_at           TIMESTAMPTZ  NOT NULL DEFAULT now(),
            version              INTEGER      NOT NULL DEFAULT 1,
            match_score          DOUBLE PRECISION,
            penalty_score        DOUBLE PRECISION,
            risk_score           DOUBLE PRECISION,
            friction_score       DOUBLE PRECISION,
            unified_score        DOUBLE PRECISION,
            ai_model_reasoning   TEXT,
            CONSTRAINT ck_applicants_count_positive
                CHECK (applicants_count IS NULL OR applicants_count >= 0),
            CONSTRAINT ck_role_title_length
                CHECK (char_length(role_title) <= 500),
            CONSTRAINT ck_company_title_length
                CHECK (char_length(company_title) <= 200),
            CONSTRAINT ck_external_id_length
                CHECK (char_length(external_id) <= 100),
            CONSTRAINT ck_match_score_range
                CHECK (match_score IS NULL OR
                       (match_score >= 0 AND match_score <= 100)),
            CONSTRAINT ck_penalty_score_range
                CHECK (penalty_score IS NULL OR
                       (penalty_score >= 0 AND penalty_score <= 100)),
            CONSTRAINT ck_risk_score_range
                CHECK (risk_score IS NULL OR
                       (risk_score >= 0 AND risk_score <= 100)),
            CONSTRAINT ck_friction_score_range
                CHECK (friction_score IS NULL OR
                       (friction_score >= 0 AND friction_score <= 100)),
            CONSTRAINT ck_unified_score_range
                CHECK (unified_score IS NULL OR
                       (unified_score >= 0 AND unified_score <= 100))
        )
        """,
    )
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS "
        "idx_job_listings_source_external_id "
        "ON job_listings (source, external_id)",
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_job_listings_posting_date "
        "ON job_listings (posting_date)",
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_job_listings_collection_date "
        "ON job_listings (collection_date)",
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_job_listings_is_being_scored "
        "ON job_listings (is_being_scored)",
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_job_listings_application_status "
        "ON job_listings (application_status)",
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_job_listings_unified_score "
        "ON job_listings (unified_score)",
    )


def _create_filtered_jobs() -> None:
    """Twin of ``job_listings``; never touched by additive migrations."""
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS filtered_jobs (
            id                   BIGSERIAL PRIMARY KEY,
            uuid                 UUID NOT NULL UNIQUE,
            source               VARCHAR(50)  NOT NULL,
            external_id          VARCHAR(100) NOT NULL,
            role_title           VARCHAR(500) NOT NULL,
            company_title        VARCHAR(200) NOT NULL,
            role_location        VARCHAR(200) NOT NULL,
            role_description     TEXT         NOT NULL,
            work_type            VARCHAR(20)  NOT NULL DEFAULT 'unknown',
            job_posting_url      VARCHAR(2000) NOT NULL,
            posting_date         TIMESTAMPTZ,
            collection_date      TIMESTAMPTZ NOT NULL DEFAULT now(),
            expiry_date          TIMESTAMPTZ,
            application_status   VARCHAR(40)  NOT NULL DEFAULT 'not_applied',
            applied_date         TIMESTAMPTZ,
            rejection_date       TIMESTAMPTZ,
            tags                 JSONB        NOT NULL DEFAULT '[]'::jsonb,
            applicants_count     INTEGER,
            easyapply            BOOLEAN      NOT NULL DEFAULT FALSE,
            salary_min           NUMERIC,
            salary_max           NUMERIC,
            salary_currency      VARCHAR(3),
            is_being_scored      BOOLEAN      NOT NULL DEFAULT FALSE,
            prefilter_match_score DOUBLE PRECISION,
            ai_model_version     VARCHAR(50),
            scoring_date         TIMESTAMPTZ,
            compressed_summary   TEXT,
            keywords_extracted   JSONB        NOT NULL DEFAULT '[]'::jsonb,
            raw_payload          JSONB        NOT NULL DEFAULT '{}'::jsonb,
            created_at           TIMESTAMPTZ  NOT NULL DEFAULT now(),
            updated_at           TIMESTAMPTZ  NOT NULL DEFAULT now(),
            version              INTEGER      NOT NULL DEFAULT 1,
            match_score          DOUBLE PRECISION,
            penalty_score        DOUBLE PRECISION,
            risk_score           DOUBLE PRECISION,
            friction_score       DOUBLE PRECISION,
            unified_score        DOUBLE PRECISION,
            ai_model_reasoning   TEXT,
            CONSTRAINT ck_filtered_applicants_count_positive
                CHECK (applicants_count IS NULL OR applicants_count >= 0),
            CONSTRAINT ck_filtered_role_title_length
                CHECK (char_length(role_title) <= 500),
            CONSTRAINT ck_filtered_company_title_length
                CHECK (char_length(company_title) <= 200),
            CONSTRAINT ck_filtered_external_id_length
                CHECK (char_length(external_id) <= 100)
        )
        """,
    )
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS "
        "idx_filtered_jobs_source_external_id "
        "ON filtered_jobs (source, external_id)",
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_filtered_jobs_posting_date "
        "ON filtered_jobs (posting_date)",
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_filtered_jobs_collection_date "
        "ON filtered_jobs (collection_date)",
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_filtered_jobs_is_being_scored "
        "ON filtered_jobs (is_being_scored)",
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_filtered_jobs_application_status "
        "ON filtered_jobs (application_status)",
    )


def _create_job_scores_legacy() -> None:
    """Pre-MT-01 legacy ``job_scores`` shape — the deleted-history root.

    Mirrors the body of ``20251030000100_add_job_scores_table.py`` (the
    pre-alembic genesis the chain forgot). MT-01
    (``2026_04_25_0001_job_scores_table.py``) re-creates the table with
    a wider, user-scoped shape; MT-22 patches MT-01 to
    ``if_not_exists=True`` so the additive re-issue is a no-op against
    the pre-genesis skeleton.
    """
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS job_scores (
            id                  SERIAL PRIMARY KEY,
            user_id             VARCHAR(100) NOT NULL,
            job_id              INTEGER NOT NULL
                                REFERENCES job_listings(id) ON DELETE CASCADE,
            match_score         DOUBLE PRECISION,
            penalty_score       DOUBLE PRECISION,
            risk_score          DOUBLE PRECISION,
            friction_score      DOUBLE PRECISION,
            unified_score       DOUBLE PRECISION,
            ai_model_reasoning  TEXT,
            created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT uq_job_scores_user_job UNIQUE (user_id, job_id)
        )
        """,
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_job_scores_user_id ON job_scores (user_id)",
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_job_scores_job_id ON job_scores (job_id)",
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_job_scores_unified_score "
        "ON job_scores (unified_score)",
    )


def upgrade() -> None:
    """Install extensions, then create the three legacy core tables."""
    # 1. Extensions every later migration depends on. ``IF NOT EXISTS``
    #    keeps re-runs free; supabase/postgres images already have all
    #    three preinstalled, so the work is a no-op there.
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.execute("CREATE EXTENSION IF NOT EXISTS citext")
    op.execute("CREATE EXTENSION IF NOT EXISTS pgcrypto")

    # 2. Core tables. Order matters only for ``job_scores`` (FK →
    #    job_listings); ``filtered_jobs`` has no FKs.
    _create_job_listings()
    _create_filtered_jobs()
    _create_job_scores_legacy()


def downgrade() -> None:
    """Drop the three core tables in reverse FK order; leave extensions.

    The ``vector`` / ``citext`` / ``pgcrypto`` extensions are shared
    infra and may be referenced by tables this migration does not own
    (``agent_job_postings.embedding`` etc.). Dropping them here would
    break any in-flight rollback that stops short of the first
    extension-using table's own downgrade.
    """
    op.execute("DROP TABLE IF EXISTS job_scores CASCADE")
    op.execute("DROP TABLE IF EXISTS filtered_jobs CASCADE")
    op.execute("DROP TABLE IF EXISTS job_listings CASCADE")
