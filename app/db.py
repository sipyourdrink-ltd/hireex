"""Async database engine, session scope, and schema upgrade entry point.

The application never reads a DSN from the environment: callers configure this
module explicitly with a validated URL. Sessions obtained from
:func:`session_scope` commit when the block exits and roll back on any exception.
Setting :func:`set_current_user` on a transaction stamps the row-level security
context PostgreSQL policies read via ``app.current_user_id``.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from uuid import UUID

from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

_PACKAGE_ROOT = Path(__file__).resolve().parent
_CURRENT_USER_SETTING = "app.current_user_id"
_RUNTIME_ROLE_PATTERN = re.compile(r"[a-z_][a-z0-9_]{0,62}")


def _validated_runtime_role(runtime_role: str | None) -> str | None:
    if runtime_role is None:
        return None
    if not isinstance(runtime_role, str) or not _RUNTIME_ROLE_PATTERN.fullmatch(runtime_role):
        raise ValueError("runtime role must be a lowercase PostgreSQL identifier")
    return runtime_role


def _alembic_root() -> Path:
    for candidate in (_PACKAGE_ROOT, _PACKAGE_ROOT.parent):
        if (candidate / "alembic.ini").is_file() and (
            candidate / "migrations" / "env.py"
        ).is_file():
            return candidate
    raise RuntimeError("Alembic configuration is not installed")


class _RuntimeRoleSession(AsyncSession):
    """Session that re-adopts the validated runtime role after every boundary.

    ``SET LOCAL ROLE`` belongs to one transaction, so a caller-driven commit or
    rollback would otherwise return the next statement to the migration-owner
    connection identity. Re-applying the role immediately after each commit and
    rollback keeps later work unprivileged without changing the caller's normal
    commit/rollback semantics.
    """

    def __init__(
        self,
        *args: Any,
        runtime_role: str | None = None,
        runtime_user_id: UUID | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self._session_runtime_role = runtime_role
        self._session_runtime_user_id = runtime_user_id

    async def _apply_runtime_context(self) -> None:
        if self._session_runtime_role is not None:
            await self.execute(text(f"SET LOCAL ROLE {self._session_runtime_role}"))
        if self._session_runtime_user_id is not None:
            await set_current_user(self, self._session_runtime_user_id)

    async def commit(self) -> None:
        await super().commit()
        await self._apply_runtime_context()

    async def rollback(self) -> None:
        await super().rollback()
        await self._apply_runtime_context()


class Database:
    """An engine plus its session factory.

    ``runtime_role`` is the optional unprivileged application role every session
    adopts with ``SET LOCAL ROLE`` before any user or RLS work and again after
    every caller commit or rollback. ``None`` keeps the direct owner session used
    by tests and tooling.
    """

    def __init__(self, database_url: str, *, runtime_role: str | None = None) -> None:
        self._runtime_role = _validated_runtime_role(runtime_role)
        self._engine = create_async_engine(database_url, pool_pre_ping=True)
        self._sessionmaker = async_sessionmaker(
            self._engine,
            class_=_RuntimeRoleSession,
            expire_on_commit=False,
            runtime_role=self._runtime_role,
        )

    @property
    def engine(self) -> AsyncEngine:
        return self._engine

    @property
    def runtime_role(self) -> str | None:
        return self._runtime_role

    @asynccontextmanager
    async def session_scope(self, *, user_id: UUID | None = None) -> AsyncIterator[AsyncSession]:
        async with self._sessionmaker(runtime_user_id=user_id) as session:
            try:
                if self._runtime_role is not None:
                    # The role is validated to a lowercase identifier; SET LOCAL
                    # ROLE has no bind-parameter form and resets on commit/rollback.
                    await session.execute(text(f"SET LOCAL ROLE {self._runtime_role}"))
                if user_id is not None:
                    await set_current_user(session, user_id)
                yield session
                await session.commit()
            except BaseException:
                await session.rollback()
                raise

    async def close(self) -> None:
        await self._engine.dispose()


_database: Database | None = None


def configure_database(database_url: str, *, runtime_role: str | None = None) -> Database:
    """Install the process-wide database used by :func:`session_scope`."""

    global _database
    if _database is not None:
        raise RuntimeError("database is already configured; call close_database first")
    _database = Database(database_url, runtime_role=runtime_role)
    return _database


def configured_database() -> Database:
    if _database is None:
        raise RuntimeError("database is not configured; call configure_database first")
    return _database


@asynccontextmanager
async def session_scope(*, user_id: UUID | None = None) -> AsyncIterator[AsyncSession]:
    """Yield a session bound to the configured database."""

    async with configured_database().session_scope(user_id=user_id) as session:
        yield session


async def close_database() -> None:
    """Dispose the process-wide engine, if one was configured."""

    global _database
    current, _database = _database, None
    if current is not None:
        await current.close()


async def set_current_user(session: AsyncSession, user_id: UUID) -> None:
    """Stamp the transaction-local identity consumed by RLS policies."""

    await session.execute(
        text("SELECT set_config(:setting, :user_id, true)"),
        {"setting": _CURRENT_USER_SETTING, "user_id": str(user_id)},
    )


def _upgrade_to_head(database_url: str) -> None:
    root = _alembic_root()
    config = Config(str(root / "alembic.ini"))
    config.set_main_option("script_location", str(root / "migrations"))
    config.set_main_option("sqlalchemy.url", database_url.replace("%", "%%"))
    command.upgrade(config, "head")


async def upgrade_head(database_url: str) -> None:
    """Run every Alembic migration against ``database_url`` up to head."""

    await asyncio.to_thread(_upgrade_to_head, database_url)
