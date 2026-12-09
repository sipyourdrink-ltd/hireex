"""MT-903: revoke→reapprove invitation race must not silently re-grant.

Repro: Admin A approves a pending row, Admin B revokes it, Admin A's
stale UI re-clicks Approve. Pre-MT-903 ``approve_one`` would re-INSERT
``approved_invitations`` for the revoked row, undoing the revoke.
Post-MT-903: the idempotency branch requires ``status='approved'``.
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from core.admin.invitations import InvitationService

_CAST_UUID_RE = re.compile(r"CAST\(\s*(:\w+|\?)\s+AS\s+uuid\s*\)", re.IGNORECASE)


def _strip_uuid_casts(
    _conn: Any, _cur: Any, statement: str, parameters: Any,
    _ctx: Any, _many: bool,
) -> tuple[str, Any]:
    """Drop ``CAST(:x AS uuid)`` so binds match sqlite's TEXT id columns."""
    return (_CAST_UUID_RE.sub(r"\1", statement), parameters)


@pytest.fixture
async def session() -> AsyncIterator[AsyncSession]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    event.listen(
        engine.sync_engine, "connect",
        lambda c, _: c.create_function(
            "now", 0,
            lambda: datetime.now(UTC).isoformat(timespec="seconds"),
        ),
    )
    event.listen(
        engine.sync_engine, "before_cursor_execute",
        _strip_uuid_casts, retval=True,
    )
    async with engine.begin() as conn:
        await conn.execute(text(
            "CREATE TABLE pending_invitations (id TEXT PRIMARY KEY,"
            " email TEXT NOT NULL,"
            " status TEXT NOT NULL DEFAULT 'pending',"
            " requested_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,"
            " approved_at TIMESTAMP, approved_by TEXT,"
            " rejected_at TIMESTAMP, rejected_reason TEXT,"
            " referer TEXT, ip TEXT, user_agent TEXT, note TEXT,"
            " preferred_locale TEXT)",
        ))
        await conn.execute(text(
            "CREATE TABLE approved_invitations (email TEXT PRIMARY KEY,"
            " approved_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,"
            " approved_by TEXT)",
        ))
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as s:
        yield s
    await engine.dispose()


async def _seed(s: AsyncSession, email: str) -> str:
    rid = str(uuid4())
    await s.execute(
        text(
            "INSERT INTO pending_invitations (id, email, status)"
            " VALUES (:id, :em, 'pending')",
        ),
        {"id": rid, "em": email},
    )
    await s.commit()
    return rid


async def _approved_count(s: AsyncSession, email: str) -> int:
    return int(
        (
            await s.execute(
                text(
                    "SELECT COUNT(*) FROM approved_invitations WHERE email = :e",
                ),
                {"e": email},
            )
        ).scalar_one(),
    )


async def _row_status(s: AsyncSession, rid: str) -> str | None:
    row = (
        await s.execute(
            text("SELECT status FROM pending_invitations WHERE id = :id"),
            {"id": rid},
        )
    ).first()
    return None if row is None else str(row[0])


async def test_approve_revoke_then_reapprove_does_not_regrant(
    session: AsyncSession,
) -> None:
    """The repro from the ticket: revoke then re-approve → no gate row."""
    actor = str(uuid4())
    rid = await _seed(session, "victim@example.com")

    e = await InvitationService.approve_one(
        session, invitation_id=rid, actor_user_id=actor,
    )
    assert e == "victim@example.com"
    assert await _approved_count(session, "victim@example.com") == 1

    revoked = await InvitationService.revoke_one(
        session, invitation_id=rid, actor_user_id=actor,
    )
    assert revoked == "victim@example.com"
    assert await _approved_count(session, "victim@example.com") == 0
    assert await _row_status(session, rid) == "revoked"

    # The race: Admin A's stale UI re-clicks Approve — must NOT re-arm.
    result = await InvitationService.approve_one(
        session, invitation_id=rid, actor_user_id=actor,
    )
    assert result is None
    assert await _approved_count(session, "victim@example.com") == 0
    assert await _row_status(session, rid) == "revoked"


async def test_re_approve_already_approved_still_idempotent(
    session: AsyncSession,
) -> None:
    """Legitimate idempotency: already-approved → re-fire is fine."""
    actor = str(uuid4())
    rid = await _seed(session, "ok@example.com")
    e1 = await InvitationService.approve_one(
        session, invitation_id=rid, actor_user_id=actor,
    )
    e2 = await InvitationService.approve_one(
        session, invitation_id=rid, actor_user_id=actor,
    )
    assert e1 == e2 == "ok@example.com"
    assert await _approved_count(session, "ok@example.com") == 1


@pytest.mark.parametrize(
    ("seed_action", "email"),
    [
        ("reject", "spammer@example.com"),
        ("spam", "junk@example.com"),
    ],
)
async def test_non_pending_row_cannot_be_silently_approved(
    session: AsyncSession, seed_action: str, email: str,
) -> None:
    """Rejected / spam rows cannot be silently approved via the timeline."""
    actor = str(uuid4())
    rid = await _seed(session, email)
    if seed_action == "reject":
        assert await InvitationService.reject_one(
            session, invitation_id=rid, reason="spam-ish", actor_user_id=actor,
        ) is not None
    else:
        assert await InvitationService.mark_spam(
            session, invitation_id=rid, actor_user_id=actor,
        ) == email
    assert await InvitationService.approve_one(
        session, invitation_id=rid, actor_user_id=actor,
    ) is None
    assert await _approved_count(session, email) == 0


async def test_approve_unknown_id_returns_none(session: AsyncSession) -> None:
    """A vanished row (hard-deleted) returns None instead of crashing."""
    assert await InvitationService.approve_one(
        session, invitation_id=str(uuid4()), actor_user_id=str(uuid4()),
    ) is None
