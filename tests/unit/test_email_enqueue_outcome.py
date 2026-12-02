"""MT-634 — ``enqueue_email_outcome`` reports inserted vs duplicate honestly.

The bug: ``_enqueue_outbox_row`` returned ``True`` whenever the INSERT
ran without throwing, even when the partial-unique idempotency index
short-circuited the row to a no-op. The auth route's "magic-link sent"
toast then lied to the user — the original row was still pending and
the user never saw a fresh email arrive.

Fix: tri-state outcome (``inserted`` / ``duplicate`` / ``failed``) so
the caller can render copy that matches reality.
"""

from __future__ import annotations

from collections.abc import AsyncIterator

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
    """In-memory sqlite mimicking the prod ``email_outbox`` schema.

    Mirrors the partial-unique idempotency index the prod migration
    creates so the duplicate path is actually hit.
    """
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
        # Mirror prod's partial-unique idempotency index.
        await conn.execute(
            text(
                "CREATE UNIQUE INDEX uq_email_outbox_idem "
                "ON email_outbox (to_email, subject, body_hash) "
                "WHERE sent_at IS NULL",
            ),
        )
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as s:
        yield s
    await engine.dispose()


@pytest.mark.asyncio
async def test_first_send_is_inserted(session: AsyncSession) -> None:
    """A fresh ``(to, subject, body)`` triple lands a row."""
    outcome = await enqueue_email_outcome(
        settings=None,  # type: ignore[arg-type]
        to="user1@example.com",
        subject="Welcome",
        body="hello",
        session=session,
    )
    assert outcome == "inserted"
    res = await session.execute(text("SELECT COUNT(*) FROM email_outbox"))
    assert res.scalar() == 1


@pytest.mark.asyncio
async def test_duplicate_within_pending_window_is_duplicate(
    session: AsyncSession,
) -> None:
    """Same triple while the first row is still pending → duplicate."""
    first = await enqueue_email_outcome(
        settings=None,  # type: ignore[arg-type]
        to="user1@example.com",
        subject="Welcome",
        body="hello",
        session=session,
    )
    second = await enqueue_email_outcome(
        settings=None,  # type: ignore[arg-type]
        to="user1@example.com",
        subject="Welcome",
        body="hello",
        session=session,
    )
    assert first == "inserted"
    assert second == "duplicate"
    res = await session.execute(text("SELECT COUNT(*) FROM email_outbox"))
    assert res.scalar() == 1


@pytest.mark.asyncio
async def test_post_send_resend_is_inserted(session: AsyncSession) -> None:
    """Once the first row is ``sent``, a re-send is a fresh insert.

    The partial-unique index is conditional on ``sent_at IS NULL``, so
    flipping ``sent_at`` releases the row and the next enqueue lands a
    new one — the user can legitimately ask for another magic link
    after the first delivered.
    """
    await enqueue_email_outcome(
        settings=None,  # type: ignore[arg-type]
        to="user1@example.com",
        subject="Welcome",
        body="hello",
        session=session,
    )
    # Simulate the worker draining the first row.
    await session.execute(
        text(
            "UPDATE email_outbox SET sent_at = CURRENT_TIMESTAMP "
            "WHERE to_email = 'user1@example.com'",
        ),
    )
    await session.commit()

    second = await enqueue_email_outcome(
        settings=None,  # type: ignore[arg-type]
        to="user1@example.com",
        subject="Welcome",
        body="hello",
        session=session,
    )
    assert second == "inserted"
    res = await session.execute(text("SELECT COUNT(*) FROM email_outbox"))
    assert res.scalar() == 2


@pytest.mark.asyncio
async def test_invalid_to_returns_failed(session: AsyncSession) -> None:
    """An empty / malformed recipient returns ``failed`` without writing."""
    outcome = await enqueue_email_outcome(
        settings=None,  # type: ignore[arg-type]
        to="not-an-email",
        subject="x",
        body="y",
        session=session,
    )
    assert outcome == "failed"
    res = await session.execute(text("SELECT COUNT(*) FROM email_outbox"))
    assert res.scalar() == 0
