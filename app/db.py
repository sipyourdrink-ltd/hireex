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
    """Single-transaction session owned by ``session_scope``.

    The scope opens the transaction, applies the runtime role and latest user
    identity, and commits or rolls back through explicit scope methods. A caller
    must not commit, roll back, or start a nested transaction inside the scope;
    those attempts raise before any SQL or flush, so pending ORM writes cannot
    escape as the migration owner. Open a new ``session_scope`` for a new batch.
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
        self._scope_active = False
        self._scope_closed = False

    def enter_scope(self) -> None:
        self._scope_active = True
        self._scope_closed = False

    def exit_scope(self) -> None:
        self._scope_active = False

    async def start_runtime_context(self) -> None:
        if self._session_runtime_role is not None:
            await super().execute(
                text(f"SET LOCAL ROLE {self._session_runtime_role}")
            )
        if self._session_runtime_user_id is not None:
            await set_current_user(self, self._session_runtime_user_id)

    async def _commit_scope(self) -> None:
        if self._scope_closed:
            return
        try:
            await super().commit()
        finally:
            self._scope_closed = True

    async def _rollback_scope(self) -> None:
        if self._scope_closed:
            return
        try:
            await super().rollback()
        finally:
            self._scope_closed = True

    def _reject_caller_boundary(self) -> None:
        raise RuntimeError(
            "session_scope owns the transaction; open a new session_scope "
            "for a new transaction"
        )

    def _reject_closed_scope(self) -> None:
        if self._scope_closed:
            raise RuntimeError("scope is closed; open a new session_scope")

    async def execute(self, *args: Any, **kwargs: Any) -> Any:
        self._reject_closed_scope()
        return await super().execute(*args, **kwargs)

    async def scalar(self, *args: Any, **kwargs: Any) -> Any:
        self._reject_closed_scope()
        return await super().scalar(*args, **kwargs)

    async def get(self, *args: Any, **kwargs: Any) -> Any:
        self._reject_closed_scope()
        return await super().get(*args, **kwargs)

    async def flush(self, objects: Any = None) -> None:
        self._reject_closed_scope()
        await super().flush(objects)

    async def connection(self, *args: Any, **kwargs: Any) -> Any:
        self._reject_closed_scope()
        return await super().connection(*args, **kwargs)

    async def stream(self, *args: Any, **kwargs: Any) -> Any:
        self._reject_closed_scope()
        return await super().stream(*args, **kwargs)

    async def refresh(self, *args: Any, **kwargs: Any) -> None:
        self._reject_closed_scope()
        await super().refresh(*args, **kwargs)

    async def merge(self, *args: Any, **kwargs: Any) -> Any:
        self._reject_closed_scope()
        return await super().merge(*args, **kwargs)

    async def delete(self, *args: Any, **kwargs: Any) -> None:
        self._reject_closed_scope()
        await super().delete(*args, **kwargs)

    def begin(self) -> Any:
        self._reject_closed_scope()
        if self._scope_active:
            self._reject_caller_boundary()
        return super().begin()

    def begin_nested(self) -> Any:
        self._reject_closed_scope()
        if self._scope_active:
            self._reject_caller_boundary()
        return super().begin_nested()

    async def commit(self) -> None:
        self._reject_closed_scope()
        if self._scope_active:
            self._reject_caller_boundary()
        await super().commit()

    async def rollback(self) -> None:
        self._reject_closed_scope()
        if self._scope_active:
            self._reject_caller_boundary()
        await super().rollback()


class Database:
    """An engine plus its session factory.

    ``session_scope`` is exactly one transaction: it applies ``runtime_role`` and
    the latest user identity once, then owns the only commit or rollback. Caller
    commit, rollback, or nested transaction attempts inside the scope are
    rejected before SQL. ``runtime_role=None`` keeps the direct owner session used
    by tests and tooling.
    """

    def __init__(self, database_url: str, *, runtime_role: str | None = None) -> None:
        self._runtime_role = _validated_runtime_role(runtime_role)
        # Statement parameters carry addresses and CV text; keep them out of
        # error messages and therefore out of logs.
        self._engine = create_async_engine(
            database_url, pool_pre_ping=True, hide_parameters=True
        )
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
            if not isinstance(session, _RuntimeRoleSession):
                raise RuntimeError("runtime session factory returned an unexpected type")
            session.enter_scope()
            try:
                await session.start_runtime_context()
                yield session
            except BaseException:
                await session._rollback_scope()
                raise
            else:
                await session._commit_scope()
            finally:
                session.exit_scope()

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
    """Yield exactly one database transaction; open a new scope for the next batch."""

    async with configured_database().session_scope(user_id=user_id) as session:
        yield session


async def close_database() -> None:
    """Dispose the process-wide engine, if one was configured."""

    global _database
    current, _database = _database, None
    if current is not None:
        await current.close()


async def set_current_user(session: AsyncSession, user_id: UUID) -> None:
    """Stamp the transaction-local RLS identity and remember the latest value.

    Callers must stamp the identity before any user-scoped read or write; the
    scope only pre-stamps it when ``session_scope(user_id=...)`` is used.
    """

    if isinstance(session, _RuntimeRoleSession):
        session._session_runtime_user_id = user_id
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
