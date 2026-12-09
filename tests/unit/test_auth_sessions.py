"""Unit tests for ``core.auth.sessions`` (MT-21).

The four helpers (``record_session``, ``is_revoked``, ``revoke_session``,
``revoke_all_for_user``) are exercised against an in-memory SQLite
database — fast, dependency-free, and identical SQLModel semantics to
the Postgres production target. The ``user_sessions`` row shape relies
only on standard column types here (UUID is bound via SQLModel's
default) so the dialect difference does not matter for these tests.

Each test creates its own engine + schema to keep cases independent;
the suite runs in well under a second.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker
from sqlmodel import SQLModel, select

# Importing the module pulls in the User / UserSession SQLModel tables
# so ``SQLModel.metadata.create_all`` can mint the schema below.
from core.auth import sessions as session_helpers
from core.db.models import UserSession
from tests import _sqlite_pg_types  # noqa: F401  (SQLite DDL for PG types)


@pytest_asyncio.fixture
async def db() -> AsyncIterator[AsyncSession]:
    """Yield an ``AsyncSession`` against a fresh in-memory SQLite DB.

    Only ``user_sessions`` is created — the parent ``users`` table uses
    Postgres-specific types (``CITEXT``) that SQLite cannot compile.
    SQLite leaves FK constraints unenforced unless explicitly toggled,
    so the missing parent row is harmless for these focused unit tests.
    """
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        future=True,
    )
    async with engine.begin() as conn:
        await conn.run_sync(
            lambda sync_conn: SQLModel.metadata.create_all(
                sync_conn,
                tables=[UserSession.__table__],
                checkfirst=True,
            ),
        )
    factory = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        yield session
    await engine.dispose()


def _user_id() -> UUID:
    """Return a fresh UUID for a synthetic owner — no DB row needed.

    UserSession's FK has ``ondelete="CASCADE"`` but SQLite does not
    enforce FKs unless explicitly enabled, so we can skip seeding the
    parent ``users`` row in these focused unit tests.
    """
    return uuid4()


async def test_record_session_inserts_row_on_first_sight(
    db: AsyncSession,
) -> None:
    user_id = _user_id()
    expires = datetime.now(UTC) + timedelta(hours=1)
    row = await session_helpers.record_session(
        db,
        jwt_id="jti-1",
        user_id=user_id,
        expires_at=expires,
        ip="192.0.2.1",
        user_agent="curl/8.0",
    )
    assert row.id is not None
    assert row.jwt_id == "jti-1"
    assert row.user_id == user_id
    assert row.ip == "192.0.2.1"
    assert row.user_agent == "curl/8.0"
    assert row.revoked_at is None
    # And it round-trips via SELECT.
    result = await db.execute(
        select(UserSession).where(UserSession.jwt_id == "jti-1"),
    )
    fetched = result.scalar_one()
    assert fetched.id == row.id


async def test_record_session_is_idempotent_on_jwt_id(
    db: AsyncSession,
) -> None:
    user_id = _user_id()
    expires = datetime.now(UTC) + timedelta(hours=1)
    first = await session_helpers.record_session(
        db,
        jwt_id="jti-2",
        user_id=user_id,
        expires_at=expires,
        ip="10.0.0.1",
        user_agent="ua-first",
    )
    initial_active = first.last_active_at
    # Second call with the same jti → same row, no duplicate insert.
    # Audit fields (ip / ua) are pinned to the first observation; only
    # ``last_active_at`` may bump.
    second = await session_helpers.record_session(
        db,
        jwt_id="jti-2",
        user_id=user_id,
        expires_at=expires,
        ip="10.0.0.99",
        user_agent="ua-impostor",
    )
    assert second.id == first.id
    assert second.ip == "10.0.0.1", "ip must NOT be overwritten on re-touch"
    assert second.user_agent == "ua-first"
    assert second.last_active_at >= initial_active
    # And the table really has only one row.
    rows = (await db.execute(select(UserSession))).scalars().all()
    assert len(rows) == 1


async def test_record_session_does_not_resurrect_revoked_row(
    db: AsyncSession,
) -> None:
    user_id = _user_id()
    expires = datetime.now(UTC) + timedelta(hours=1)
    await session_helpers.record_session(
        db,
        jwt_id="jti-zombie",
        user_id=user_id,
        expires_at=expires,
    )
    assert await session_helpers.revoke_session(db, "jti-zombie") is True
    # Re-record on a revoked jti — must NOT clear ``revoked_at``.
    row = await session_helpers.record_session(
        db,
        jwt_id="jti-zombie",
        user_id=user_id,
        expires_at=expires,
    )
    assert row.revoked_at is not None
    assert await session_helpers.is_revoked(db, "jti-zombie") is True


async def test_is_revoked_false_for_unknown_jti(db: AsyncSession) -> None:
    assert await session_helpers.is_revoked(db, "never-issued") is False


async def test_is_revoked_false_for_active_then_true_after_revoke(
    db: AsyncSession,
) -> None:
    user_id = _user_id()
    await session_helpers.record_session(
        db,
        jwt_id="jti-3",
        user_id=user_id,
        expires_at=datetime.now(UTC) + timedelta(hours=1),
    )
    assert await session_helpers.is_revoked(db, "jti-3") is False
    assert await session_helpers.revoke_session(db, "jti-3") is True
    assert await session_helpers.is_revoked(db, "jti-3") is True


async def test_revoke_session_returns_false_on_unknown_jti(
    db: AsyncSession,
) -> None:
    assert await session_helpers.revoke_session(db, "ghost") is False


async def test_revoke_session_returns_false_when_already_revoked(
    db: AsyncSession,
) -> None:
    user_id = _user_id()
    await session_helpers.record_session(
        db,
        jwt_id="jti-4",
        user_id=user_id,
        expires_at=datetime.now(UTC) + timedelta(hours=1),
    )
    assert await session_helpers.revoke_session(db, "jti-4") is True
    # Second call → no row transitioned, returns False.
    assert await session_helpers.revoke_session(db, "jti-4") is False


async def test_revoke_session_only_targets_matching_jti(
    db: AsyncSession,
) -> None:
    """A user with two sessions: revoking one leaves the other active."""
    user_id = _user_id()
    expires = datetime.now(UTC) + timedelta(hours=1)
    await session_helpers.record_session(
        db,
        jwt_id="jti-A",
        user_id=user_id,
        expires_at=expires,
    )
    await session_helpers.record_session(
        db,
        jwt_id="jti-B",
        user_id=user_id,
        expires_at=expires,
    )
    assert await session_helpers.revoke_session(db, "jti-A") is True
    assert await session_helpers.is_revoked(db, "jti-A") is True
    assert await session_helpers.is_revoked(db, "jti-B") is False


async def test_revoke_all_for_user_marks_only_active_rows(
    db: AsyncSession,
) -> None:
    target = _user_id()
    other = _user_id()
    expires = datetime.now(UTC) + timedelta(hours=1)
    await session_helpers.record_session(
        db,
        jwt_id="t-1",
        user_id=target,
        expires_at=expires,
    )
    await session_helpers.record_session(
        db,
        jwt_id="t-2",
        user_id=target,
        expires_at=expires,
    )
    # One pre-revoked row for target — must NOT be re-counted.
    await session_helpers.record_session(
        db,
        jwt_id="t-3",
        user_id=target,
        expires_at=expires,
    )
    await session_helpers.revoke_session(db, "t-3")
    # And one row for a different user — must NOT be touched.
    await session_helpers.record_session(
        db,
        jwt_id="o-1",
        user_id=other,
        expires_at=expires,
    )
    count = await session_helpers.revoke_all_for_user(db, target)
    assert count == 2
    assert await session_helpers.is_revoked(db, "t-1") is True
    assert await session_helpers.is_revoked(db, "t-2") is True
    assert await session_helpers.is_revoked(db, "t-3") is True  # was already
    assert await session_helpers.is_revoked(db, "o-1") is False
    # Re-running is idempotent — nothing flips a second time.
    assert await session_helpers.revoke_all_for_user(db, target) == 0


@pytest.mark.parametrize(
    ("ip", "ua"),
    [(None, None), ("203.0.113.7", "ua-x")],
)
async def test_record_session_accepts_optional_audit_fields(
    db: AsyncSession,
    ip: str | None,
    ua: str | None,
) -> None:
    user_id = _user_id()
    row = await session_helpers.record_session(
        db,
        jwt_id=f"jti-{ip}-{ua}",
        user_id=user_id,
        expires_at=datetime.now(UTC) + timedelta(hours=1),
        ip=ip,
        user_agent=ua,
    )
    assert row.ip == ip
    assert row.user_agent == ua
