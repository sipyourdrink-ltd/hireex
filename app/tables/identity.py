"""Identity tables shared by local and authenticated modes.

``users`` holds the single local owner (enforced by a partial unique index) and,
in authenticated deployments, every invited account. ``user_sessions`` holds
revocable sessions; ``invitations`` and ``user_login_tokens`` are single-use
tokens consumed before any identity exists; ``audit_events`` is the append-only
administrative trail.

Every table enables and forces row-level security. Policies read the
transaction-local ``app.current_user_id`` / ``app.current_user_role`` settings
and, for the anonymous pre-authentication paths, the narrow
``app.auth_lookup_token`` setting that matches exactly one presented token hash.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    select,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from app.tables.base import Base

USER_ROLES = ("admin", "member")
USER_STATUSES = ("active", "deactivated")


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        Index(
            "users_single_owner_key",
            "is_owner",
            unique=True,
            postgresql_where=text("is_owner"),
        ),
        Index(
            "users_email_key",
            text("lower(email)"),
            unique=True,
            postgresql_where=text("email IS NOT NULL"),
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
    email: Mapped[str | None] = mapped_column(Text)
    role: Mapped[str] = mapped_column(
        String(16), nullable=False, default="member", server_default=text("'member'")
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="active", server_default=text("'active'")
    )
    deactivated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    demo_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )

    @property
    def is_admin(self) -> bool:
        return self.is_owner or self.role == "admin"

    @property
    def effective_role(self) -> str:
        return "owner" if self.is_owner else self.role

    def is_active(self, now: datetime | None = None) -> bool:
        moment = now if now is not None else datetime.now(UTC)
        return (
            self.status == "active"
            and self.deleted_at is None
            and (self.demo_expires_at is None or self.demo_expires_at > moment)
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
    csrf_hash: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    def is_active(self, now: datetime | None = None) -> bool:
        moment = now if now is not None else datetime.now(UTC)
        return self.revoked_at is None and self.expires_at > moment


class Invitation(Base):
    __tablename__ = "invitations"
    __table_args__ = (Index("invitations_email_idx", text("lower(email)")),)

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    email: Mapped[str] = mapped_column(Text, nullable=False)
    role: Mapped[str] = mapped_column(
        String(16), nullable=False, default="member", server_default=text("'member'")
    )
    token_hash: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    created_by: Mapped[UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    accepted_user_id: Mapped[UUID | None] = mapped_column(
        PGUUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class UserLoginToken(Base):
    __tablename__ = "user_login_tokens"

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
    token_hash: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AuditEvent(Base):
    __tablename__ = "audit_events"
    __table_args__ = (Index("audit_events_created_idx", "created_at"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    actor_user_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True))
    action: Mapped[str] = mapped_column(Text, nullable=False)
    target_user_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True))
    detail: Mapped[dict[str, object]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


async def get_or_create_owner(session: AsyncSession) -> User:
    """Return the local owner, creating it transaction-safely if absent.

    ``ON CONFLICT DO NOTHING`` makes concurrent first requests converge on the
    row inserted by whichever transaction wins the partial unique index.
    """

    statement = (
        pg_insert(User)
        .values(is_owner=True, role="member")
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

    The caller must have established ``app.current_user_id`` first; the
    pre-authentication resolver in :mod:`app.auth` owns the narrow token-scoped
    lookup instead.
    """

    moment = now if now is not None else datetime.now(UTC)
    statement = select(UserSession).where(
        UserSession.token_hash == token_hash,
        UserSession.revoked_at.is_(None),
        UserSession.expires_at > moment,
    )
    found: UserSession | None = (await session.scalars(statement)).one_or_none()
    return found
