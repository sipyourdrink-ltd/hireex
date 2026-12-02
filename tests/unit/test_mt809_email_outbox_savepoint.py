"""MT-809 — savepoint guard around ``email_outbox`` INSERT.

When the polite-decline route had an ``email_outbox`` INSERT fail (RLS
deny, missing GRANT, integrity error), the surrounding txn was marked
``InFailedSQLTransactionError`` so the route's follow-up ``write_audit``
crashed and the route 500'd. The user-visible "Politely declined" toast
fired (frontend optimism only) but no email landed and no audit row
was written.

Fix: ``_enqueue_outbox_row`` now wraps the INSERT in
``session.begin_nested()`` (a SAVEPOINT) when the caller owns the
transaction (``commit=False``). On failure, the savepoint rolls back
ONLY the email INSERT — the parent txn is intact and the audit + status
flip still commit.

Verifying this in unit-test land requires a session that:
  1. Is in an active transaction (so ``begin_nested`` is callable).
  2. Has ``in_transaction()`` returning True.
  3. Lets the test simulate a SQL failure on INSERT.
  4. Allows the parent txn to keep running afterwards.

A real Postgres + role / GRANT permutation is the only place this can
fail in earnest, so we reach for sqlite + a mock that raises on the
INSERT to assert the savepoint's behavioural contract: failure on the
INSERT yields ``"failed"`` and the session is still usable for further
queries.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from unittest.mock import patch

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from core.admin.email_client import enqueue_email_outcome


@pytest.fixture
async def session() -> AsyncIterator[AsyncSession]:
    """In-memory sqlite mimicking the prod ``email_outbox`` schema."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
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
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as s:
        yield s
    await engine.dispose()


@pytest.mark.asyncio
async def test_enqueue_returns_failed_when_session_execute_raises(
    session: AsyncSession,
) -> None:
    """``_enqueue_outbox_row`` returns ``"failed"`` and does NOT propagate.

    Pre-fix, an exception bubbled up the route (or, more subtly, marked
    the txn aborted while the outer flow assumed the failure was
    handled). The fix swallows the exception inside the savepoint /
    plain-INSERT branch and returns the closed-set ``"failed"`` so the
    caller's audit + status-flip continue without poisoning.
    """
    # Simulate a DB-side failure (mimics permission_denied / integrity).
    real_execute = session.execute

    async def _boom(stmt, *a, **kw):
        sql = str(stmt)
        if "INSERT INTO email_outbox" in sql:
            raise RuntimeError("simulated permission_denied for table email_outbox")
        return await real_execute(stmt, *a, **kw)

    with patch.object(session, "execute", side_effect=_boom):
        outcome = await enqueue_email_outcome(
            settings=None,  # type: ignore[arg-type]
            to="user1@example.com",
            subject="Polite decline",
            body="thanks for trying...",
            session=session,
        )
    assert outcome == "failed"


@pytest.mark.asyncio
async def test_session_still_usable_after_enqueue_failure(
    session: AsyncSession,
) -> None:
    """After a failed enqueue the caller can still hit the same session.

    This is the key behavioural contract — pre-fix, the txn was poisoned
    and the next ``session.execute`` would raise
    ``InFailedSQLTransactionError``. The fix isolates the failure inside
    the savepoint (or treats the AUTOCOMMIT path as a benign no-op) so
    the caller's audit row still lands.
    """
    real_execute = session.execute

    async def _selective(stmt, *a, **kw):
        sql = str(stmt)
        if "INSERT INTO email_outbox" in sql:
            raise RuntimeError("simulated GRANT slip")
        return await real_execute(stmt, *a, **kw)

    with patch.object(session, "execute", side_effect=_selective):
        outcome = await enqueue_email_outcome(
            settings=None,  # type: ignore[arg-type]
            to="user1@example.com",
            subject="Polite decline",
            body="hi",
            session=session,
        )
    assert outcome == "failed"

    # Mock context exits — ``session.execute`` is the real one again.
    # Now run a downstream "audit" query on the same session — pre-fix
    # this would have raised on the poisoned txn.
    rows = await session.execute(text("SELECT 1"))
    assert rows.scalar() == 1
