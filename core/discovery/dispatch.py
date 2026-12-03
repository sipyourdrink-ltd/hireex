"""Dispatch bridge connecting ``POST /triage/refresh`` and discovery runs."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from core.db.engine import get_session
from core.db.rls import clear_session_user, set_session_user
from core.discovery.models import TriggerKind
from core.discovery.service import enqueue_attempt


class DiscoveryQueueError(RuntimeError):
    """Raised when a discovery attempt request cannot be queued."""


@dataclass(frozen=True, slots=True)
class AttemptEnqueueRequest:
    """Normalized parameters for queueing a discovery attempt."""

    user_id: UUID
    trigger_kind: TriggerKind
    job_name: str


@dataclass(frozen=True, slots=True)
class AttemptDispatchReceipt:
    """Outcome of queueing a single discovery attempt."""

    attempt_id: UUID
    created: bool

    def as_run_id(self) -> str:
        """Format the queued attempt identifier for API callers."""
        return str(self.attempt_id)


def _build_enqueue_request(
    job_name: str,
    user_id: UUID | str,
    args: dict[str, Any] | None,
) -> AttemptEnqueueRequest:
    """Validate inputs and assemble an :class:`AttemptEnqueueRequest`."""
    _ = args
    try:
        parsed_uid = user_id if isinstance(user_id, UUID) else UUID(str(user_id))
    except (TypeError, ValueError) as exc:
        raise DiscoveryQueueError(f"Invalid user identifier: {user_id!r}") from exc
    return AttemptEnqueueRequest(
        user_id=parsed_uid,
        trigger_kind=TriggerKind.TRIAGE_REFRESH,
        job_name=job_name,
    )


@asynccontextmanager
async def _session_scope(
    session: AsyncSession | None,
    user_id: UUID,
) -> AsyncIterator[AsyncSession]:
    """Yield a caller-supplied session or a fresh RLS-scoped runtime session."""
    if session is not None:
        yield session
        return

    async with get_session() as managed_session:
        # A fresh runtime session has no RLS context; the discovery
        # tables force RLS, so stamp the caller before writing and
        # clear it before the connection returns to the pool.
        bind = managed_session.get_bind()
        stamp_rls = getattr(getattr(bind, "dialect", None), "name", "") == "postgresql"
        if stamp_rls:
            await set_session_user(managed_session, user_id)
        try:
            yield managed_session
        finally:
            if stamp_rls:
                await clear_session_user(managed_session)


async def _commit_enqueue(
    db_session: AsyncSession,
    request: AttemptEnqueueRequest,
) -> AttemptDispatchReceipt:
    """Persist and commit one discovery attempt, returning its receipt."""
    attempt, created = await enqueue_attempt(
        db_session,
        request.user_id,
        trigger_kind=request.trigger_kind,
    )
    await db_session.commit()
    return AttemptDispatchReceipt(attempt_id=attempt.id, created=created)


async def dispatch_async(
    job_name: str,
    user_id: UUID | str,
    args: dict[str, Any] | None = None,
    *,
    session: AsyncSession | None = None,
) -> str:
    """Enqueue a per-user discovery attempt and return its attempt ID string."""
    request = _build_enqueue_request(job_name, user_id, args)
    try:
        async with _session_scope(session, request.user_id) as db_session:
            receipt = await _commit_enqueue(db_session, request)
    except DiscoveryQueueError:
        raise
    except Exception as exc:
        raise DiscoveryQueueError(
            f"Could not queue discovery attempt for {request.job_name}: {exc}"
        ) from exc
    return receipt.as_run_id()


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
    raise DiscoveryQueueError(
        "dispatch() cannot run inside an active event loop; await dispatch_async() instead"
    )


__all__ = [
    "AttemptDispatchReceipt",
    "AttemptEnqueueRequest",
    "DiscoveryQueueError",
    "dispatch",
    "dispatch_async",
]
