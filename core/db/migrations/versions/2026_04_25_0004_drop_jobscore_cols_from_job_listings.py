"""MT-04: drop the legacy score columns from ``job_listings``.

Revision ID: 2026_04_25_0004
Revises: 2026_04_25_0003
Create Date: 2026-04-25

Ticket: ``dev/tickets/open/2026-04-25-mt-04-user-scope-flows.md``.

After MT-04 every score write goes into ``job_scores`` keyed on
``(user_id, job_id)``; the legacy single-tenant cluster on
``job_listings`` (match/penalty/risk/friction/unified scores, the
five 0-10 axes, and the free-text ``tailoring_hint`` /
``ai_model_reasoning``) becomes dead schema. This revision drops it.

Guard contract
--------------
``upgrade()`` MUST refuse to run when MT-01's backfill is short:

    SELECT count(*) FROM job_scores
                  < SELECT count(*) FROM job_listings WHERE match_score IS NOT NULL

The intent is loud: a missed backfill turns into a hard
``RuntimeError`` rather than a silent data loss. A fresh DB (no scored
rows on either side) trivially passes the check.

Downgrade contract
------------------
``downgrade()`` re-creates the columns NULL but does **not** restore
historical values; the only path back is to re-run scoring per user.
``job_scores`` retains the historical truth. This is acceptable
because MT-04 is the cutover where the per-user table becomes the
authoritative source of score history.
"""

from __future__ import annotations

from alembic import op
from sqlalchemy import text

revision = "2026_04_25_0004"
down_revision = "2026_04_25_0003"
branch_labels = None
depends_on = None


# Columns dropped from ``job_listings`` (in order). ``ai_model_reasoning``
# is included because the per-user variant lives on ``job_scores``;
# preserving the column on ``job_listings`` would only stale the data.
_DROPPED_COLUMNS: tuple[str, ...] = (
    "match_score",
    "penalty_score",
    "risk_score",
    "friction_score",
    "unified_score",
    "role_fit",
    "stack_match",
    "ai_depth",
    "salary_potential",
    "growth",
    "tailoring_hint",
    "ai_model_reasoning",
)

# Indexes / check constraints that reference the dropped columns and
# must be removed before / alongside the column drops.
_DROPPED_INDEXES: tuple[str, ...] = ("idx_job_listings_unified_score",)
_DROPPED_CHECKS: tuple[str, ...] = (
    "ck_match_score_range",
    "ck_penalty_score_range",
    "ck_risk_score_range",
    "ck_friction_score_range",
    "ck_unified_score_range",
)


# --- Guard SQL (verbatim) ---------------------------------------------------
# The guard refuses to run when MT-01's backfill has not copied every
# previously-scored ``job_listings`` row into ``job_scores``. The two
# COUNT(*) probes are intentionally separate so the error message can
# render both numbers. Kept as a module constant so the integration
# test can assert on the string verbatim.
GUARD_SQL_JS_COUNT = "SELECT count(*) FROM job_scores"
GUARD_SQL_JL_COUNT = "SELECT count(*) FROM job_listings WHERE match_score IS NOT NULL"


def upgrade() -> None:
    """Run the backfill guard, then drop the legacy score schema."""
    # 1. Guard FIRST — we ABORT (RuntimeError) before any DDL when the
    #    MT-01 backfill is short. The check is conservative: equal counts
    #    pass, ``job_scores`` exceeding ``job_listings`` (e.g. multiple
    #    users scored the same row) also passes.
    conn = op.get_bind()
    js_count = int(conn.execute(text(GUARD_SQL_JS_COUNT)).scalar() or 0)
    jl_count = int(conn.execute(text(GUARD_SQL_JL_COUNT)).scalar() or 0)
    if js_count < jl_count:
        raise RuntimeError(
            "backfill incomplete: refusing to drop legacy score columns "
            f"(job_scores={js_count}, job_listings.match_score IS NOT NULL"
            f"={jl_count}). Run scripts/backfill_legacy_scores_to_job_scores"
            ".py and re-run this migration.",
        )

    # 2. Drop indexes that reference the doomed columns.
    for index_name in _DROPPED_INDEXES:
        op.execute(f"DROP INDEX IF EXISTS {index_name}")

    # 3. Drop range check constraints (PG fails the column drop otherwise).
    for check_name in _DROPPED_CHECKS:
        op.execute(
            f"ALTER TABLE job_listings DROP CONSTRAINT IF EXISTS {check_name}",
        )

    # 4. Drop the columns themselves.
    for column_name in _DROPPED_COLUMNS:
        op.execute(
            f"ALTER TABLE job_listings DROP COLUMN IF EXISTS {column_name}",
        )


def downgrade() -> None:
    """Re-create the columns NULL.

    NB: this does NOT restore historical values — ``job_scores`` is the
    new home of truth. The downgrade is structural so an emergency
    rollback is possible; data has to be re-scored per user.
    """
    # 1. Re-add columns nullable + unconstrained.
    op.execute(
        """
        ALTER TABLE job_listings
            ADD COLUMN IF NOT EXISTS match_score        DOUBLE PRECISION,
            ADD COLUMN IF NOT EXISTS penalty_score      DOUBLE PRECISION,
            ADD COLUMN IF NOT EXISTS risk_score         DOUBLE PRECISION,
            ADD COLUMN IF NOT EXISTS friction_score     DOUBLE PRECISION,
            ADD COLUMN IF NOT EXISTS unified_score      DOUBLE PRECISION,
            ADD COLUMN IF NOT EXISTS role_fit           DOUBLE PRECISION,
            ADD COLUMN IF NOT EXISTS stack_match        DOUBLE PRECISION,
            ADD COLUMN IF NOT EXISTS ai_depth           DOUBLE PRECISION,
            ADD COLUMN IF NOT EXISTS salary_potential   DOUBLE PRECISION,
            ADD COLUMN IF NOT EXISTS growth             DOUBLE PRECISION,
            ADD COLUMN IF NOT EXISTS tailoring_hint     TEXT,
            ADD COLUMN IF NOT EXISTS ai_model_reasoning TEXT
        """,
    )

    # 2. Re-add range check constraints (mirrors the original schema).
    op.execute(
        "ALTER TABLE job_listings "
        "ADD CONSTRAINT ck_match_score_range "
        "CHECK (match_score >= 0 AND match_score <= 100)",
    )
    op.execute(
        "ALTER TABLE job_listings "
        "ADD CONSTRAINT ck_penalty_score_range "
        "CHECK (penalty_score >= 0 AND penalty_score <= 100)",
    )
    op.execute(
        "ALTER TABLE job_listings "
        "ADD CONSTRAINT ck_risk_score_range "
        "CHECK (risk_score >= 0 AND risk_score <= 100)",
    )
    op.execute(
        "ALTER TABLE job_listings "
        "ADD CONSTRAINT ck_friction_score_range "
        "CHECK (friction_score >= 0 AND friction_score <= 100)",
    )
    op.execute(
        "ALTER TABLE job_listings "
        "ADD CONSTRAINT ck_unified_score_range "
        "CHECK (unified_score >= 0 AND unified_score <= 100)",
    )

    # 3. Re-add the unified_score read-side index.
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_job_listings_unified_score "
        "ON job_listings (unified_score)",
    )
