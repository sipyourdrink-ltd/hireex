"""Dispatch bridge connecting ``POST /triage/refresh`` and discovery runs."""

from __future__ import annotations

import asyncio
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from core.db.engine import get_session
from core.db.rls import clear_session_user, set_session_user
from core.discovery.models import TriggerKind
from core.discovery.service import enqueue_attempt


class DispatchError(RuntimeError):
    """Raised when a discovery attempt cannot be enqueued."""


async def dispatch_async(
    job_name: str,
    user_id: UUID | str,
    args: dict[str, Any] | None = None,
    *,
    session: AsyncSession | None = None,
) -> str:
    """Enqueue a per-user discovery attempt and return its attempt ID string."""
    del job_name, args
    uid = user_id if isinstance(user_id, UUID) else UUID(str(user_id))
    try:
        if session is not None:
            attempt, _created = await enqueue_attempt(
                session,
                uid,
                trigger_kind=TriggerKind.TRIAGE_REFRESH,
            )
            await session.commit()
            return str(attempt.id)

        async with get_session() as db_session:
            # A fresh runtime session has no RLS context; the discovery
            # tables force RLS, so stamp the caller before writing and
            # clear it before the connection returns to the pool.
            stamp_rls = db_session.get_bind().dialect.name == "postgresql"
            if stamp_rls:
                await set_session_user(db_session, uid)
            try:
                attempt, _created = await enqueue_attempt(
                    db_session,
                    uid,
                    trigger_kind=TriggerKind.TRIAGE_REFRESH,
                )
                await db_session.commit()
                return str(attempt.id)
            finally:
                if stamp_rls:
                    await clear_session_user(db_session)
    except Exception as exc:
        raise DispatchError(f"Failed to enqueue discovery attempt: {exc}") from exc


def dispatch(
    job_name: str,
    user_id: UUID | str,
    args: dict[str, Any] | None = None,
) -> str:
    """Synchronous entry point for callers using ``asyncio.to_thread``."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(dispatch_async(job_name, user_id, args))
    raise DispatchError(
        "dispatch() called from an active event loop; await dispatch_async() instead"
    )
