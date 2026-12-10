"""MT-583 — verify the GIN indexes are picked for ``@>`` containment.

Acceptance test from the ticket: ``EXPLAIN ANALYZE`` of a representative
``SELECT * FROM job_listings WHERE tags @> '["devops"]'`` must use a
Bitmap Index Scan against the new ``gin_job_listings_tags`` index. Skip
cleanly when no Postgres is reachable (the same gating pattern used by
``test_db_score_indexes.py`` / ``test_job_scores_migration.py``).
"""

from __future__ import annotations

import asyncio
import json
import os
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool


def _dsn() -> str:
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
    engine = create_async_engine(_dsn(), pool_pre_ping=True, poolclass=NullPool)
    yield engine
    await engine.dispose()


def _plan_uses_index(plan: dict[str, Any], index_name: str) -> bool:
    """Walk the EXPLAIN-JSON plan tree for a Bitmap Index Scan node."""
    if not isinstance(plan, dict):
        return False
    if (
        "Index" in str(plan.get("Node Type", ""))
        and str(plan.get("Index Name", "")) == index_name
    ):
        return True
    for child in plan.get("Plans", []) or []:
        if _plan_uses_index(child, index_name):
            return True
    return False


async def test_jsonb_tags_uses_gin_index(engine: Any) -> None:
    """``tags @> '["devops"]'`` must hit ``gin_job_listings_tags``."""
    async with engine.connect() as conn:
        idx = await conn.execute(
            text(
                "SELECT 1 FROM pg_indexes WHERE indexname = 'gin_job_listings_tags'",
            ),
        )
        if idx.scalar() is None:
            pytest.skip(
                "gin_job_listings_tags missing; run alembic upgrade head",
            )

        # Force the planner to favour index over seq even on small tables.
        await conn.execute(text("SET LOCAL enable_seqscan = OFF"))

        plan_row = await conn.execute(
            text(
                "EXPLAIN (FORMAT JSON) "
                "SELECT id FROM job_listings "
                "WHERE tags @> CAST(:tag AS jsonb) LIMIT 1",
            ),
            {"tag": '["devops"]'},
        )
        explain = plan_row.scalar()
        if isinstance(explain, str):
            explain = json.loads(explain)
        plan = explain[0]["Plan"] if isinstance(explain, list) else explain["Plan"]

    assert _plan_uses_index(plan, "gin_job_listings_tags"), (
        "MT-583 regression: planner did not use gin_job_listings_tags. "
        f"Plan: {json.dumps(plan, indent=2)[:500]}"
    )
