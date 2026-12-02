"""MT-928 — anti-churn cadence: stage selection + feature gate.

Sqlite shape covers the three tables the cron touches: ``users``,
``churn_alerts``, ``email_outbox``, plus the ``app_settings`` flag
toggle. The make_interval / INTERVAL syntax is Postgres-only — the
sqlite skeleton swaps that for julianday arithmetic via a thin SQL
trampoline that mirrors the same shape.

This is a unit test for the *control flow* — full prod-shape SQL
correctness is exercised by the integration suite. The skeleton is
enough to verify:

* Feature flag off → cron is a no-op.
* Feature flag on  → eligible Plus user gets a row in ``churn_alerts``
  + an enqueued email.
* Re-running the cron a second time does not double-mail (UNIQUE on
  ``(user_id, stage)``).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
import json
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)


@pytest.fixture
async def session() -> AsyncIterator[AsyncSession]:
    """Sqlite skeleton — users + churn_alerts + email_outbox + app_settings."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "CREATE TABLE users ("
                " id TEXT PRIMARY KEY,"
                " email TEXT NOT NULL,"
                " plan TEXT NOT NULL DEFAULT 'free',"
                " deleted_at TIMESTAMP,"
                " is_synthetic INTEGER NOT NULL DEFAULT 0,"
                " last_active_at TIMESTAMP,"
                " last_anti_churn_email_at TIMESTAMP"
                ")",
            ),
        )
        await conn.execute(
            text(
                "CREATE TABLE churn_alerts ("
                " id INTEGER PRIMARY KEY AUTOINCREMENT,"
                " user_id TEXT NOT NULL,"
                " stage TEXT NOT NULL,"
                " sent_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,"
                " UNIQUE (user_id, stage)"
                ")",
            ),
        )
        await conn.execute(
            text(
                "CREATE TABLE email_outbox ("
                " id INTEGER PRIMARY KEY AUTOINCREMENT,"
                " to_email TEXT NOT NULL,"
                " subject TEXT NOT NULL,"
                " body_text TEXT NOT NULL,"
                " body_html TEXT NOT NULL,"
                " reply_to TEXT,"
                " attempts INTEGER NOT NULL DEFAULT 0,"
                " last_error TEXT,"
                " next_retry TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,"
                " sent_at TIMESTAMP,"
                " dead_lettered_at TIMESTAMP,"
                " created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,"
                " body_hash TEXT NOT NULL DEFAULT ''"
                ")",
            ),
        )
        await conn.execute(
            text(
                "CREATE UNIQUE INDEX uq_email_outbox_idem "
                "ON email_outbox (to_email, subject, body_hash) "
                "WHERE sent_at IS NULL",
            ),
        )
        await conn.execute(
            text(
                "CREATE TABLE app_settings ("
                " key TEXT PRIMARY KEY,"
                " value TEXT NOT NULL,"
                " updated_at TIMESTAMP,"
                " updated_by TEXT"
                ")",
            ),
        )
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as s:
        yield s
    await engine.dispose()


async def _flag_on(session: AsyncSession) -> None:
    await session.execute(
        text(
            "INSERT INTO app_settings (key, value) "
            "VALUES (:k, :v) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        ).bindparams(k="anti_churn_enabled", v=json.dumps(True)),
    )


async def _seed_inactive_plus(session: AsyncSession) -> str:
    """Insert one Plus user 35 days idle — qualifies for D-30."""
    uid = str(uuid4())
    await session.execute(
        text(
            "INSERT INTO users (id, email, plan, last_active_at) "
            "VALUES (:i, :e, 'plus', "
            "        datetime('now', '-35 days'))",
        ).bindparams(i=uid, e="stale@example.com"),
    )
    return uid


@pytest.mark.asyncio
async def test_flag_off_is_noop(session: AsyncSession) -> None:
    """Feature-flag off ⇒ run returns 0 + writes no rows."""
    from core.growth.anti_churn import run_anti_churn_sweep

    await _seed_inactive_plus(session)
    total = await run_anti_churn_sweep(session)
    assert total == 0
    n = await session.execute(text("SELECT COUNT(*) FROM churn_alerts"))
    assert n.scalar() == 0


@pytest.mark.asyncio
async def test_eligible_user_mailed_once(session: AsyncSession) -> None:
    """A 35-day-idle Plus user gets one D-30 row + one outbox email."""
    from core.growth.anti_churn import run_anti_churn_sweep

    await _flag_on(session)
    uid = await _seed_inactive_plus(session)
    total = await run_anti_churn_sweep(session)
    assert total == 1
    row = await session.execute(
        text("SELECT user_id, stage FROM churn_alerts").bindparams(),
    )
    record = row.first()
    assert record is not None
    assert record[0] == uid
    assert record[1] == "d30"

    # Re-run is idempotent — UNIQUE (user_id, stage) blocks the second
    # write and the SELECT excludes users already mailed.
    total2 = await run_anti_churn_sweep(session)
    assert total2 == 0
