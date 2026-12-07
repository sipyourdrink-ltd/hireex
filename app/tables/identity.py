"""Identity tables shared by local and authenticated modes.

``users`` holds the single local owner (enforced by a partial unique index) and,
in authenticated deployments, every invited account. ``user_sessions`` holds
revocable sessions. Both tables enable and force row-level security; policies
read the transaction-local ``app.current_user_id`` setting. The local owner row
is readable so bootstrapping can find it without a prior identity.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, String, select, text
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from app.tables.base import Base


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        Index(
            "users_single_owner_key",
            "is_owner",
            unique=True,
            postgresql_where=text("is_owner"),
        ),
    )

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    is_owner: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


class UserSession(Base):
    __tablename__ = "user_sessions"
    __table_args__ = (Index("user_sessions_user_id_idx", "user_id"),)

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    user_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    token_hash: Mapped[str] = mapped_column(String(128), nullable=False, unique=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    def is_active(self, now: datetime | None = None) -> bool:
        moment = now if now is not None else datetime.now(UTC)
        return self.revoked_at is None and self.expires_at > moment


async def get_or_create_owner(session: AsyncSession) -> User:
    """Return the local owner, creating it transaction-safely if absent.

    ``ON CONFLICT DO NOTHING`` makes concurrent first requests converge on the
    row inserted by whichever transaction wins the partial unique index.
    """

    statement = (
        pg_insert(User)
        .values(is_owner=True)
        .on_conflict_do_nothing(index_elements=["is_owner"], index_where=text("is_owner"))
        .returning(User)
    )
    created: User | None = (await session.execute(statement)).scalar_one_or_none()
    if created is not None:
        return created
    existing: User = (await session.scalars(select(User).where(User.is_owner.is_(True)))).one()
    return existing


async def find_active_session_for_user(
    session: AsyncSession, token_hash: str, *, now: datetime | None = None
) -> UserSession | None:
    """Return a live session for an already authorized, RLS-stamped caller.

    The caller must have established ``app.current_user_id`` first; this helper
    is not a pre-authentication token resolver. Task 42 owns that deliberate path.
    """

    moment = now if now is not None else datetime.now(UTC)
    statement = select(UserSession).where(
        UserSession.token_hash == token_hash,
        UserSession.revoked_at.is_(None),
        UserSession.expires_at > moment,
    )
    found: UserSession | None = (await session.scalars(statement)).one_or_none()
    return found
