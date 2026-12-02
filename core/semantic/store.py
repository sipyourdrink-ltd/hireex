"""pgvector-backed storage helpers for :mod:`core.semantic`.

Wraps three operations the dedup stage needs:

* :func:`upsert_embedding` — idempotent write into ``job_embeddings`` keyed
  by ``job_id`` (one embedding per JobListing row).
* :func:`nearest_neighbor` — HNSW-backed cosine search with a minimum
  similarity gate, used to find a candidate duplicate for an incoming job.
* :func:`fetch_scored_axes` — per-user SQL fetch of the score-related
  columns from ``job_scores`` so the caller can copy them onto the dup
  row without re-querying.

MT-252: ``fetch_scored_axes`` was reading from ``job_listings`` after the
MT-04 schema migration moved per-user score columns to ``job_scores``.
The legacy table retained NULLs on every fresh row, which silently turned
the cosine-dedup score-reuse path into a no-op (rows landed with NULL
axes, ``unified_score IS NOT NULL`` filters in the API hid them, users
saw a shorter shortlist than they should). Reading from ``job_scores``
restores the per-user score-reuse contract.

All functions use the project-wide async session from
:mod:`core.db.engine`. Vectors are passed as plain ``list[float]`` and bound
via :class:`pgvector.sqlalchemy.Vector` — that type adapts both Python
sequences and numpy arrays, so callers never touch psycopg / pgvector APIs
directly.
"""

from __future__ import annotations

import logging
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import bindparam, text

from core.db.engine import get_session

logger = logging.getLogger(__name__)


# Columns copied onto a duplicate row. Kept here (not in ``dedup``) so the
# SQL and the :class:`SemanticMatch` dataclass stay in lock-step.
_SCORED_AXES_COLUMNS: tuple[str, ...] = (
    "unified_score",
    "match_score",
    "penalty_score",
    "risk_score",
    "friction_score",
    "role_fit",
    "stack_match",
    "ai_depth",
    "salary_potential",
    "growth",
    "ai_model_reasoning",
    "tailoring_hint",
    # MT-119 — copy the source row's prefilter score onto the dup mirror
    # so the standalone sweep (``flows/prefilter.py`` selects on
    # ``prefilter_match_score IS NULL``) does not re-bill the LLM and
    # potentially undo the shortlist outcome.
    "prefilter_match_score",
)


async def upsert_embedding(
    job_id: int,
    embedding: list[float],
    model: str,
    content_sha: str,
) -> None:
    """Insert or refresh the embedding row for ``job_id``.

    Uses ``ON CONFLICT (job_id) DO UPDATE`` so re-embedding after a model
    or prompt change is a single round-trip. ``dim`` is derived from the
    incoming vector — callers never pass it explicitly.

    The UPDATE clause is gated on ``content_sha`` or ``model`` actually
    changing (``IS DISTINCT FROM`` — NULL-safe). When nothing changed the
    row becomes a no-op write and ``created_at`` keeps its original value,
    so "embedding first seen" timestamps survive repeated persist calls
    (bug B#5).

    Args:
        job_id: Primary key of the parent :class:`~core.db.models.JobListing`.
        embedding: Dense vector; length must match the column dimensionality
            (``vector(384)`` in v1).
        model: Identifier persisted verbatim — used for "re-embed only rows
            scored with the old model" maintenance queries.
        content_sha: SHA of the exact text fed to the embedder (stable re-key
            for future backfills).
    """
    stmt = text(
        """
        INSERT INTO job_embeddings (job_id, model, dim, embedding, content_sha)
        VALUES (:job_id, :model, :dim, :embedding, :content_sha)
        ON CONFLICT (job_id) DO UPDATE SET
            model       = EXCLUDED.model,
            dim         = EXCLUDED.dim,
            embedding   = EXCLUDED.embedding,
            content_sha = EXCLUDED.content_sha,
            created_at  = now()
        WHERE job_embeddings.content_sha IS DISTINCT FROM EXCLUDED.content_sha
           OR job_embeddings.model       IS DISTINCT FROM EXCLUDED.model
        """,
    ).bindparams(bindparam("embedding", type_=Vector(len(embedding))))
    async with get_session() as session:
        await session.execute(
            stmt,
            {
                "job_id": job_id,
                "model": model,
                "dim": len(embedding),
                "embedding": embedding,
                "content_sha": content_sha,
            },
        )


async def nearest_neighbor(
    embedding: list[float],
    *,
    min_cosine: float,
    exclude_job_id: int | None = None,
) -> tuple[int, float] | None:
    """Return the closest row in ``job_embeddings`` above ``min_cosine``.

    Uses pgvector's ``<=>`` cosine-distance operator (``1 - cosine``);
    the HNSW index serves the ORDER BY and the WHERE filter is applied
    post-rank. ``LIMIT 1`` keeps it to a single row.

    Args:
        embedding: Query vector. Must match the column dimensionality.
        min_cosine: Minimum cosine similarity (0..1) to accept a hit.
        exclude_job_id: Optional row to skip — useful when re-embedding an
            existing job (avoids returning itself).

    Returns:
        ``(job_id, cosine)`` of the best match, or ``None`` when no row
        clears the threshold.
    """
    # INNER JOIN filters out embeddings whose parent row is archived —
    # we never want to reuse the scored axes of a row the user
    # explicitly retired (bug hunt B #2).
    # MT-559: filter out zero-norm vectors and NaN cosines so a
    # fastembed crash that wrote ``[0.0] * 384`` cannot silently drop
    # every NN result. ``x = x`` is false for NaN, so the equality
    # clause acts as a NaN guard.
    sql = """
        SELECT je.job_id,
               1 - (je.embedding <=> :vec) AS cosine
        FROM job_embeddings je
        JOIN job_listings jl ON jl.id = je.job_id
        WHERE vector_norm(je.embedding) > 0
          AND (1 - (je.embedding <=> :vec)) >= :min_cosine
          AND (1 - (je.embedding <=> :vec))
              = (1 - (je.embedding <=> :vec))
          AND jl.is_archived = FALSE
    """
    params: dict[str, Any] = {"vec": embedding, "min_cosine": min_cosine}
    if exclude_job_id is not None:
        sql += " AND je.job_id != :exclude_id"
        params["exclude_id"] = exclude_job_id
    sql += " ORDER BY je.embedding <=> :vec LIMIT 1"

    stmt = text(sql).bindparams(bindparam("vec", type_=Vector(len(embedding))))
    async with get_session() as session:
        row = (await session.execute(stmt, params)).first()
    if row is None:
        return None
    return int(row.job_id), float(row.cosine)


async def fetch_scored_axes(
    job_id: int,
    *,
    user_id: str | None = None,
) -> dict[str, Any]:
    """Fetch the score-related columns from ``job_scores`` for ``(job_id, user_id)``.

    MT-252: previously read from ``job_listings``, which has been
    score-column-free since MT-04. The new path reads ``job_scores``
    where the per-user score actually lives. ``user_id`` is required to
    pick the donor's score row; when omitted (defensive default for
    legacy callers), the function returns ``{}`` rather than picking an
    arbitrary user's bias.

    Returns an empty dict when no scored row exists for the pair (e.g.
    the donor was deleted, or the user has not been scored against this
    job yet). Numeric columns keep their native types; string columns
    stay strings — callers persist them verbatim on the duplicate row.

    Args:
        job_id: ``job_listings.id`` of the donor row whose axes we copy.
        user_id: Owner whose ``job_scores`` row supplies the values.
            ``None`` short-circuits (returns ``{}``) so we never
            silently leak another user's score across tenant boundary.
    """
    if not user_id:
        return {}
    cols = ", ".join(_SCORED_AXES_COLUMNS)
    stmt = text(
        f"SELECT {cols} FROM job_scores "
        "WHERE job_id = :job_id AND user_id = CAST(:user_id AS uuid)",
    )
    async with get_session() as session:
        row = (
            await session.execute(
                stmt,
                {"job_id": job_id, "user_id": str(user_id)},
            )
        ).first()
    if row is None:
        return {}
    return {col: getattr(row, col) for col in _SCORED_AXES_COLUMNS}


__all__ = [
    "fetch_scored_axes",
    "nearest_neighbor",
    "upsert_embedding",
]
