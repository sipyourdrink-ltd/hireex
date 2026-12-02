"""Execution engine for a single discovery attempt.

Uses the kept source adapters (``core.sources``) and ingest pipeline
(``flows.ingest``) while enforcing user-configured bounds (wall time, network
requests, model tokens) and responsive user/admin cancellation.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from datetime import UTC, datetime
import logging
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from core.discovery.limits import (
    AttemptLimitExceededError,
    AttemptLimits,
    LimitTracker,
    StopRequestedError,
)
from core.discovery.models import AttemptPhase, DiscoveryAttempt, EventLevel
from core.discovery.service import (
    append_event,
    register_active_stop_signal,
    unregister_active_stop_signal,
)

logger = logging.getLogger(__name__)

SessionFactory = Callable[[], AbstractAsyncContextManager[AsyncSession]]
AdapterLoader = Callable[[UUID], list[Any]]
PostingSaver = Callable[[str, list[Any]], Awaitable[int]]
EventLogger = Callable[[EventLevel, str], Awaitable[None]]
PostIngestHook = Callable[
    [UUID, list[Any], LimitTracker, EventLogger],
    Awaitable[None],
]


@dataclass(slots=True)
class _AttemptProgress:
    sources_checked: int = 0
    postings_found: int = 0
    postings_new: int = 0
    collected_listings: list[Any] = field(default_factory=list)


def _default_adapter_loader(user_id: UUID) -> list[Any]:
    """Load enabled source adapters registered in ``core.sources``."""
    from core.sources import get_enabled_adapters

    return get_enabled_adapters(user_id=user_id)


async def _default_posting_saver(source_name: str, parsed_jobs: list[Any]) -> int:
    """Persist parsed JobListing rows via the kept ``flows.ingest`` helper."""
    del source_name
    if not parsed_jobs:
        return 0
    from flows.ingest import bulk_save_job_listings

    return int(await bulk_save_job_listings(parsed_jobs))


async def _assert_not_stopped(
    session_factory: SessionFactory,
    attempt_id: UUID,
    local_event: Any,
) -> None:
    """Raise :class:`StopRequestedError` if a user or admin requested stop."""
    if local_event.is_set():
        role = "user"
        async with session_factory() as session:
            row = await session.get(DiscoveryAttempt, attempt_id)
            if row is not None and row.stop_actor_role:
                role = row.stop_actor_role
        raise StopRequestedError(role)

    async with session_factory() as session:
        row = await session.get(DiscoveryAttempt, attempt_id)
        if row is not None and row.stop_requested_at is not None:
            raise StopRequestedError(row.stop_actor_role or "user")


async def _persist_progress(
    session_factory: SessionFactory,
    attempt_id: UUID,
    progress: _AttemptProgress,
    tracker: LimitTracker,
) -> None:
    async with session_factory() as session:
        row = await session.get(DiscoveryAttempt, attempt_id)
        if row is not None:
            row.sources_checked = progress.sources_checked
            row.postings_found = progress.postings_found
            row.postings_new = progress.postings_new
            row.elapsed_seconds = tracker.elapsed_seconds
            row.network_requests_used = tracker.network_requests_used
            row.model_tokens_used = tracker.model_tokens_used
            await session.commit()


async def _run_sources(
    session_factory: SessionFactory,
    attempt_id: UUID,
    *,
    user_id: UUID,
    adapters: list[Any],
    save_postings: PostingSaver,
    post_ingest_hook: PostIngestHook | None,
    query: str,
    per_source_limit: int,
    tracker: LimitTracker,
    stop_signal: Any,
    log_event: EventLogger,
    progress: _AttemptProgress,
) -> None:
    await _assert_not_stopped(session_factory, attempt_id, stop_signal)
    tracker.check_time()

    if not adapters:
        await log_event(
            EventLevel.INFO,
            "No job sources are enabled. Enable at least one source in settings.",
        )
        return

    for adapter in adapters:
        await _assert_not_stopped(session_factory, attempt_id, stop_signal)
        source_name = str(getattr(adapter, "source_name", type(adapter).__name__))
        source_label = str(getattr(adapter, "display_label", "") or source_name)

        tracker.record_network_request(1)

        try:
            raw_jobs = await adapter.search_jobs(
                query=query,
                location=None,
                limit=per_source_limit,
            )
        except Exception as exc:
            progress.sources_checked += 1
            await log_event(
                EventLevel.ERROR,
                f"Failed to read {source_label}: {type(exc).__name__}: {exc}",
            )
            continue

        progress.sources_checked += 1
        found_count = len(raw_jobs)
        progress.postings_found += found_count

        parsed_jobs: list[Any] = []
        for raw in raw_jobs:
            try:
                parsed_jobs.append(adapter.parse_job_listing(raw))
            except Exception as exc:
                await log_event(
                    EventLevel.WARNING,
                    f"Skipped one malformed posting from {source_label}: {exc}",
                )

        saved_count = await save_postings(source_name, parsed_jobs)
        progress.postings_new += saved_count
        progress.collected_listings.extend(parsed_jobs)

        await log_event(
            EventLevel.INFO,
            f"Checked {source_label}: found {found_count} postings, {saved_count} new.",
        )
        await _persist_progress(session_factory, attempt_id, progress, tracker)
        await _assert_not_stopped(session_factory, attempt_id, stop_signal)
        tracker.check_time()

    if post_ingest_hook is not None and progress.collected_listings:
        await _assert_not_stopped(session_factory, attempt_id, stop_signal)
        await post_ingest_hook(
            user_id,
            progress.collected_listings,
            tracker,
            log_event,
        )


async def _prepare_attempt(
    session_factory: SessionFactory,
    attempt_id: UUID,
) -> tuple[UUID, AttemptLimits] | DiscoveryAttempt | None:
    """Transition a queued attempt to active, or short-circuit if terminal/stopped."""
    async with session_factory() as session:
        attempt = await session.get(DiscoveryAttempt, attempt_id)
        if attempt is None:
            return None
        if attempt.phase not in (
            AttemptPhase.QUEUED.value,
            AttemptPhase.ACTIVE.value,
        ):
            return attempt

        if attempt.stop_requested_at is not None:
            actor_role = attempt.stop_actor_role or "user"
            actor_label = "administrator" if actor_role == "admin" else "user"
            attempt.phase = AttemptPhase.STOPPED_BY_USER.value
            attempt.outcome_reason = f"Stopped by {actor_label}."
            attempt.finished_at = datetime.now(UTC)
            await append_event(
                session,
                attempt_id,
                EventLevel.WARNING,
                f"Attempt stopped by {actor_label} before execution.",
            )
            await session.commit()
            return attempt

        now_start = datetime.now(UTC)
        attempt.phase = AttemptPhase.ACTIVE.value
        attempt.started_at = attempt.started_at or now_start
        limits = AttemptLimits(
            max_duration_seconds=attempt.limit_duration_seconds,
            max_network_requests=attempt.limit_network_requests,
            max_model_tokens=attempt.limit_model_tokens,
        )
        await append_event(
            session,
            attempt_id,
            EventLevel.INFO,
            "Discovery attempt started.",
            occurred_at=now_start,
        )
        await session.commit()
        return attempt.user_id, limits


async def _finalize_attempt(
    session_factory: SessionFactory,
    attempt_id: UUID,
    *,
    final_phase: str,
    final_reason: str,
    limit_hit: str | None,
    final_level: EventLevel,
    progress: _AttemptProgress,
    tracker: LimitTracker,
) -> DiscoveryAttempt | None:
    finished_at = datetime.now(UTC)
    async with session_factory() as session:
        attempt = await session.get(DiscoveryAttempt, attempt_id)
        if attempt is not None:
            attempt.phase = final_phase
            attempt.outcome_reason = final_reason[:500]
            attempt.limit_hit = limit_hit
            attempt.finished_at = finished_at
            attempt.sources_checked = progress.sources_checked
            attempt.postings_found = progress.postings_found
            attempt.postings_new = progress.postings_new
            attempt.elapsed_seconds = tracker.elapsed_seconds
            attempt.network_requests_used = tracker.network_requests_used
            attempt.model_tokens_used = tracker.model_tokens_used
            await append_event(
                session,
                attempt_id,
                final_level,
                final_reason,
                occurred_at=finished_at,
            )
            await session.commit()
            await session.refresh(attempt)
        return attempt


async def execute_attempt(
    session_factory: SessionFactory,
    attempt_id: UUID,
    *,
    adapter_loader: AdapterLoader | None = None,
    posting_saver: PostingSaver | None = None,
    post_ingest_hook: PostIngestHook | None = None,
    query: str = "",
    per_source_limit: int = 25,
    clock: Callable[[], float] | None = None,
) -> DiscoveryAttempt | None:
    """Execute one queued/active discovery attempt end-to-end."""
    load_adapters = adapter_loader or _default_adapter_loader
    save_postings = posting_saver or _default_posting_saver
    stop_signal = register_active_stop_signal(attempt_id)

    try:
        prepared = await _prepare_attempt(session_factory, attempt_id)
        if prepared is None or isinstance(prepared, DiscoveryAttempt):
            return prepared

        user_id, limits = prepared
        tracker = LimitTracker(limits, clock=clock)
        progress = _AttemptProgress()

        async def _log(level: EventLevel, message: str) -> None:
            async with session_factory() as s:
                await append_event(s, attempt_id, level, message)
                await s.commit()

        try:
            adapters = load_adapters(user_id)
            await _run_sources(
                session_factory,
                attempt_id,
                user_id=user_id,
                adapters=adapters,
                save_postings=save_postings,
                post_ingest_hook=post_ingest_hook,
                query=query,
                per_source_limit=per_source_limit,
                tracker=tracker,
                stop_signal=stop_signal,
                log_event=_log,
                progress=progress,
            )
            final_phase = AttemptPhase.COMPLETED.value
            final_reason = (
                f"Completed normally after checking {progress.sources_checked} source(s)."
            )
            limit_hit = None
            final_level = EventLevel.INFO

        except StopRequestedError as exc:
            final_phase = AttemptPhase.STOPPED_BY_USER.value
            final_reason = str(exc)
            limit_hit = None
            final_level = EventLevel.WARNING

        except AttemptLimitExceededError as exc:
            final_phase = AttemptPhase.LIMIT_REACHED.value
            final_reason = exc.human_reason
            limit_hit = exc.kind.value
            final_level = EventLevel.WARNING

        except Exception as exc:
            logger.exception("discovery.attempt_failed attempt_id=%s", attempt_id)
            final_phase = AttemptPhase.FAILED.value
            final_reason = f"Failed due to {type(exc).__name__}: {exc}"
            limit_hit = None
            final_level = EventLevel.ERROR

        return await _finalize_attempt(
            session_factory,
            attempt_id,
            final_phase=final_phase,
            final_reason=final_reason,
            limit_hit=limit_hit,
            final_level=final_level,
            progress=progress,
            tracker=tracker,
        )
    finally:
        unregister_active_stop_signal(attempt_id)
