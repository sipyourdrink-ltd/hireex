"""MT-907 — pre-INSERT suppression check in ``enqueue_email_outcome``.

Verifies that ``enqueue_email_outcome`` returns ``"failed"`` and writes
zero rows when the recipient is in ``email_suppressions``, covering the
enqueue-time race described in the ticket.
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
    """In-memory sqlite with both email tables."""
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
                " suppressed_at TIMESTAMP,"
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
                "WHERE sent_at IS NULL AND suppressed_at IS NULL",
            ),
        )
        await conn.execute(
            text(
                "CREATE TABLE email_suppressions ("
                " email TEXT PRIMARY KEY,"
                " reason TEXT NOT NULL DEFAULT 'unsubscribe',"
                " created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,"
                " source_token TEXT"
                ")",
            ),
        )
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as s:
        yield s
    await engine.dispose()


@pytest.mark.asyncio
async def test_suppressed_user_enqueue_returns_failed(
    session: AsyncSession,
) -> None:
    """Enqueuing to a suppressed address returns ``failed``, writes no row."""
    await session.execute(
        text(
            "INSERT INTO email_suppressions (email) VALUES (:e)",
        ),
        {"e": "unsubbed@example.com"},
    )
    await session.commit()

    outcome = await enqueue_email_outcome(
        settings=None,  # type: ignore[arg-type]
        to="unsubbed@example.com",
        subject="Shortlist ready",
        body="You have new matches",
        session=session,
    )

    assert outcome == "failed"
    res = await session.execute(text("SELECT COUNT(*) FROM email_outbox"))
    assert res.scalar() == 0


@pytest.mark.asyncio
async def test_non_suppressed_user_enqueue_inserts(
    session: AsyncSession,
) -> None:
    """Enqueuing to a non-suppressed address inserts normally."""
    outcome = await enqueue_email_outcome(
        settings=None,  # type: ignore[arg-type]
        to="active@example.com",
        subject="Welcome",
        body="Hello!",
        session=session,
    )

    assert outcome == "inserted"
    res = await session.execute(text("SELECT COUNT(*) FROM email_outbox"))
    assert res.scalar() == 1


@pytest.mark.asyncio
async def test_suppression_case_insensitive(session: AsyncSession) -> None:
    """Suppression check is case-insensitive on the stored address."""
    await session.execute(
        text("INSERT INTO email_suppressions (email) VALUES (:e)"),
        {"e": "user@example.com"},
    )
    await session.commit()

    outcome = await enqueue_email_outcome(
        settings=None,  # type: ignore[arg-type]
        to="USER@EXAMPLE.COM",
        subject="Test",
        body="body",
        session=session,
    )

    assert outcome == "failed"
    res = await session.execute(text("SELECT COUNT(*) FROM email_outbox"))
    assert res.scalar() == 0
