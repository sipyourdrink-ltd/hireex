"""Bounded discovery execution over the existing run and event records.

One engine serves the UI, MCP and scheduled work. Starting is idempotent: the
database admits one open run per user, so concurrent starts converge on the same
run. Execution is cooperative: the run is activated under a lease, the caller's
enabled sources and board tokens (the same contract as the live ingest route)
drive collection, and every checkpoint rereads the durable run status so a pause
or stop issued by another process is honored at the next checkpoint.

Budgets are real. The declared session limits are stored on the run row; a
worker tick additionally honors a smaller time/request/token envelope. Network
calls are the adapter budget's actual consumption, never an estimate. An
exhausted session counter is turned into ``limit_reached`` by the persistence
layer; an exhausted tick envelope is recorded here with the same status and
event shape. Postings are persisted through :class:`IngestService` in batches,
so a stop or limit keeps every posting collected so far, and a source failure is
isolated to that request while the other sources continue.
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal, Protocol, cast
from uuid import UUID

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import session_scope
from app.services.ingest import IngestRun, IngestService
from app.services.source_sync import PostgresSourceSync
from app.settings_store import SettingsStore, UserSettings
from app.tables.discovery import (
    DiscoveryRunRow,
    LeaseLost,
    RunEventRow,
    RunNotFound,
    activate_run,
    complete_run,
    fail_run,
    get_run,
    reclaim_expired_leases,
    record_usage,
    start_run,
    stop_run,
    to_domain,
)
from app.tables.discovery import (
    list_events as list_run_events,
)
from app.tables.discovery import (
    pause_run as persist_pause,
)
from domain.run_state import (
    TERMINAL_RUN_STATUSES,
    DiscoveryRun,
    InvalidTransition,
    LimitDimension,
    RunEvent,
    RunLimits,
    RunStatus,
    assert_transition,
)
from domain.sources import (
    FetchRequest,
    RawPosting,
    SourceFailure,
    SourceFailureInfo,
    SourceRefused,
    build_registry,
)
from domain.sources.registry import list_adapters

logger = logging.getLogger("hireex.discovery")

RunMode = Literal["lite", "standard"]

DEFAULT_CONTACT = "https://hireex.local"

TICK_WALL_SECONDS = 120
TICK_MAX_NETWORK_CALLS = 500
TICK_MAX_TOKENS = 5_000
SESSION_WALL_SECONDS = 3600
SESSION_MAX_NETWORK_CALLS = 5_000
SESSION_MAX_TOKENS = 50_000
LITE_WALL_SECONDS = 300
LITE_MAX_NETWORK_CALLS = 100
LITE_MAX_TOKENS = 5_000

TICK_LIMITS = RunLimits(
    max_wall_seconds=TICK_WALL_SECONDS,
    max_network_calls=TICK_MAX_NETWORK_CALLS,
    max_tokens=TICK_MAX_TOKENS,
)
SESSION_LIMITS = RunLimits(
    max_wall_seconds=SESSION_WALL_SECONDS,
    max_network_calls=SESSION_MAX_NETWORK_CALLS,
    max_tokens=SESSION_MAX_TOKENS,
)
LITE_LIMITS = RunLimits(
    max_wall_seconds=LITE_WALL_SECONDS,
    max_network_calls=LITE_MAX_NETWORK_CALLS,
    max_tokens=LITE_MAX_TOKENS,
)
MODE_LIMITS: dict[RunMode, RunLimits] = {
    "lite": LITE_LIMITS,
    "standard": SESSION_LIMITS,
}

DEFAULT_LEASE_SECONDS = 60
DEFAULT_INGEST_BATCH = 50
DEFAULT_CONTROL_POLL_SECONDS = 1.0
DEFAULT_MAX_PAGE_SIZE = 100
MAX_EVENT_PAGE = 500

_SEQUENCE_SQL = text(
    "SELECT COALESCE(MAX(sequence), 0) + 1 FROM run_events WHERE run_id = :run_id"
)
_SOURCE_SAFE_CHARS = frozenset(
    "abcdefghijklmnopqrstuvwxyz0123456789_-"
)


class RunRegistry(Protocol):
    """The subset of :class:`domain.sources.SourceRegistry` that a run uses."""

    budget: Any

    def stream(self, request: FetchRequest) -> AsyncIterator[RawPosting]: ...


RegistryFactory = Callable[[int], AbstractAsyncContextManager[Any]]


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _moment(value: datetime | None) -> datetime:
    if value is None:
        return _utcnow()
    if value.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    return value.astimezone(UTC)


def mode_limits(mode: RunMode) -> RunLimits:
    try:
        return MODE_LIMITS[mode]
    except KeyError:
        raise ValueError("mode must be 'lite' or 'standard'") from None


def source_requests(
    settings: UserSettings,
) -> tuple[list[FetchRequest], list[SourceFailureInfo]]:
    """Derive requests only from the caller's enabled sources and boards.

    Every registered adapter is considered in registration order; a source
    enabled without a board token is reported as an honest failure: no slug
    is invented and nothing is enumerated.

    Requests are grouped by board kind so the shipped order is preserved:
    slug boards first (Greenhouse, Lever, Ashby, SmartRecruiters, Workable,
    Rippling), then bare feeds (RemoteOK), then feed boards (Airtable). A
    plugin joins its kind's group in registration order.
    """

    requests: list[FetchRequest] = []
    failures: list[SourceFailureInfo] = []
    flags = settings.sources.model_dump()
    boards = settings.source_boards.model_dump()
    entries = list_adapters()
    # Kind ranks: slug=0, bare=1, feed=2. Within a kind, registry order wins.
    ranked = sorted(
        enumerate(entries),
        key=lambda item: (
            0 if item[1].slug_pattern is not None else (2 if item[1].feed_boards else 1),
            item[0],
        ),
    )
    for _, entry in ranked:
        if not flags.get(entry.name, entry.enabled_by_default):
            continue
        if not entry.available:
            failures.append(
                SourceFailureInfo(
                    entry.name, entry.unavailable_reason or "source unavailable", False
                )
            )
            continue
        if entry.slug_pattern is not None:
            tokens = boards.get(entry.name) or []
            if not tokens:
                failures.append(SourceFailureInfo(entry.name, "no board configured", False))
            requests.extend(
                FetchRequest(source=entry.name, slug=token) for token in tokens
            )
        elif entry.feed_boards:
            feeds = boards.get(entry.name) or []
            if feeds:
                requests.extend(
                    FetchRequest(source=entry.name, feed=feed) for feed in feeds
                )
            elif entry.requires_feed:
                failures.append(SourceFailureInfo(entry.name, "no board configured", False))
            else:
                requests.append(FetchRequest(source=entry.name))
        else:
            requests.append(FetchRequest(source=entry.name))
    return requests, failures


def _safe_reason(reason: object) -> str:
    text = " ".join(str(reason).split())
    text = "".join(character for character in text if character.isprintable())
    return text[:200] or "source failed"


def _safe_source(source: object) -> str:
    if not isinstance(source, str):
        return "unknown"
    normalized = source.strip().casefold()
    if not normalized or not set(normalized) <= _SOURCE_SAFE_CHARS or len(normalized) > 64:
        return "unknown"
    return normalized


def _budget_used(registry: object) -> int:
    budget = getattr(registry, "budget", None)
    used = getattr(budget, "used", 0)
    return used if isinstance(used, int) and used >= 0 else 0


@dataclass(frozen=True, slots=True)
class ExecutionOutcome:
    """The durable run plus what this slice actually collected.

    ``posting_ids`` is provenance: exactly the canonical posting ids this
    execution ingested (deduped, order-preserved). ``executed`` is True only
    when this caller performed the execution; activation losers, terminal
    no-ops and unowned active runs all report ``executed=False`` so a peer's
    completed run never triggers a second auto-match.
    """

    run: DiscoveryRun
    postings_collected: int = 0
    accepted: int = 0
    requests_made: int = 0
    failures: tuple[SourceFailureInfo, ...] = ()
    posting_ids: tuple[UUID, ...] = ()
    executed: bool = False


@dataclass(frozen=True, slots=True)
class RunPage:
    items: tuple[DiscoveryRun, ...]
    total: int
    page: int
    page_size: int


@dataclass
class _Progress:
    collected: list[RawPosting] = field(default_factory=list)
    raw_count: int = 0
    accepted: int = 0
    exact_duplicates: int = 0
    linked: int = 0
    invalid: int = 0
    failures: list[SourceFailureInfo] = field(default_factory=list)
    requests_made: int = 0
    posting_ids: list[UUID] = field(default_factory=list)


class _Abort(Exception):
    def __init__(self, outcome: ExecutionOutcome) -> None:
        super().__init__(outcome.run.status)
        self.outcome = outcome


class _RunControl:
    """Reads the durable run status at most once per poll interval."""

    def __init__(
        self,
        service: DiscoveryService,
        user_id: UUID,
        run_id: UUID,
        poll_seconds: float,
    ) -> None:
        self._service = service
        self._user_id = user_id
        self._run_id = run_id
        self._poll_seconds = poll_seconds
        self._status: str | None = None
        self._checked_at: datetime | None = None

    async def status(self) -> str:
        moment = self._service.clock()
        if (
            self._status is not None
            and self._checked_at is not None
            and (moment - self._checked_at).total_seconds() < self._poll_seconds
        ):
            return self._status
        row = await self._service.fetch_row(self._user_id, self._run_id)
        if row is None:
            raise RunNotFound(self._run_id)
        self._status = row.status
        self._checked_at = moment
        return row.status


class DiscoveryService:
    """One bounded discovery engine shared by routes, MCP and workers."""

    def __init__(
        self,
        settings: SettingsStore,
        *,
        registry_factory: RegistryFactory | None = None,
        clock: Callable[[], datetime] | None = None,
        lease_seconds: int = DEFAULT_LEASE_SECONDS,
        tick_limits: RunLimits = TICK_LIMITS,
        session_limits: Mapping[RunMode, RunLimits] | None = None,
        control_poll_seconds: float = DEFAULT_CONTROL_POLL_SECONDS,
        ingest_batch: int = DEFAULT_INGEST_BATCH,
        ingest_factory: Callable[[], IngestService] | None = None,
        post_processor: Callable[[RawPosting], Awaitable[int]] | None = None,
        contact: str | None = None,
    ) -> None:
        if not 1 <= lease_seconds <= 3600:
            raise ValueError("lease_seconds must be between 1 and 3600")
        if ingest_batch < 1:
            raise ValueError("ingest_batch must be positive")
        self.settings = settings
        self.clock = clock if clock is not None else _utcnow
        self.lease_seconds = lease_seconds
        self.tick_limits = tick_limits
        self.session_limits: dict[RunMode, RunLimits] = dict(
            session_limits if session_limits is not None else MODE_LIMITS
        )
        self.control_poll_seconds = max(0.0, float(control_poll_seconds))
        self.ingest_batch = ingest_batch
        self.post_processor = post_processor
        self._registry_factory = registry_factory
        self._ingest_factory = ingest_factory
        # Ownership guard (service-local): (user, run) ids this instance has
        # *successfully* claimed/activated/resumed. Only owned runs may
        # execute; unowned active runs return executed=False. The durable
        # activation itself is the cross-process arbiter — only one caller
        # can win a claim/activate transition, so a second service instance
        # can never gain ownership of a run the first one already activated.
        import weakref

        self._claimed_executions: set[tuple[UUID, UUID]] = set()
        self._execution_locks: weakref.WeakValueDictionary[tuple[object, object], asyncio.Lock] = (
            weakref.WeakValueDictionary()
        )
        self._contact = contact

    # ------------------------------------------------------------------ control

    async def fetch_row(self, user_id: UUID, run_id: UUID) -> DiscoveryRunRow | None:
        async with session_scope(user_id=user_id) as session:
            return await get_run(session, user_id, run_id)

    async def get_run(self, user_id: UUID, run_id: UUID) -> DiscoveryRun | None:
        row = await self.fetch_row(user_id, run_id)
        return None if row is None else to_domain(row, now=self.clock())

    async def start(
        self,
        user_id: UUID,
        *,
        mode: RunMode = "standard",
        limits: RunLimits | None = None,
        now: datetime | None = None,
    ) -> DiscoveryRun:
        declared = limits if limits is not None else self.session_limits.get(mode)
        if declared is None:
            declared = mode_limits(mode)
        moment = _moment(now)
        async with session_scope(user_id=user_id) as session:
            row = await start_run(session, user_id, limits=declared, now=moment)
            return to_domain(row, now=moment)

    async def pause(
        self, user_id: UUID, run_id: UUID, *, now: datetime | None = None
    ) -> DiscoveryRun:
        moment = _moment(now)
        async with session_scope(user_id=user_id) as session:
            row = await persist_pause(session, user_id, run_id, now=moment)
            paused = to_domain(row, now=moment)
        self._claimed_executions.discard((user_id, run_id))
        return paused

    async def resume(
        self, user_id: UUID, run_id: UUID, *, now: datetime | None = None
    ) -> DiscoveryRun:
        moment = _moment(now)
        async with session_scope(user_id=user_id) as session:
            row = await activate_run(
                session, user_id, run_id, now=moment, lease_seconds=self.lease_seconds
            )
            granted = to_domain(row, now=moment)
        self._claimed_executions.add((user_id, run_id))
        return granted

    async def stop(
        self,
        user_id: UUID,
        run_id: UUID,
        *,
        actor: str = "user",
        reason: str | None = None,
        now: datetime | None = None,
    ) -> DiscoveryRun:
        moment = _moment(now)
        async with session_scope(user_id=user_id) as session:
            row = await stop_run(
                session, user_id, run_id, actor=cast(Any, actor), reason=reason, now=moment
            )
            stopped = to_domain(row, now=moment)
        self._claimed_executions.discard((user_id, run_id))
        return stopped

    async def history(
        self,
        user_id: UUID,
        *,
        status: str | None = None,
        page: int = 1,
        page_size: int = 20,
    ) -> RunPage:
        if status is not None and status not in TERMINAL_RUN_STATUSES | {
            "queued",
            "active",
            "paused",
        }:
            raise ValueError("unknown run status")
        if page < 1:
            raise ValueError("page must be at least 1")
        if not 1 <= page_size <= DEFAULT_MAX_PAGE_SIZE:
            raise ValueError(f"page_size must be between 1 and {DEFAULT_MAX_PAGE_SIZE}")
        filters = [DiscoveryRunRow.user_id == user_id]
        if status is not None:
            filters.append(DiscoveryRunRow.status == status)
        moment = self.clock()
        async with session_scope(user_id=user_id) as session:
            total = int(await session.scalar(select(func.count()).where(*filters)) or 0)
            rows = (
                await session.scalars(
                    select(DiscoveryRunRow)
                    .where(*filters)
                    .order_by(DiscoveryRunRow.created_at.desc(), DiscoveryRunRow.id.desc())
                    .offset((page - 1) * page_size)
                    .limit(page_size)
                )
            ).all()
        return RunPage(
            items=tuple(to_domain(row, now=moment) for row in rows),
            total=total,
            page=page,
            page_size=page_size,
        )

    async def events(
        self, user_id: UUID, run_id: UUID, *, after: int = 0, limit: int = MAX_EVENT_PAGE
    ) -> list[RunEvent]:
        if after < 0:
            raise ValueError("after must be non-negative")
        if not 1 <= limit <= MAX_EVENT_PAGE:
            raise ValueError(f"limit must be between 1 and {MAX_EVENT_PAGE}")
        async with session_scope(user_id=user_id) as session:
            if await get_run(session, user_id, run_id) is None:
                raise RunNotFound(run_id)
            rows = await list_run_events(session, user_id, run_id)
        events = [
            RunEvent(
                run_id=row.run_id,
                user_id=row.user_id,
                sequence=row.sequence,
                kind=cast(Any, row.kind),
                severity=cast(Any, row.severity),
                from_status=cast(Any, row.from_status),
                to_status=cast(Any, row.to_status),
                actor=cast(Any, row.actor),
                message=row.message,
                details=dict(row.details or {}),
                created_at=row.created_at,
            )
            for row in rows
            if row.sequence > after
        ]
        return events[:limit]

    async def recover_orphans(
        self, *, user_id: UUID | None = None, now: datetime | None = None
    ) -> list[UUID]:
        moment = _moment(now)
        async with session_scope(user_id=user_id) as session:
            return await reclaim_expired_leases(session, now=moment)

    async def claim_queued(
        self,
        *,
        user_id: UUID | None = None,
        now: datetime | None = None,
        eligible: Callable[[UUID], Awaitable[bool]] | None = None,
    ) -> DiscoveryRun | None:
        """Claim the oldest queued run FIFO and take its lease atomically.

        When ``eligible`` is given, ineligible users' runs are skipped in
        bounded selection (at most a small window) so the worker never
        repeatedly claims a disabled user's run in a hot loop. Ineligible
        rows are left queued and untouched; the window is bounded and, when
        exhausted without a claim, returns None.
        """

        moment = _moment(now)
        filters = [DiscoveryRunRow.status == "queued"]
        if user_id is not None:
            filters.append(DiscoveryRunRow.user_id == user_id)
        if eligible is None:
            async with session_scope(user_id=user_id) as session:
                row = await session.scalar(
                    select(DiscoveryRunRow)
                    .where(*filters)
                    .order_by(DiscoveryRunRow.created_at, DiscoveryRunRow.id)
                    .limit(1)
                    .with_for_update(skip_locked=True)
                )
                if row is None:
                    return None
                activated = await activate_run(
                    session,
                    row.user_id,
                    row.id,
                    now=moment,
                    lease_seconds=self.lease_seconds,
                )
                granted = to_domain(activated, now=moment)
            self._claimed_executions.add((row.user_id, row.id))
            return granted

        async with session_scope(user_id=user_id) as session:
            rows = (
                await session.scalars(
                    select(DiscoveryRunRow)
                    .where(*filters)
                    .order_by(DiscoveryRunRow.created_at, DiscoveryRunRow.id)
                    .limit(25)
                    .with_for_update(skip_locked=True)
                )
            ).all()
            chosen = None
            for row in rows:
                if await eligible(row.user_id):
                    chosen = row
                    break
            if chosen is None:
                return None
            activated = await activate_run(
                session,
                chosen.user_id,
                chosen.id,
                now=moment,
                lease_seconds=self.lease_seconds,
            )
            granted = to_domain(activated, now=moment)
            chosen_id = (chosen.user_id, chosen.id)
        self._claimed_executions.add(chosen_id)
        return granted

    # ---------------------------------------------------------------- execution

    async def execute(self, user_id: UUID, run_id: UUID) -> ExecutionOutcome:
        lock = self._execution_locks.get((user_id, run_id))
        if lock is None:
            lock = asyncio.Lock()
            self._execution_locks[(user_id, run_id)] = lock
        async with lock:
            return await self._execute_locked(user_id, run_id)

    async def _execute_locked(self, user_id: UUID, run_id: UUID) -> ExecutionOutcome:
        row = await self.fetch_row(user_id, run_id)
        if row is None:
            raise RunNotFound(run_id)
        if row.status == "queued":
            try:
                row = await self._activate(user_id, run_id)
                self._claimed_executions.add((user_id, run_id))
            except InvalidTransition:
                latest = await self.fetch_row(user_id, run_id)
                if latest is None:
                    raise RunNotFound(run_id) from None
                return ExecutionOutcome(
                    to_domain(latest, now=self.clock()), executed=False
                )
        if row.status != "active":
            self._claimed_executions.discard((user_id, run_id))
            return ExecutionOutcome(to_domain(row, now=self.clock()), executed=False)
        if (user_id, run_id) not in self._claimed_executions:
            # Unowned active run: another instance/process won activation.
            logger.debug(
                "unowned active run; returning executed=False",
                extra={
                    "user_id": str(user_id).replace("\r", "").replace("\n", ""),
                    "run_id": str(run_id).replace("\r", "").replace("\n", ""),
                    "status": "active",
                },
            )
            return ExecutionOutcome(to_domain(row, now=self.clock()), executed=False)

        settings = await self.settings.get(user_id)
        requests, skipped = source_requests(settings)
        progress = _Progress(failures=list(skipped))
        control = _RunControl(self, user_id, run_id, self.control_poll_seconds)
        tick_started = self.clock()
        tick_requests = 0
        tick_tokens = 0
        pending_tokens = 0

        registry_cm = self._registry(requests)
        try:
            async with registry_cm as registry:
                budget_mark = _budget_used(registry)
                for request in requests:
                    if await control.status() != "active":
                        await self._flush(user_id, run_id, progress)
                        return await self._outcome(user_id, run_id, progress)
                    breach = self._tick_breach(tick_started, tick_requests, tick_tokens)
                    if breach is not None:
                        return await self._finish_limited(
                            user_id, run_id, progress, breach, zero_tokens=pending_tokens
                        )

                    iterator = registry.stream(request).__aiter__()
                    while True:
                        if await control.status() != "active":
                            await self._flush(user_id, run_id, progress)
                            return await self._outcome(user_id, run_id, progress)
                        breach = self._tick_breach(tick_started, tick_requests, tick_tokens)
                        if breach is not None:
                            return await self._finish_limited(
                                user_id, run_id, progress, breach, zero_tokens=pending_tokens
                            )
                        try:
                            remaining = max(0.001, self._tick_remaining(tick_started))
                            async with asyncio.timeout(remaining):
                                posting = await anext(iterator)
                        except StopAsyncIteration:
                            break
                        except TimeoutError:
                            return await self._finish_limited(
                                user_id, run_id, progress, "time", zero_tokens=pending_tokens
                            )
                        except SourceRefused as error:
                            progress.failures.append(
                                SourceFailureInfo(
                                    _safe_source(error.source), _safe_reason(error.reason), True
                                )
                            )
                            break
                        except SourceFailure as error:
                            progress.failures.append(
                                SourceFailureInfo(
                                    _safe_source(error.source), _safe_reason(error.reason), False
                                )
                            )
                            break
                        except ValueError:
                            progress.failures.append(
                                SourceFailureInfo(
                                    _safe_source(request.source), "invalid request", False
                                )
                            )
                            break
                        except Exception:
                            progress.failures.append(
                                SourceFailureInfo(
                                    _safe_source(request.source), "source failed", False
                                )
                            )
                            break

                        progress.collected.append(posting)
                        progress.raw_count += 1
                        if self.post_processor is not None:
                            tokens = await self._tokens(posting)
                            tick_tokens += tokens
                            pending_tokens += tokens

                        if (
                            len(progress.collected) >= self.ingest_batch
                            or pending_tokens >= self.tick_limits.max_tokens
                        ):
                            await self._flush_tokens(user_id, run_id, pending_tokens)
                            pending_tokens = 0
                            await self._flush(user_id, run_id, progress)
                            breach = self._tick_breach(tick_started, tick_requests, tick_tokens)
                            if breach == "tokens":
                                return await self._finish_limited(
                                    user_id, run_id, progress, "tokens", zero_tokens=0
                                )
                            if breach is not None:
                                return await self._finish_limited(
                                    user_id, run_id, progress, breach, zero_tokens=0
                                )

                        breach = self._tick_breach(tick_started, tick_requests, tick_tokens)
                        if breach == "tokens":
                            await self._flush_tokens(user_id, run_id, pending_tokens)
                            pending_tokens = 0
                            await self._flush(user_id, run_id, progress)
                            return await self._finish_limited(
                                user_id, run_id, progress, "tokens", zero_tokens=0
                            )
                        if breach is not None:
                            return await self._finish_limited(
                                user_id, run_id, progress, breach, zero_tokens=pending_tokens
                            )

                    used = _budget_used(registry)
                    delta = max(0, used - budget_mark)
                    budget_mark = used
                    tick_requests += delta
                    progress.requests_made += delta
                    if delta or pending_tokens:
                        try:
                            updated = await self._record_usage(
                                user_id, run_id, delta, pending_tokens
                            )
                        except (InvalidTransition, LeaseLost):
                            await self._flush(user_id, run_id, progress)
                            return await self._outcome(user_id, run_id, progress)
                        pending_tokens = 0
                        if updated.status != "active":
                            await self._flush(user_id, run_id, progress)
                            return await self._outcome(user_id, run_id, progress)

                    breach = self._tick_breach(tick_started, tick_requests, tick_tokens)
                    if breach is not None:
                        return await self._finish_limited(
                            user_id, run_id, progress, breach, zero_tokens=0
                        )

            await self._flush(user_id, run_id, progress)
            return await self._finish(user_id, run_id, progress)
        except _Abort as abort:
            return abort.outcome

    async def _tokens(self, posting: RawPosting) -> int:
        if self.post_processor is None:
            return 0
        try:
            tokens = await self.post_processor(posting)
        except Exception:
            return 0
        if not isinstance(tokens, int) or isinstance(tokens, bool) or tokens < 0:
            return 0
        return min(tokens, self.tick_limits.max_tokens)

    def _tick_breach(
        self, tick_started: datetime, requests: int, tokens: int
    ) -> LimitDimension | None:
        if self._tick_remaining(tick_started) <= 0:
            return "time"
        if requests >= self.tick_limits.max_network_calls:
            return "network"
        if tokens >= self.tick_limits.max_tokens:
            return "tokens"
        return None

    def _tick_remaining(self, tick_started: datetime) -> float:
        elapsed = (self.clock() - tick_started).total_seconds()
        return float(self.tick_limits.max_wall_seconds) - elapsed

    def _registry(self, requests: Sequence[FetchRequest]) -> AbstractAsyncContextManager[Any]:
        if self._registry_factory is not None:
            return self._registry_factory(self.tick_limits.max_network_calls)
        contact = self._contact or os.environ.get("HIREEX_CONTACT", DEFAULT_CONTACT)

        def factory(max_requests: int) -> AbstractAsyncContextManager[Any]:
            from domain.sources import RequestBudget

            return build_registry(
                contact,
                budget=RequestBudget(max_requests=max(1, max_requests)),
                clock=self.clock,
                sleep=asyncio.sleep,
                sync_policy=PostgresSourceSync(),
            )

        return factory(self.tick_limits.max_network_calls)

    # ----------------------------------------------------------- persistence

    async def _activate(self, user_id: UUID, run_id: UUID) -> DiscoveryRunRow:
        moment = self.clock()
        async with session_scope(user_id=user_id) as session:
            return await activate_run(
                session, user_id, run_id, now=moment, lease_seconds=self.lease_seconds
            )

    async def _record_usage(
        self, user_id: UUID, run_id: UUID, network_calls: int, tokens: int
    ) -> DiscoveryRunRow:
        moment = self.clock()
        async with session_scope(user_id=user_id) as session:
            return await record_usage(
                session,
                user_id,
                run_id,
                network_calls=network_calls,
                tokens=tokens,
                now=moment,
                lease_seconds=self.lease_seconds,
            )

    async def _flush_tokens(self, user_id: UUID, run_id: UUID, tokens: int) -> None:
        if tokens <= 0:
            return
        try:
            await self._record_usage(user_id, run_id, 0, tokens)
        except (InvalidTransition, LeaseLost):
            return

    async def _flush(self, user_id: UUID, run_id: UUID, progress: _Progress) -> None:
        batch, progress.collected = progress.collected, []
        if not batch and not progress.failures:
            return
        ingest = (
            self._ingest_factory()
            if self._ingest_factory is not None
            else IngestService(settings=self.settings)
        )
        try:
            result = await ingest.ingest(
                user_id,
                batch,
                IngestRun(
                    observed_at=self.clock(),
                    failures=tuple(progress.failures),
                    discovery_run_id=run_id,
                ),
            )
        except Exception:
            run = await self._fail(user_id, run_id, "ingest failed")
            raise _Abort(ExecutionOutcome(run=run)) from None
        progress.accepted += result.accepted
        progress.exact_duplicates += result.exact_duplicates
        progress.linked += result.linked
        progress.invalid += result.invalid
        for item in result.postings:
            if item.posting_id not in progress.posting_ids:
                progress.posting_ids.append(item.posting_id)
        await self._append_event(
            user_id,
            run_id,
            severity="warning" if progress.failures else "info",
            message="postings persisted" if batch else "source failures",
            details={
                "accepted": progress.accepted,
                "collected": progress.raw_count,
                "requests_made": progress.requests_made,
                "invalid": result.invalid,
                "failures": [
                    {
                        "source": failure.source,
                        "reason": failure.reason,
                        "refused": failure.refused,
                    }
                    for failure in progress.failures
                ],
            },
        )

    async def _fail(self, user_id: UUID, run_id: UUID, reason: str) -> DiscoveryRun:
        moment = self.clock()
        async with session_scope(user_id=user_id) as session:
            try:
                row = await fail_run(session, user_id, run_id, reason=reason, now=moment)
            except InvalidTransition:
                got = await get_run(session, user_id, run_id)
                if got is None:
                    raise RunNotFound(run_id) from None
                row = got
            return to_domain(row, now=moment)

    async def _finish(self, user_id: UUID, run_id: UUID, progress: _Progress) -> ExecutionOutcome:
        control = await self.fetch_row(user_id, run_id)
        if control is None:
            raise RunNotFound(run_id)
        if control.status == "active":
            moment = self.clock()
            async with session_scope(user_id=user_id) as session:
                with suppress(InvalidTransition):
                    await complete_run(session, user_id, run_id, now=moment)
        return await self._outcome(user_id, run_id, progress)

    async def _outcome(
        self, user_id: UUID, run_id: UUID, progress: _Progress
    ) -> ExecutionOutcome:
        run = await self.get_run(user_id, run_id)
        if run is None:
            raise RunNotFound(run_id)
        outcome = ExecutionOutcome(
            run=run,
            postings_collected=progress.raw_count,
            accepted=progress.accepted,
            requests_made=progress.requests_made,
            failures=tuple(progress.failures),
            posting_ids=tuple(progress.posting_ids),
            executed=True,
        )
        self._claimed_executions.discard((user_id, run_id))
        return outcome

    async def _finish_limited(
        self,
        user_id: UUID,
        run_id: UUID,
        progress: _Progress,
        dimension: LimitDimension,
        *,
        zero_tokens: int,
    ) -> ExecutionOutcome:
        if zero_tokens:
            await self._flush_tokens(user_id, run_id, zero_tokens)
        await self._flush(user_id, run_id, progress)
        await self._reach_limit(user_id, run_id, dimension)
        return await self._outcome(user_id, run_id, progress)

    async def _reach_limit(
        self, user_id: UUID, run_id: UUID, dimension: LimitDimension
    ) -> None:
        moment = self.clock()
        async with session_scope(user_id=user_id) as session:
            row = await session.scalar(
                select(DiscoveryRunRow)
                .where(DiscoveryRunRow.id == run_id, DiscoveryRunRow.user_id == user_id)
                .with_for_update()
            )
            if row is None:
                raise RunNotFound(run_id)
            current = cast(RunStatus, row.status)
            if current not in ("active", "paused"):
                return
            if current == "active" and row.activated_at is not None:
                row.active_seconds += max(
                    0, int((moment - row.activated_at).total_seconds())
                )
            row.activated_at = None
            assert_transition(current, "limit_reached")
            row.status = "limit_reached"
            row.stop_actor = "limit"
            row.stop_reason = f"{dimension} limit reached"
            row.stopped_at = moment
            row.lease_expires_at = None
            row.updated_at = moment
            await self._insert_event(
                session,
                user_id,
                run_id,
                kind="limit_reached",
                severity="warning",
                from_status=current,
                to_status="limit_reached",
                actor="limit",
                message=row.stop_reason,
                details={"dimension": dimension},
                now=moment,
            )

    async def _append_event(
        self,
        user_id: UUID,
        run_id: UUID,
        *,
        severity: str,
        message: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        moment = self.clock()
        async with session_scope(user_id=user_id) as session:
            await self._insert_event(
                session,
                user_id,
                run_id,
                kind="usage",
                severity=cast(Any, severity),
                message=message,
                details={} if details is None else details,
                now=moment,
            )

    async def _insert_event(
        self,
        session: AsyncSession,
        user_id: UUID,
        run_id: UUID,
        *,
        kind: str,
        severity: str,
        now: datetime,
        from_status: RunStatus | None = None,
        to_status: RunStatus | None = None,
        actor: str | None = None,
        message: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        sequence = int(await session.scalar(_SEQUENCE_SQL, {"run_id": run_id}))
        session.add(
            RunEventRow(
                run_id=run_id,
                user_id=user_id,
                sequence=sequence,
                kind=kind,
                severity=severity,
                from_status=from_status,
                to_status=to_status,
                actor=actor,
                message=message,
                details={} if details is None else details,
                created_at=now,
            )
        )
        await session.flush()


async def start_discovery(
    settings: SettingsStore,
    user_id: UUID,
    *,
    mode: RunMode = "standard",
    limits: RunLimits | None = None,
    service: DiscoveryService | None = None,
    now: datetime | None = None,
) -> DiscoveryRun:
    """Shared application-service entrypoint used by the UI and MCP.

    Both callers converge on the user's existing open run, so a UI start and an
    MCP start report the same run id.
    """

    engine = service if service is not None else DiscoveryService(settings)
    return await engine.start(user_id, mode=mode, limits=limits, now=now)


__all__ = [
    "DEFAULT_CONTACT",
    "ExecutionOutcome",
    "LITE_LIMITS",
    "MODE_LIMITS",
    "RunMode",
    "RunPage",
    "SESSION_LIMITS",
    "TICK_LIMITS",
    "DiscoveryService",
    "mode_limits",
    "source_requests",
    "start_discovery",
]
