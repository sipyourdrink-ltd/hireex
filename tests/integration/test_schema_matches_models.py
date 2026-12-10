"""The migrated schema carries every column the ORM models write (review B1).

On a fresh database the repaired migration chain once ended without
``job_scores.score_origin``, so every score upsert failed on a new lite
volume. This test compares each mapped table with the live schema after
``alembic upgrade head``. It skips when no migrated database is reachable.
"""

from __future__ import annotations

import os

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlmodel import SQLModel

import core.db.models  # noqa: F401  (registers every table)

pytestmark = pytest.mark.integration


def _url() -> str:
    return os.environ.get(
        "HIREEX_DATABASE__URL",
        "postgresql+asyncpg://user:pass@localhost:5432/hireex",
    )


async def _live_columns() -> dict[str, set[str]]:
    engine = create_async_engine(_url())
    try:
        async with engine.connect() as conn:
            head = await conn.execute(
                text("SELECT to_regclass('alembic_version') IS NOT NULL")
            )
            if not head.scalar():
                pytest.skip("run alembic upgrade head")

            def _read(sync_conn: object) -> dict[str, set[str]]:
                insp = inspect(sync_conn)
                return {
                    name: {c["name"] for c in insp.get_columns(name)}
                    for name in insp.get_table_names()
                }

            return await conn.run_sync(_read)
    except (OSError, ConnectionError) as exc:
        pytest.skip(f"database unreachable: {type(exc).__name__}")
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_every_model_column_exists_after_migrations() -> None:
    live = await _live_columns()
    missing = {
        name: sorted({c.name for c in table.columns} - live.get(name, set()))
        for name, table in SQLModel.metadata.tables.items()
    }
    missing = {name: cols for name, cols in missing.items() if cols}
    assert missing == {}, f"model columns missing from the schema: {missing}"


@pytest.mark.asyncio
async def test_job_scores_score_origin_defaults_to_native() -> None:
    await _live_columns()  # skips without a migrated database
    engine = create_async_engine(_url())
    try:
        async with engine.connect() as conn:
            row = (
                await conn.execute(
                    text(
                        "SELECT column_default, character_maximum_length "
                        "FROM information_schema.columns "
                        "WHERE table_name = 'job_scores' "
                        "AND column_name = 'score_origin'"
                    )
                )
            ).first()
    finally:
        await engine.dispose()
    assert row is not None
    assert "native" in (row[0] or "")
    assert row[1] == 64
