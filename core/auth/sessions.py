"""Read/write helpers for the ``user_sessions`` table (MT-21).

The shape of the table itself was minted by MT-02 (migration
``2026_04_25_0002_users_and_sessions``). MT-21 fills in the read/write
paths that were missing — without them, every issued JWT was valid
until ``exp`` (7 days) regardless of any logout, and a stolen cookie
could not be revoked.

Public surface (consumed by :mod:`api.deps.auth` and
:mod:`api.routes.auth`)::

    record_session(session, jwt_id, user_id, expires_at, ip, user_agent)
        Idempotent on ``jwt_id``. First sight inserts the row; later
        sights bump ``last_active_at = now()``. Never resurrects a
        revoked row — the ``revoked_at`` field is left untouched once
        set so a logged-out cookie cannot self-rehabilitate by being
        replayed.

    is_revoked(session, jwt_id) -> bool
        ``True`` when a row exists for ``jwt_id`` AND
        ``revoked_at IS NOT NULL``. Absence of a row means "never seen,
        cannot judge" → ``False`` so first-touch tokens still work
        (the calling auth dep will record them on the same request).

    revoke_session(session, jwt_id)
        Stamps ``revoked_at = now()`` for the row matching ``jwt_id``.
        No-op when the row is missing or already revoked.

    revoke_all_for_user(session, user_id) -> int
        Stamps ``revoked_at = now()`` on every non-revoked row for the
        user. Returns the number of rows updated so the admin route can
        report "N sessions terminated" to the operator. Idempotent —
        re-running marks nothing because every row is already revoked.

All four are async-only and operate on a caller-supplied
``AsyncSession``; the caller owns transaction lifecycle (commit /
rollback). This matches the rest of ``core/`` (see ``core/billing/caps``
for the same convention) and keeps the FastAPI dep slim.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select

from core.db.models import UserSession


async def record_session(
    session: AsyncSession,
    *,
    jwt_id: str,
    user_id: UUID,
    expires_at: datetime,
    ip: str | None = None,
    user_agent: str | None = None,
) -> UserSession:
    """Upsert a ``user_sessions`` row for the given JWT id.

    Args:
        session: Per-request ``AsyncSession``.
        jwt_id: The JWT ``jti`` claim — unique per issued token.
        user_id: Owner of the session.
        expires_at: Mirror of the JWT ``exp`` claim (timezone-aware).
        ip: Client IP captured from ``Request.client.host`` (best effort
            — proxies may strip it; a missing IP is recorded as ``NULL``
            rather than spoofed).
        user_agent: Raw ``User-Agent`` header, truncated upstream by
            FastAPI's parser; stored verbatim for forensics.

    Returns:
        The hydrated row — newly inserted on first sight, otherwise the
        existing row with ``last_active_at`` bumped to ``now()``.

    Notes:
        Idempotent on ``jwt_id``. Once revoked, the row is *not*
        resurrected: ``last_active_at`` is left frozen at the moment of
        revocation. ``ip`` / ``user_agent`` are only written on the
        first insert so a hijacker re-using the same JWT from a
        different IP cannot quietly overwrite the audit trail.
    """
    result = await session.execute(
        select(UserSession).where(UserSession.jwt_id == jwt_id),
    )
    row = result.scalar_one_or_none()
    now = datetime.now(UTC)
    if row is None:
        row = UserSession(
            jwt_id=jwt_id,
            user_id=user_id,
            expires_at=expires_at,
            last_active_at=now,
            ip=ip,
            user_agent=user_agent,
        )
        session.add(row)
        await session.flush()
        return row
    # Existing row — only bump activity if not already revoked. Audit
    # fields (ip / user_agent) stay pinned to the first observation so
    # forensic queries see the original client, not a replayed one.
    if row.revoked_at is None:
        row.last_active_at = now
        await session.flush()
    return row


async def is_revoked(session: AsyncSession, jwt_id: str) -> bool:
    """Return ``True`` iff a row exists for ``jwt_id`` and is revoked.

    Args:
        session: Per-request ``AsyncSession``.
        jwt_id: JWT ``jti`` claim to inspect.

    Returns:
        ``True`` only when a session row exists *and* its
        ``revoked_at`` is non-null. Absent rows return ``False`` so
        first-touch tokens are accepted by the auth dep (which records
        the row on the same request).
    """
    result = await session.execute(
        select(UserSession.revoked_at).where(UserSession.jwt_id == jwt_id),
    )
    revoked_at = result.scalar_one_or_none()
    return revoked_at is not None


async def revoke_session(session: AsyncSession, jwt_id: str) -> bool:
    """Mark the session row for ``jwt_id`` as revoked.

    Args:
        session: Per-request ``AsyncSession``.
        jwt_id: JWT ``jti`` claim to revoke.

    Returns:
        ``True`` if a row was updated, ``False`` when the row is missing
        or already revoked. The ``False`` case is not an error — logout
        is idempotent by contract.
    """
    now = datetime.now(UTC)
    result = await session.execute(
        update(UserSession)
        .where(UserSession.jwt_id == jwt_id)
        .where(UserSession.revoked_at.is_(None))
        .values(revoked_at=now),
    )
    await session.flush()
    return (result.rowcount or 0) > 0


async def revoke_all_for_user(session: AsyncSession, user_id: UUID) -> int:
    """Revoke every non-revoked session row for ``user_id``.

    Args:
        session: Per-request ``AsyncSession``.
        user_id: Target user — typically pulled from ``User.id`` after
            an admin lookup.

    Returns:
        Count of rows actually transitioned from "active" to "revoked".
        Re-running on the same user returns ``0`` because every row is
        already terminated. The admin UI surfaces this number as the
        "N sessions terminated" toast.
    """
    now = datetime.now(UTC)
    result = await session.execute(
        update(UserSession)
        .where(UserSession.user_id == user_id)
        .where(UserSession.revoked_at.is_(None))
        .values(revoked_at=now),
    )
    await session.flush()
    return result.rowcount or 0
