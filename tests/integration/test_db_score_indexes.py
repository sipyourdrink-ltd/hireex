"""MT-584 — planner picks ``ix_job_scores_user_id`` for the UUID bind path.

After MT-22 + MT-38 retyped ``job_scores.user_id`` from ``VARCHAR(100)``
to ``uuid``, a residual ``::text`` cast in ``flows/score.py`` plus
``str(current_user.id)`` SQL binds in ``api/routes/jobs.py`` forced the
planner into a seq scan on cold caches. Stage timings showed ~120 ms
``_get_unscored_jobs_impl`` against a 30 K corpus with seq scan vs ~6 ms
once the cast is dropped and the bind value is shipped as a uuid.

This test validates the planner choice end-to-end:

* Skips cleanly when no Postgres is reachable (mirrors the pattern in
  ``test_job_scores_migration.py``).
* Runs ``EXPLAIN (FORMAT JSON)`` on the canonical join shape — both
  with a python ``UUID`` bind (the post-fix shape) and with a python
  ``str`` bind (the pre-fix shape) — and asserts the post-fix shape
  picks the user-scoped index.
"""

from __future__ import annotations

import asyncio
import json
import os
from typing import Any
from uuid import uuid4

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
    """Probe the DSN; return True iff ``SELECT 1`` round-trips."""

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
    """Per-test async engine; disposed at teardown."""
    engine = create_async_engine(_dsn(), pool_pre_ping=True, poolclass=NullPool)
    yield engine
    await engine.dispose()


def _plan_node_has_index_scan_on(plan: dict[str, Any], index_name: str) -> bool:
    """Recursively walk an EXPLAIN-JSON plan tree for an Index Scan.

    Postgres EXPLAIN JSON nests via ``Plans``; an Index Scan / Bitmap
    Index Scan node carries the index name on ``Index Name``. Used
    instead of a substring grep so an unrelated index name with the
    same prefix doesn't false-positive the assertion.
    """
    if not isinstance(plan, dict):
        return False
    node_type = str(plan.get("Node Type", ""))
    plan_index = str(plan.get("Index Name", ""))
    if "Index" in node_type and plan_index == index_name:
        return True
    for child in plan.get("Plans", []) or []:
        if _plan_node_has_index_scan_on(child, index_name):
            return True
    return False


async def test_uuid_bind_picks_user_scoped_index(engine: Any) -> None:
    """The post-fix bind shape MUST pick ``ix_job_scores_user_id``.

    Acceptance pulled from MT-584: an ``EXPLAIN (FORMAT JSON)`` on the
    canonical ``job_listings LEFT JOIN job_scores`` shape with a UUID
    bind value should hit ``ix_job_scores_user_id`` (the per-user UUID
    btree). A ``Seq Scan`` here means the optimiser punted on the
    type-matched bind — exactly the regression the ticket guards.
    """
    async with engine.connect() as conn:
        # Skip if the index isn't present in this environment (CI uses
        # a freshly-migrated DB; local dev might lag a migration).
        idx_row = await conn.execute(
            text(
                "SELECT 1 FROM pg_indexes WHERE indexname = 'ix_job_scores_user_id'",
            ),
        )
        if idx_row.scalar() is None:
            pytest.skip(
                "ix_job_scores_user_id missing; run alembic upgrade head",
            )

        # Force the planner to favour index scans over a seq scan even on
        # the empty test table — without this, an empty job_scores would
        # get a seq scan trivially and the test would be vacuous.
        await conn.execute(text("SET LOCAL enable_seqscan = OFF"))

        # ``js.id`` is selected so the planner cannot remove the LEFT JOIN:
        # with the (user_id, job_id) unique index, ``SELECT 1`` lets
        # PostgreSQL drop job_scores from the plan entirely (review B2).
        plan_row = await conn.execute(
            text(
                "EXPLAIN (FORMAT JSON) "
                "SELECT js.id "
                "  FROM job_listings jl "
                "  LEFT JOIN job_scores js "
                "    ON js.job_id = jl.id AND js.user_id = :user_id "
                " LIMIT 1",
            ),
            {"user_id": uuid4()},  # python UUID — the post-fix shape.
        )
        explain = plan_row.scalar()
        if isinstance(explain, str):
            explain = json.loads(explain)
        plan = explain[0]["Plan"] if isinstance(explain, list) else explain["Plan"]
        # Every job_scores index whose leading column is user_id. On a
        # fresh, empty table the planner rightly prefers the composite
        # (user_id, job_id) unique index for this join; MT-584 guards that
        # the UUID bind can use *a* user-scoped index at all (review B2).
        user_indexes = {
            row[0]
            for row in (
                await conn.execute(
                    text(
                        "SELECT i.relname FROM pg_index x "
                        "JOIN pg_class i ON i.oid = x.indexrelid "
                        "JOIN pg_class t ON t.oid = x.indrelid "
                        "JOIN pg_attribute a ON a.attrelid = t.oid "
                        " AND a.attnum = x.indkey[0] "
                        "WHERE t.relname = 'job_scores' AND a.attname = 'user_id'",
                    ),
                )
            ).all()
        }

    assert "ix_job_scores_user_id" in user_indexes
    assert any(_plan_node_has_index_scan_on(plan, name) for name in user_indexes), (
        "MT-584 regression: planner did not use a user_id index of "
        f"job_scores for a UUID-typed bind. Plan: {json.dumps(plan, indent=2)[:500]}"
    )


async def test_str_bind_still_works_via_implicit_cast(engine: Any) -> None:
    """A python ``str`` UUID literal MUST still be acceptable as a bind.

    asyncpg + Postgres accept a string of UUID shape and implicitly cast
    it. We don't assert plan choice here — the planner CAN still pick
    the index for a syntactically-valid UUID literal — we just assert
    the query doesn't raise. This regression-guards future refactors
    that might over-rotate to UUID-only and break older callers.
    """
    async with engine.connect() as conn:
        idx_row = await conn.execute(
            text(
                "SELECT 1 FROM pg_indexes WHERE indexname = 'ix_job_scores_user_id'",
            ),
        )
        if idx_row.scalar() is None:
            pytest.skip(
                "ix_job_scores_user_id missing; run alembic upgrade head",
            )

        plan_row = await conn.execute(
            text(
                "EXPLAIN (FORMAT JSON) "
                "SELECT 1 "
                "  FROM job_listings jl "
                "  LEFT JOIN job_scores js "
                "    ON js.job_id = jl.id AND js.user_id = :user_id "
                " LIMIT 1",
            ),
            {"user_id": str(uuid4())},  # str UUID — the legacy shape.
        )
        explain = plan_row.scalar()
        # Did not raise -> the implicit cast is still accepted.
        assert explain is not None
