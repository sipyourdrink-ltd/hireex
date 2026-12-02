"""Unit tests for the A-04 ``AuditLog`` writer.

The pure chain primitives (``canonical_form`` / ``compute_entry_hash``
/ ``verify_chain_entries``) are exercised in ``test_agent_models.py``
since A-01 owns them. This module tests :class:`AuditLog` end-to-end
against the compose Postgres: writes, verify, tamper detection,
concurrent-writer serialization, and replay order.

Every test acquires an ``AsyncSession``, wraps the body in a
``SAVEPOINT``, commits on success, and rolls back per-test state by
truncating ``agent_audit_entries``. The append-only trigger forbids
UPDATE on the real table, so the tamper test temporarily disables it
via ``ALTER TABLE ... DISABLE TRIGGER USER`` and restores at teardown.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
import logging
import os

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from core.agents.audit import hmac_secret_from_env
from core.agents.audit_log import AuditLog, VerificationResult

_SECRET = b"a04-unit-test-secret"


# ---------------------------------------------------------------------------
# DB reachability probe — copied from the test_agent_models.py pattern.
# ---------------------------------------------------------------------------


def _async_dsn() -> str:
    """Return an async SQLAlchemy DSN for the compose Postgres."""
    explicit = os.environ.get("HIREEX_TEST_DB_DSN")
    if explicit:
        if explicit.startswith("postgresql://"):
            return explicit.replace("postgresql://", "postgresql+asyncpg://", 1)
        return explicit
    # 2026-04-23 incident: vanilla ``pytest`` inside the api container
    # fell through to the live DSN and TRUNCATE'd production data.
    # Refuse the fall-back unless ``HIREEX_ALLOW_DESTRUCTIVE_TESTS=1``
    # is set (CI sets it against a disposable cluster). Without the
    # opt-in we return an unreachable sentinel so ``_probe_db`` fails
    # and the fixture skips — no more silent data loss.
    if os.environ.get("HIREEX_ALLOW_DESTRUCTIVE_TESTS") != "1":
        return "postgresql+asyncpg://127.0.0.1:1/__refused__"
    url = os.environ.get("HIREEX_DATABASE__URL")
    if url:
        return url
    return "postgresql+asyncpg://postgres:postgres@db:5432/postgres"


async def _probe_db() -> bool:
    """Try to open a transient connection to the compose Postgres."""
    engine = create_async_engine(_async_dsn())
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception:
        return False
    finally:
        await engine.dispose()
    return True


def _db_available() -> bool:
    """Return True iff the compose Postgres is reachable."""
    try:
        return asyncio.get_event_loop().run_until_complete(_probe_db())
    except RuntimeError:
        return asyncio.run(_probe_db())


_DB_UP = _db_available()
pytestmark = pytest.mark.skipif(
    not _DB_UP,
    reason="docker Postgres not reachable",
)


# ---------------------------------------------------------------------------
# Fixtures.
# ---------------------------------------------------------------------------


@pytest.fixture
async def engine() -> AsyncIterator[AsyncEngine]:
    """Per-test async engine against the compose Postgres."""
    eng = create_async_engine(_async_dsn(), pool_pre_ping=True)
    # Truncate the chain before and after each test so writes start fresh
    # on a clean chain.
    async with eng.begin() as conn:
        await conn.execute(
            text("TRUNCATE TABLE agent_audit_entries RESTART IDENTITY"),
        )
    try:
        yield eng
    finally:
        async with eng.begin() as conn:
            await conn.execute(
                text("TRUNCATE TABLE agent_audit_entries RESTART IDENTITY"),
            )
        await eng.dispose()


@pytest.fixture
async def session(engine: AsyncEngine) -> AsyncIterator[AsyncSession]:
    """Yield a single ``AsyncSession``; caller commits on success."""
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as s:
        yield s


@pytest.fixture
def audit(session: AsyncSession) -> AuditLog:
    """Audit writer bound to the per-test session + fixed secret."""
    return AuditLog(session, secret=_SECRET)


# ---------------------------------------------------------------------------
# Tests.
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_write_inserts_row(
    audit: AuditLog,
    session: AsyncSession,
) -> None:
    """``AuditLog.write`` inserts a row with a populated ``entry_hash``."""
    row = await audit.write(
        event="tick.start",
        inputs={"tick_no": 1},
        ref_ids={"session": "abc"},
    )
    await session.commit()
    assert row.id is not None
    assert isinstance(row.entry_hash, str)
    assert len(row.entry_hash) == 64
    assert row.prev_hash is None
    # Confirm the row is observable in a fresh SELECT.
    out = await session.execute(
        text("SELECT event, entry_hash FROM agent_audit_entries WHERE id = :i"),
        {"i": row.id},
    )
    fetched = out.one()
    assert fetched.event == "tick.start"
    assert fetched.entry_hash == row.entry_hash


@pytest.mark.asyncio
async def test_verify_chain_ok(
    audit: AuditLog,
    session: AsyncSession,
) -> None:
    """Three sequential writes produce a chain that verifies cleanly."""
    for i in range(3):
        await audit.write(
            event=f"evt.{i}",
            inputs={"i": i},
            outputs={"ok": True},
            ref_ids={"step": i},
        )
    await session.commit()
    result = await audit.verify_chain()
    assert result == VerificationResult(ok=True, broken_at=None)


@pytest.mark.asyncio
async def test_verify_chain_broken(
    audit: AuditLog,
    session: AsyncSession,
    engine: AsyncEngine,
) -> None:
    """Tampering the middle row's ``outputs_hash`` trips verification."""
    ids: list[int] = []
    for i in range(3):
        row = await audit.write(
            event=f"evt.{i}",
            inputs={"i": i},
            outputs={"ok": True},
        )
        ids.append(row.id or 0)
    await session.commit()

    # The append-only trigger blocks UPDATE in normal operation. For the
    # purposes of this test we drop it, mutate the middle row, then
    # restore so later tests see the original guarantees.
    mid = ids[1]
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "ALTER TABLE agent_audit_entries DISABLE TRIGGER "
                "trg_agent_audit_entries_no_update",
            ),
        )
        await conn.execute(
            text(
                "UPDATE agent_audit_entries SET outputs_hash = :h WHERE id = :i",
            ),
            {"h": "0" * 64, "i": mid},
        )
        await conn.execute(
            text(
                "ALTER TABLE agent_audit_entries ENABLE TRIGGER "
                "trg_agent_audit_entries_no_update",
            ),
        )

    result = await audit.verify_chain()
    assert result.ok is False
    assert result.broken_at == mid


@pytest.mark.asyncio
async def test_concurrent_writers_serialize(engine: AsyncEngine) -> None:
    """Two concurrent writers on distinct sessions do not fork the chain."""
    maker = async_sessionmaker(engine, expire_on_commit=False)

    async def _write(event: str) -> None:
        async with maker() as s:
            log = AuditLog(s, secret=_SECRET)
            await log.write(event=event, inputs={"e": event})
            await s.commit()

    # Both writes race each other; the advisory lock inside AuditLog.write
    # serialises them regardless of interleaving.
    await asyncio.gather(_write("a"), _write("b"))

    async with maker() as s:
        rows = (
            await s.execute(
                text(
                    "SELECT id, prev_hash, entry_hash FROM "
                    "agent_audit_entries ORDER BY id ASC",
                ),
            )
        ).all()
    assert len(rows) == 2
    assert rows[0].prev_hash is None
    assert rows[1].prev_hash == rows[0].entry_hash


@pytest.mark.asyncio
async def test_replay_yields_in_order(
    audit: AuditLog,
    session: AsyncSession,
) -> None:
    """``replay`` returns rows in strictly ascending id order."""
    for i in range(3):
        await audit.write(event=f"evt.{i}", inputs={"i": i})
    await session.commit()
    entries = await audit.replay(from_id=0)
    assert [e.event for e in entries] == ["evt.0", "evt.1", "evt.2"]
    ids = [e.id for e in entries]
    assert ids == sorted(ids)


def test_hmac_secret_from_env_missing_logs_warning(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Unset ``AGENT_AUDIT_HMAC_SECRET`` emits a warning and a default."""
    monkeypatch.delenv("AGENT_AUDIT_HMAC_SECRET", raising=False)
    with caplog.at_level(logging.WARNING, logger="core.agents.audit"):
        secret = hmac_secret_from_env()
    assert isinstance(secret, bytes)
    assert len(secret) > 0
    assert any("AGENT_AUDIT_HMAC_SECRET" in rec.getMessage() for rec in caplog.records)
