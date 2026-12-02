"""MT-07: profile-embedding column on ``users``, score-reuse audit table.

Revision ID: 2026_04_25_0007
Revises: 2026_04_25_0005
Create Date: 2026-04-25

Ticket: ``dev/tickets/open/2026-04-25-mt-07-score-reuse-similar-users.md``.

Adds the storage layer for the cross-user score-reuse path:

1. ``users.profile_embedding vector(384)`` — nullable; matches the dim
   already shipped by the semantic-dedup migration (T-411,
   ``2026_04_22_0005``) so the project keeps a single fastembed model
   handle.  Partial HNSW index over ``WHERE profile_embedding IS NOT
   NULL`` keeps the index small while most users haven't completed
   onboarding.
2. ``job_scores.score_origin_similarity REAL`` — nullable; populated
   alongside ``score_origin`` (already shipped by MT-01 with default
   ``'native'``) when a row is copied from a donor.  ``score_origin``
   stays untouched here; only the new sibling column is added.
3. ``score_reuse_audit`` — append-only audit row per shadow-mode
   evaluation.  MT-15's empirical study reads from this table to pick
   the production τ value; MT-13 owns the retention sweep.

Strict additive: no ``DROP``s in :func:`upgrade`.  The migration is
fully idempotent (``IF NOT EXISTS`` everywhere) so re-runs are safe.
"""

from __future__ import annotations

from alembic import op

revision = "2026_04_25_0007"
down_revision = "2026_04_25_0005"
branch_labels = None
depends_on = None


# Identifiers kept here so :func:`upgrade` and :func:`downgrade` stay
# textually symmetric and a future grep finds every reference in one
# place.
_USERS_TABLE = "users"
_USERS_EMB_COL = "profile_embedding"
_USERS_HNSW_IDX = "idx_users_profile_embedding_hnsw"

_JOB_SCORES_TABLE = "job_scores"
_JOB_SCORES_SIM_COL = "score_origin_similarity"

_AUDIT_TABLE = "score_reuse_audit"
_AUDIT_USER_IDX = "idx_score_reuse_audit_user_created"
_AUDIT_DONOR_IDX = "idx_score_reuse_audit_donor"


def upgrade() -> None:
    """Add the embedding column, audit table, and supporting indexes."""
    # 1. ``users.profile_embedding`` — nullable so existing users stay
    #    valid; the donor-lookup query treats NULL as "no embedding,
    #    fall back to LLM" (correct behaviour for fresh signups).
    op.execute(
        f"""
        ALTER TABLE {_USERS_TABLE}
            ADD COLUMN IF NOT EXISTS {_USERS_EMB_COL} vector(384)
        """,
    )

    # 2. Partial HNSW index. Same recipe (m=16, ef_construction=64) as
    #    ``idx_job_embeddings_hnsw_cosine`` so HNSW behaviour is uniform
    #    across the codebase. The partial predicate keeps the index
    #    small until most users have completed the auto-profile flow.
    op.execute(
        f"""
        CREATE INDEX IF NOT EXISTS {_USERS_HNSW_IDX}
            ON {_USERS_TABLE}
            USING hnsw ({_USERS_EMB_COL} vector_cosine_ops)
            WITH (m = 16, ef_construction = 64)
            WHERE {_USERS_EMB_COL} IS NOT NULL
        """,
    )

    # 3. ``job_scores.score_origin_similarity`` — sibling to the
    #    existing ``score_origin`` column (shipped in MT-01 with
    #    default ``'native'``). Populated only when a row is copied
    #    from a donor; left NULL on every other path.
    op.execute(
        f"""
        ALTER TABLE {_JOB_SCORES_TABLE}
            ADD COLUMN IF NOT EXISTS {_JOB_SCORES_SIM_COL} REAL
        """,
    )

    # 4. ``score_reuse_audit`` — one row per shadow-mode evaluation.
    #    ``donor_user_id`` is ``ON DELETE SET NULL`` so retention sweeps
    #    on ``users`` don't cascade and lose the historical record.
    op.execute(
        f"""
        CREATE TABLE IF NOT EXISTS {_AUDIT_TABLE} (
            id                   BIGSERIAL PRIMARY KEY,
            user_id              UUID NOT NULL
                                 REFERENCES users (id) ON DELETE CASCADE,
            job_id               BIGINT NOT NULL
                                 REFERENCES job_listings (id) ON DELETE CASCADE,
            donor_user_id        UUID
                                 REFERENCES users (id) ON DELETE SET NULL,
            similarity           REAL NOT NULL,
            llm_score_unified    REAL,
            copied_score_unified REAL NOT NULL,
            agreement_delta      REAL,
            created_at           TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """,
    )

    # 5. Hot-path indexes:
    #    - (user_id, created_at DESC) drives the "show recent shadow
    #       evaluations for this user" inspection query.
    #    - (donor_user_id) drives MT-15's "find every audit row this
    #       donor would-have-served" aggregation.
    op.execute(
        f"""
        CREATE INDEX IF NOT EXISTS {_AUDIT_USER_IDX}
            ON {_AUDIT_TABLE} (user_id, created_at DESC)
        """,
    )
    op.execute(
        f"""
        CREATE INDEX IF NOT EXISTS {_AUDIT_DONOR_IDX}
            ON {_AUDIT_TABLE} (donor_user_id)
            WHERE donor_user_id IS NOT NULL
        """,
    )


def downgrade() -> None:
    """Tear down audit table, sim column, and HNSW index.

    Data loss on downgrade is acceptable: ``score_reuse_audit`` is
    append-only telemetry and ``users.profile_embedding`` can be
    rebuilt from the candidate profile via
    ``scripts/recompute_user_embeddings.py``. The pgvector extension
    itself is left in place — shared infra owned by T-411.
    """
    op.execute(f"DROP INDEX IF EXISTS {_AUDIT_DONOR_IDX}")
    op.execute(f"DROP INDEX IF EXISTS {_AUDIT_USER_IDX}")
    op.execute(f"DROP TABLE IF EXISTS {_AUDIT_TABLE}")

    op.execute(
        f"""
        ALTER TABLE {_JOB_SCORES_TABLE}
            DROP COLUMN IF EXISTS {_JOB_SCORES_SIM_COL}
        """,
    )

    op.execute(f"DROP INDEX IF EXISTS {_USERS_HNSW_IDX}")
    op.execute(
        f"""
        ALTER TABLE {_USERS_TABLE}
            DROP COLUMN IF EXISTS {_USERS_EMB_COL}
        """,
    )
