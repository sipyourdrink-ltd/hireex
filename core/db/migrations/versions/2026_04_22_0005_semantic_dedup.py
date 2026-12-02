"""pgvector extension + job_embeddings table + dedup cross-links on job_listings.

Revision ID: 2026_04_22_0005
Revises: 2026_04_22_0004
Create Date: 2026-04-22

Ticket 2026-04-22-semantic-dedup-and-score-reuse (T-411).

Adds the storage layer for semantic-dedup + score-reuse:

1. ``CREATE EXTENSION IF NOT EXISTS vector`` — pgvector. Pre-installed
   on supabase/postgres:15.1.1.70, no-op there; guarded with IF NOT
   EXISTS so replays are free.
2. New ``job_embeddings`` table: one row per scored JobListing, holds
   a 384-dim vector (BAAI/bge-small-en-v1.5 via fastembed is the v1
   default — local, offline, no API key) + the model id + a content-
   SHA so re-embedding on prompt/embedder swaps is cheap. Users who
   flip to a 1536-dim remote embedder (text-embedding-3-small) will
   need a follow-up migration; documented in the ticket.
3. HNSW index on ``embedding vector_cosine_ops``. Defaults
   ``m=16, ef_construction=64`` are pg_vector's recommended starting
   point — good recall/latency tradeoff up to ~1M rows, which is ~10x
   our current backlog.
4. Three cross-link columns on ``job_listings``:
   - ``duplicate_of``   — FK self-reference. Points at the source row
     whose scored axes were reused.
   - ``semantic_sim``   — REAL in [0, 1]; cosine similarity to that
     source row, for operator inspection.
   - ``score_reused_from`` — FK self-reference. Usually equals
     ``duplicate_of`` but kept separate so future logic (e.g. re-score
     a dup when the scoring prompt changes) can split them.

All additive; existing rows get NULL cross-links, which the UI renders
as "no dup flag".

Idempotent via IF NOT EXISTS so partial replays are safe.
"""

from __future__ import annotations

from alembic import op

revision = "2026_04_22_0005"
down_revision = "2026_04_22_0004"
branch_labels = None
depends_on = None


_EMB_TABLE = "job_embeddings"
_EMB_HNSW = "idx_job_embeddings_hnsw_cosine"
_EMB_MODEL = "idx_job_embeddings_model"
_LIST_TABLE = "job_listings"
_DUP_IDX = "idx_job_listings_duplicate_of"


def upgrade() -> None:
    """Install pgvector, add job_embeddings, extend job_listings."""
    # 1. pgvector
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")

    # 2. job_embeddings table (FK cascades on parent delete so the
    #    vectors never outlive their JobListing).
    op.execute(
        f"""
        CREATE TABLE IF NOT EXISTS {_EMB_TABLE} (
            job_id       BIGINT PRIMARY KEY
                REFERENCES {_LIST_TABLE}(id) ON DELETE CASCADE,
            model        TEXT        NOT NULL,
            dim          INTEGER     NOT NULL,
            embedding    vector(384) NOT NULL,
            content_sha  TEXT        NOT NULL,
            created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """,
    )

    # 3. HNSW ANN index (cosine distance). Skipped with IF NOT EXISTS.
    op.execute(
        f"""
        CREATE INDEX IF NOT EXISTS {_EMB_HNSW}
            ON {_EMB_TABLE}
            USING hnsw (embedding vector_cosine_ops)
            WITH (m = 16, ef_construction = 64)
        """,
    )
    # Model-filter btree for the "re-embed only rows scored with the old
    # model" maintenance path.
    op.execute(
        f"CREATE INDEX IF NOT EXISTS {_EMB_MODEL} ON {_EMB_TABLE} (model)",
    )

    # 4. job_listings cross-links. Self-FK is deferrable-initially-immediate
    #    by default which is what we want (no dangling references mid-txn).
    op.execute(
        f"""
        ALTER TABLE {_LIST_TABLE}
            ADD COLUMN IF NOT EXISTS duplicate_of BIGINT
                REFERENCES {_LIST_TABLE}(id) ON DELETE SET NULL,
            ADD COLUMN IF NOT EXISTS semantic_sim REAL,
            ADD COLUMN IF NOT EXISTS score_reused_from BIGINT
                REFERENCES {_LIST_TABLE}(id) ON DELETE SET NULL
        """,
    )
    # Partial index — most rows will have duplicate_of NULL, no reason to
    # index those. Makes "show all dup rows" query fast and keeps the
    # index tiny.
    op.execute(
        f"""
        CREATE INDEX IF NOT EXISTS {_DUP_IDX}
            ON {_LIST_TABLE} (duplicate_of)
            WHERE duplicate_of IS NOT NULL
        """,
    )


def downgrade() -> None:
    """Drop cross-links + job_embeddings. Leave the pgvector extension
    in place — it may be used by other tables we don't own."""
    op.execute(f"DROP INDEX IF EXISTS {_DUP_IDX}")
    op.execute(
        f"""
        ALTER TABLE {_LIST_TABLE}
            DROP COLUMN IF EXISTS score_reused_from,
            DROP COLUMN IF EXISTS semantic_sim,
            DROP COLUMN IF EXISTS duplicate_of
        """,
    )
    op.execute(f"DROP INDEX IF EXISTS {_EMB_HNSW}")
    op.execute(f"DROP INDEX IF EXISTS {_EMB_MODEL}")
    op.execute(f"DROP TABLE IF EXISTS {_EMB_TABLE}")
    # Deliberately NOT dropping CREATE EXTENSION vector — shared infra.
