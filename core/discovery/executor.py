"""Execution engine for a single discovery attempt.

Uses the kept source adapters (``core.sources``) and ingest pipeline
(``flows.ingest``) while enforcing user-configured bounds (wall time, real
HTTP network requests, model tokens), worker lease heartbeats, and prompt
in-process or cross-process user/admin cancellation.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager, suppress
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
import logging
from typing import Any
from uuid import UUID

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from core.discovery.limits import (
    AttemptLimitExceededError,
    AttemptLimits,
    LimitTracker,
    StopRequestedError,
)
from core.discovery.models import AttemptPhase, DiscoveryAttempt, EventLevel
from core.discovery.service import (
    DEFAULT_LEASE_SECONDS,
    append_event,
    refresh_attempt_heartbeat,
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

# Context-local tracker so every real httpx.AsyncClient.send call made inside
# an adapter (including pagination and retries) counts against the attempt's
# network request limit.
_ACTIVE_HTTP_TRACKER: ContextVar[LimitTracker | None] = ContextVar(
    "discovery_active_http_tracker",
    default=None,
)
_HTTPX_HOOK_STATE: dict[str, bool] = {"installed": False}


def _ensure_httpx_instrumented() -> None:
    """Wrap ``httpx.AsyncClient.send`` once to charge active discovery trackers."""
    if _HTTPX_HOOK_STATE["installed"]:
        return
    orig_send = httpx.AsyncClient.send

    async def _tracked_send(
        self: httpx.AsyncClient,
        request: httpx.Request,
        *args: Any,
        **kwargs: Any,
    ) -> httpx.Response:
        tracker = _ACTIVE_HTTP_TRACKER.get()
        if tracker is not None:
            tracker.record_network_request(1)
        return await orig_send(self, request, *args, **kwargs)

    httpx.AsyncClient.send = _tracked_send  # type: ignore[method-assign]
    _HTTPX_HOOK_STATE["installed"] = True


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
        if row is not None and (
            row.stop_requested_at is not None
            or row.phase == AttemptPhase.STOPPED_BY_USER.value
        ):
            raise StopRequestedError(row.stop_actor_role or "user")


async def _await_with_stop_and_deadline(
    coro: Awaitable[Any],
    *,
    session_factory: SessionFactory,
    attempt_id: UUID,
    tracker: LimitTracker,
    stop_signal: asyncio.Event,
    stop_poll_interval: float = 0.25,
    heartbeat_interval: float = 30.0,
    lease_seconds: int = DEFAULT_LEASE_SECONDS,
) -> Any:
    """Run ``coro`` while enforcing time limits, cross-process stop, and heartbeats."""
    work_task: asyncio.Task[Any] = asyncio.create_task(coro)  # type: ignore[arg-type]
    last_heartbeat = datetime.now(UTC)

    async def _watch() -> None:
        nonlocal last_heartbeat
        while not work_task.done():
            tracker.check_time()
            remaining = max(
                0.0, tracker.limits.max_duration_seconds - tracker.elapsed_seconds
            )
            wait_secs = min(
                stop_poll_interval,
                heartbeat_interval,
                max(0.01, remaining),
            )
            with suppress(TimeoutError):
                await asyncio.wait_for(stop_signal.wait(), timeout=wait_secs)
            if work_task.done():
                break

            tracker.check_time()
            await _assert_not_stopped(session_factory, attempt_id, stop_signal)

            now_utc = datetime.now(UTC)
            if (now_utc - last_heartbeat).total_seconds() >= heartbeat_interval:
                async with session_factory() as s:
                    await refresh_attempt_heartbeat(
                        s,
                        attempt_id,
                        now=now_utc,
                        lease_seconds=lease_seconds,
                    )
                    await s.commit()
                last_heartbeat = now_utc

    watch_task = asyncio.create_task(_watch())
    try:
        done, pending = await asyncio.wait(
            {work_task, watch_task},
            return_when=asyncio.FIRST_COMPLETED,
        )
        for task in pending:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

        if watch_task in done and watch_task.exception() is not None:
            raise watch_task.exception()  # type: ignore[misc]
        return work_task.result()
    finally:
        for task in (work_task, watch_task):
            if not task.done():
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task


async def _persist_progress(
    session_factory: SessionFactory,
    attempt_id: UUID,
    progress: _AttemptProgress,
    tracker: LimitTracker,
    *,
    lease_seconds: int = DEFAULT_LEASE_SECONDS,
) -> None:
    now_utc = datetime.now(UTC)
    async with session_factory() as session:
        row = await session.get(DiscoveryAttempt, attempt_id)
        if row is not None:
            row.sources_checked = progress.sources_checked
            row.postings_found = progress.postings_found
            row.postings_new = progress.postings_new
            row.elapsed_seconds = tracker.elapsed_seconds
            row.network_requests_used = tracker.network_requests_used
            row.model_tokens_used = tracker.model_tokens_used
            if row.phase == AttemptPhase.ACTIVE.value:
                row.heartbeat_at = now_utc
                row.lease_expires_at = now_utc + timedelta(seconds=lease_seconds)
            await session.commit()


async def _record_source_failure(
    session_factory: SessionFactory,
    *,
    attempt_id: UUID,
    user_id: UUID,
    source_name: str,
    source_label: str,
    exc: Exception,
) -> None:
    """Persist a sanitized source-failure row for cross-user operator grouping."""
    try:
        from core.admin.operator_models import DiscoverySourceFailure

        async with session_factory() as fail_session:
            fail_session.add(
                DiscoverySourceFailure(
                    attempt_id=attempt_id,
                    user_id=user_id,
                    source_name=source_name[:64],
                    source_label=source_label[:128],
                    error_category=type(exc).__name__[:64],
                    message=f"Failed to read {source_label} ({type(exc).__name__})."[:300],
                    occurred_at=datetime.now(UTC),
                )
            )
            await fail_session.commit()
    except Exception:
        logger.debug("discovery.source_failure_record_skipped source=%s", source_name)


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
    stop_signal: asyncio.Event,
    log_event: EventLogger,
    progress: _AttemptProgress,
    stop_poll_interval: float,
    heartbeat_interval: float,
    lease_seconds: int,
) -> None:
    _ensure_httpx_instrumented()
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
        tracker.check_time()
        source_name = str(getattr(adapter, "source_name", type(adapter).__name__))
        source_label = str(getattr(adapter, "display_label", "") or source_name)

        # Ensure at least one request slot remains before starting the source.
        if tracker.network_requests_used >= tracker.limits.max_network_requests:
            tracker.record_network_request(1)

        before_reqs = tracker.network_requests_used
        token = _ACTIVE_HTTP_TRACKER.set(tracker)
        try:
            raw_jobs = await _await_with_stop_and_deadline(
                adapter.search_jobs(
                    query=query,
                    location=None,
                    limit=per_source_limit,
                ),
                session_factory=session_factory,
                attempt_id=attempt_id,
                tracker=tracker,
                stop_signal=stop_signal,
                stop_poll_interval=stop_poll_interval,
                heartbeat_interval=heartbeat_interval,
                lease_seconds=lease_seconds,
            )
        except (StopRequestedError, AttemptLimitExceededError):
            raise
        except Exception as exc:
            if tracker.network_requests_used == before_reqs:
                tracker.record_network_request(1)
            progress.sources_checked += 1
            logger.warning(
                "discovery.source_failed source=%s attempt_id=%s err=%s",
                source_name,
                attempt_id,
                exc,
            )
            await log_event(
                EventLevel.ERROR,
                f"Failed to read {source_label} ({type(exc).__name__}).",
            )
            await _record_source_failure(
                session_factory,
                attempt_id=attempt_id,
                user_id=user_id,
                source_name=source_name,
                source_label=source_label,
                exc=exc,
            )
            continue
        finally:
            _ACTIVE_HTTP_TRACKER.reset(token)

        # Fallback for stub/non-httpx adapters: count at least 1 request per source.
        if tracker.network_requests_used == before_reqs:
            tracker.record_network_request(1)

        progress.sources_checked += 1
        found_count = len(raw_jobs)
        progress.postings_found += found_count

        parsed_jobs: list[Any] = []
        for raw in raw_jobs:
            try:
                parsed_jobs.append(adapter.parse_job_listing(raw))
            except Exception as exc:
                logger.debug(
                    "discovery.parse_skipped source=%s err=%s", source_name, exc
                )
                await log_event(
                    EventLevel.WARNING,
                    f"Skipped one malformed posting from {source_label}.",
                )

        saved_count = int(
            await _await_with_stop_and_deadline(
                save_postings(source_name, parsed_jobs),
                session_factory=session_factory,
                attempt_id=attempt_id,
                tracker=tracker,
                stop_signal=stop_signal,
                stop_poll_interval=stop_poll_interval,
                heartbeat_interval=heartbeat_interval,
                lease_seconds=lease_seconds,
            )
        )
        progress.postings_new += saved_count
        progress.collected_listings.extend(parsed_jobs)

        await log_event(
            EventLevel.INFO,
            f"Checked {source_label}: found {found_count} postings, {saved_count} new.",
        )
        await _persist_progress(
            session_factory,
            attempt_id,
            progress,
            tracker,
            lease_seconds=lease_seconds,
        )
        await _assert_not_stopped(session_factory, attempt_id, stop_signal)
        tracker.check_time()

    if post_ingest_hook is not None and progress.collected_listings:
        await _assert_not_stopped(session_factory, attempt_id, stop_signal)
        await _await_with_stop_and_deadline(
            post_ingest_hook(
                user_id,
                progress.collected_listings,
                tracker,
                log_event,
            ),
            session_factory=session_factory,
            attempt_id=attempt_id,
            tracker=tracker,
            stop_signal=stop_signal,
            stop_poll_interval=stop_poll_interval,
            heartbeat_interval=heartbeat_interval,
            lease_seconds=lease_seconds,
        )


async def _prepare_attempt(
    session_factory: SessionFactory,
    attempt_id: UUID,
    *,
    lease_seconds: int = DEFAULT_LEASE_SECONDS,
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
        attempt.heartbeat_at = now_start
        attempt.lease_expires_at = now_start + timedelta(seconds=lease_seconds)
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
            already_terminal = (
                attempt.phase
                in (
                    AttemptPhase.STOPPED_BY_USER.value,
                    AttemptPhase.FAILED.value,
                    AttemptPhase.COMPLETED.value,
                    AttemptPhase.LIMIT_REACHED.value,
                )
                and attempt.finished_at is not None
            )
            if not already_terminal:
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
            if not already_terminal:
                await append_event(
                    session,
                    attempt_id,
                    final_level,
                    final_reason,
                    occurred_at=finished_at,
                )
                await _emit_discovery_alerts(
                    session,
                    user_id=attempt.user_id,
                    final_phase=final_phase,
                    final_reason=final_reason,
                    progress=progress,
                    now=finished_at,
                )
            await session.commit()
            await session.refresh(attempt)
        return attempt


async def _emit_discovery_alerts(
    session: AsyncSession,
    *,
    user_id: UUID,
    final_phase: str,
    final_reason: str,
    progress: _AttemptProgress,
    now: datetime,
) -> None:
    """Produce calm opt-in alerts at the end of a discovery attempt (best-effort)."""
    try:
        from core.alerts.service import (
            FitPostingHighlight,
            record_discovery_issue,
            record_good_postings_summary,
        )

        async with session.begin_nested():
            if (
                final_phase == AttemptPhase.COMPLETED.value
                and progress.postings_new > 0
                and progress.collected_listings
            ):
                sorted_listings = sorted(
                    progress.collected_listings,
                    key=lambda item: (
                        getattr(item, "unified_score", None) is not None,
                        float(getattr(item, "unified_score", 0.0) or 0.0),
                    ),
                    reverse=True,
                )
                highlights: list[FitPostingHighlight] = []
                for idx, item in enumerate(sorted_listings, start=1):
                    pid = int(getattr(item, "id", None) or idx)
                    role = str(
                        getattr(item, "role_title", None)
                        or getattr(item, "title", None)
                        or "New posting"
                    )
                    company = str(
                        getattr(item, "company_title", None)
                        or getattr(item, "company", None)
                        or "Source board"
                    )
                    score = getattr(item, "unified_score", None)
                    highlights.append(
                        FitPostingHighlight(
                            posting_id=pid,
                            role_title=role,
                            company_title=company,
                            fit_score=float(score) if score is not None else None,
                        )
                    )
                await record_good_postings_summary(
                    session,
                    user_id,
                    highlights,
                    now=now,
                )
            elif final_phase == AttemptPhase.FAILED.value:
                await record_discovery_issue(
                    session,
                    user_id,
                    problem_key="discovery_attempt_failed",
                    action_hint=f"Last attempt ended with: {final_reason} Review Sources and run again.",
                    now=now,
                )
    except Exception as exc:
        logger.debug("discovery.alerts_emit_skipped err=%s", exc)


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
    stop_poll_interval: float = 0.25,
    heartbeat_interval: float = 30.0,
    lease_seconds: int = DEFAULT_LEASE_SECONDS,
) -> DiscoveryAttempt | None:
    """Execute one queued/active discovery attempt end-to-end."""
    load_adapters = adapter_loader or _default_adapter_loader
    save_postings = posting_saver or _default_posting_saver
    stop_signal = register_active_stop_signal(attempt_id)

    try:
        prepared = await _prepare_attempt(
            session_factory,
            attempt_id,
            lease_seconds=lease_seconds,
        )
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
            effective_query = query
            if not effective_query:
                try:
                    from api.routes.user_data import load_user_preferences_doc

                    prefs = load_user_preferences_doc(user_id)
                    terms = [
                        *prefs.get("keywords", [])[:5],
                        *prefs.get("followed_companies", [])[:3],
                    ]
                    effective_query = " ".join(t for t in terms if t).strip()
                except Exception:
                    effective_query = ""

            adapters = load_adapters(user_id)
            await _run_sources(
                session_factory,
                attempt_id,
                user_id=user_id,
                adapters=adapters,
                save_postings=save_postings,
                post_ingest_hook=post_ingest_hook,
                query=effective_query,
                per_source_limit=per_source_limit,
                tracker=tracker,
                stop_signal=stop_signal,
                log_event=_log,
                progress=progress,
                stop_poll_interval=stop_poll_interval,
                heartbeat_interval=heartbeat_interval,
                lease_seconds=lease_seconds,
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
            final_reason = f"Failed due to unexpected {type(exc).__name__}."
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
