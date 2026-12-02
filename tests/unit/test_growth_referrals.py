"""MT-927 — referral program: issue + redeem coverage.

Sqlite-shaped fixture mirrors the prod ``users`` + ``referrals`` +
``app_settings`` columns the module touches. The feature flag is
flipped on by every test that exercises a redemption — read-only
``get_or_issue_code`` / ``count_qualified`` are flag-independent.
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

from core.growth import referrals


@pytest.fixture
async def session() -> AsyncIterator[AsyncSession]:
    """Sqlite skeleton with the referrals + users + app_settings columns."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "CREATE TABLE users ("
                " id TEXT PRIMARY KEY,"
                " email TEXT NOT NULL,"
                " referral_code TEXT,"
                " plan TEXT NOT NULL DEFAULT 'free'"
                ")",
            ),
        )
        await conn.execute(
            text(
                "CREATE TABLE referrals ("
                " id INTEGER PRIMARY KEY AUTOINCREMENT,"
                " inviter_id TEXT NOT NULL,"
                " invitee_id TEXT,"
                " invite_code TEXT NOT NULL,"
                " status TEXT NOT NULL DEFAULT 'pending',"
                " created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,"
                " qualified_at TIMESTAMP,"
                " rewarded_at TIMESTAMP,"
                " UNIQUE (invitee_id)"
                ")",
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


async def _seed_user(session: AsyncSession, email: str) -> str:
    """Insert a fresh user row, return its UUID-string id."""
    uid = str(uuid4())
    await session.execute(
        text("INSERT INTO users (id, email) VALUES (:i, :e)").bindparams(
            i=uid,
            e=email,
        ),
    )
    return uid


async def _flag_on(session: AsyncSession) -> None:
    """Force the referrals feature flag on for this session.

    The sqlite shape has no JSONB type — set_feature_enabled binds the
    JSON literal directly to a TEXT column, which sqlite treats as the
    raw string ``"true"``. Equivalent to a Postgres jsonb scalar for
    the purposes of ``is_feature_enabled``'s json.loads round-trip.
    """
    await session.execute(
        text(
            "INSERT INTO app_settings (key, value) "
            "VALUES (:k, :v) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        ).bindparams(k="referrals_enabled", v=json.dumps(True)),
    )


@pytest.mark.asyncio
async def test_get_or_issue_code_mints_on_first_call(
    session: AsyncSession,
) -> None:
    """A fresh user gets a 8-char slug minted on the first GET."""
    uid = await _seed_user(session, "alex@example.com")
    code = await referrals.get_or_issue_code(session, uid)  # type: ignore[arg-type]
    assert len(code) == 8
    # Idempotent — re-call returns the same slug.
    again = await referrals.get_or_issue_code(session, uid)  # type: ignore[arg-type]
    assert again == code


@pytest.mark.asyncio
async def test_record_referral_blocked_when_flag_off(
    session: AsyncSession,
) -> None:
    """Feature flag off → no row landed even with a valid code."""
    inviter = await _seed_user(session, "a@x.com")
    invitee = await _seed_user(session, "b@x.com")
    code = await referrals.get_or_issue_code(session, inviter)  # type: ignore[arg-type]

    landed = await referrals.record_referral(
        session,
        invite_code=code,
        invitee_id=invitee,  # type: ignore[arg-type]
    )
    assert landed is False


@pytest.mark.asyncio
async def test_record_referral_inserts_pending_row(
    session: AsyncSession,
) -> None:
    """Happy-path: known code, distinct invitee → ``pending`` row."""
    await _flag_on(session)
    inviter = await _seed_user(session, "a@x.com")
    invitee = await _seed_user(session, "b@x.com")
    code = await referrals.get_or_issue_code(session, inviter)  # type: ignore[arg-type]

    landed = await referrals.record_referral(
        session,
        invite_code=code,
        invitee_id=invitee,  # type: ignore[arg-type]
    )
    assert landed is True
    row = await session.execute(
        text(
            "SELECT inviter_id, invitee_id, status FROM referrals "
            "WHERE invitee_id = :u",
        ).bindparams(u=invitee),
    )
    record = row.first()
    assert record is not None
    assert record[0] == inviter
    assert record[2] == "pending"


@pytest.mark.asyncio
async def test_self_referral_blocked(session: AsyncSession) -> None:
    """An invitee cannot redeem their own code."""
    await _flag_on(session)
    uid = await _seed_user(session, "self@x.com")
    code = await referrals.get_or_issue_code(session, uid)  # type: ignore[arg-type]
    landed = await referrals.record_referral(
        session,
        invite_code=code,
        invitee_id=uid,  # type: ignore[arg-type]
    )
    assert landed is False


@pytest.mark.asyncio
async def test_mark_qualified_flips_status(session: AsyncSession) -> None:
    """``mark_qualified`` lifts a pending row to qualified once."""
    await _flag_on(session)
    inviter = await _seed_user(session, "a@x.com")
    invitee = await _seed_user(session, "b@x.com")
    code = await referrals.get_or_issue_code(session, inviter)  # type: ignore[arg-type]
    await referrals.record_referral(
        session,
        invite_code=code,
        invitee_id=invitee,  # type: ignore[arg-type]
    )
    flipped = await referrals.mark_qualified(session, invitee)  # type: ignore[arg-type]
    assert flipped is True
    # Idempotent — second call is a no-op (no ``pending`` rows left).
    again = await referrals.mark_qualified(session, invitee)  # type: ignore[arg-type]
    assert again is False
    count = await referrals.count_qualified(session, inviter)  # type: ignore[arg-type]
    assert count == 1
