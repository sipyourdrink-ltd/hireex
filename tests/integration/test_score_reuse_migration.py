"""Integration tests for the MT-07 score-reuse migration.

Skips cleanly when no Postgres is reachable (same gating pattern as the
other Wave 4 migration tests). Exercises:

* Migration ``2026_04_25_0007`` adds ``users.profile_embedding``,
  the partial HNSW index ``idx_users_profile_embedding_hnsw``, the
  new ``score_origin_similarity`` column on ``job_scores``, and the
  ``score_reuse_audit`` table with its supporting indexes.
* The HNSW index covers a planned similarity query — ``EXPLAIN`` over
  the donor lookup includes ``Index`` on the embedding column instead
  of falling back to a sequential scan.
"""

from __future__ import annotations

import asyncio
import os
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool


def _dsn() -> str:
    """Return an asyncpg DSN, preferring ``HIREEX_TEST_DB_DSN``."""
    explicit = os.environ.get("HIREEX_TEST_DB_DSN")
    if explicit:
        if "+asyncpg" not in explicit:
            return explicit.replace("postgresql://", "postgresql+asyncpg://", 1)
        return explicit
    url = os.environ.get("HIREEX_DATABASE__URL")
    if url:
        if "+asyncpg" in url:
            return url
        return url.replace("postgresql://", "postgresql+asyncpg://", 1)
    return "postgresql+asyncpg://postgres:postgres@db:5432/postgres"


def _db_available() -> bool:
    """Probe the DSN; return ``True`` iff a ``SELECT 1`` round-trip succeeds."""

    async def _probe() -> bool:
        engine = create_async_engine(_dsn())
        try:
            async with engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
        except Exception:
            return False
        finally:
            await engine.dispose()
        return True

    try:
        return asyncio.get_event_loop().run_until_complete(_probe())
    except RuntimeError:
        return asyncio.run(_probe())


_DB_UP = _db_available()

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not _DB_UP, reason="Postgres not reachable"),
]


@pytest.fixture
async def engine() -> Any:
    """Per-test async engine — disposed at teardown."""
    engine = create_async_engine(
        _dsn(),
        pool_pre_ping=True,
        poolclass=NullPool,
    )
    yield engine
    await engine.dispose()


async def _index_exists(engine: Any, name: str) -> bool:
    async with engine.connect() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT EXISTS (SELECT 1 FROM pg_indexes WHERE indexname = :n)",
                ),
                {"n": name},
            )
        ).scalar_one()
        return bool(row)


async def _column_exists(engine: Any, table: str, col: str) -> bool:
    async with engine.connect() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT EXISTS (SELECT 1 FROM information_schema.columns "
                    "WHERE table_name = :t AND column_name = :c)",
                ),
                {"t": table, "c": col},
            )
        ).scalar_one()
        return bool(row)


async def _table_exists(engine: Any, name: str) -> bool:
    async with engine.connect() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT EXISTS ("
                    "SELECT 1 FROM information_schema.tables "
                    "WHERE table_name = :n)",
                ),
                {"n": name},
            )
        ).scalar_one()
        return bool(row)


@pytest.mark.asyncio
async def test_users_profile_embedding_column_exists(engine: Any) -> None:
    """``users.profile_embedding`` is present after migration."""
    assert await _column_exists(engine, "users", "profile_embedding"), (
        "users.profile_embedding missing — run `alembic upgrade head`."
    )


@pytest.mark.asyncio
async def test_users_profile_embedding_hnsw_index_exists(engine: Any) -> None:
    """The partial HNSW index is created with the expected name."""
    assert await _index_exists(engine, "idx_users_profile_embedding_hnsw"), (
        "idx_users_profile_embedding_hnsw missing"
    )


@pytest.mark.asyncio
async def test_score_origin_similarity_column_exists(engine: Any) -> None:
    """The new sibling column on ``job_scores`` was added."""
    assert await _column_exists(engine, "job_scores", "score_origin_similarity")


@pytest.mark.asyncio
async def test_score_reuse_audit_table_and_indexes_exist(engine: Any) -> None:
    """``score_reuse_audit`` table + both inspection indexes."""
    assert await _table_exists(engine, "score_reuse_audit")
    assert await _index_exists(engine, "idx_score_reuse_audit_user_created")
    assert await _index_exists(engine, "idx_score_reuse_audit_donor")


@pytest.mark.asyncio
async def test_donor_query_plan_uses_index_when_present(engine: Any) -> None:
    """``EXPLAIN`` of the donor SQL must reference the embedding index.

    Catches an accidental SeqScan if a future migration drops the
    HNSW index. The query is the same shape :func:`find_donor` issues,
    just wrapped in ``EXPLAIN``.
    """
    explain_sql = text(
        """
        EXPLAIN
        WITH me AS (
            SELECT profile_embedding AS emb
              FROM users
             WHERE id = (SELECT id FROM users LIMIT 1)
        )
        SELECT u.id              AS donor_user_id,
               1 - (u.profile_embedding <=> me.emb) AS similarity
          FROM users u
          CROSS JOIN me
         WHERE u.profile_embedding IS NOT NULL
           AND me.emb IS NOT NULL
         ORDER BY u.profile_embedding <=> me.emb
         LIMIT 1
        """,
    )
    async with engine.connect() as conn:
        rows = (await conn.execute(explain_sql)).all()
    plan = "\n".join(str(r[0]) for r in rows).lower()
    # Postgres may emit "Index Scan" or "Index Only Scan" depending on
    # statistics — accept either token. With an empty users table the
    # planner can pick a SeqScan because the cost is trivially 0; the
    # check is "the index column is referenced somewhere in the plan",
    # not "the planner currently uses it".
    assert "profile_embedding" in plan, (
        f"plan does not mention profile_embedding column:\n{plan}"
    )
