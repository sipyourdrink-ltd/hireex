"""Automatic Discovery execution and safe automatic Match after collection.

Option A master-switch contract: ``auto_pipeline=false`` blocks *background*
schedule/worker/auto-match **only**; explicit manual ``POST /execute`` stays
allowed and may auto-match (``execute_with_auto_match`` is shared by both).
One runner owns the background lifecycle that the lifespan starts and stops:

* expired records about people are purged at start and then every
  ``purge_interval_seconds``, whatever ``auto_pipeline`` says;
* scheduled due runs are enqueued via :meth:`Scheduler.tick` (disabled
  schedules never fire);
* queued runs are claimed FIFO and executed through the existing
  :class:`DiscoveryService` entrypoint — the same call the UI ``execute``
  route makes — so pause/stop is honored at every checkpoint;
* after a run that reaches ``completed`` AND was actually executed by this
  caller (``outcome.executed``), Match scores only ``outcome.posting_ids``
  — the exact canonical ids this execution ingested — that are still listed,
  unexpired, unskipped and unscored for this user, capped at ``MAX_SCORE_BATCH``.
  This is run provenance, not a global corpus diff: a posting re-collected by
  this run *is* eligible when still unscored (the canonical corpus is shared; each
  run contributes its own ingest IDs). Only when the caller's
  provider+model is explicitly free (``local``/``apple_local`` or an
  ``own_key`` model ending ``:free``): paid models and non-``:free``
  own_key models are never auto-called. Per-item failures stay failures.
* independently of any discovery result, the same tick then sweeps the
  newest unscored backlog for the eligible user, bounded by the persisted
  per-user ``score_limit`` (0 = all eligible in bounded batches, never
  unbounded memory). Backoff prevents hot-looping on failures or empty
  backlogs.

``executed=False`` outcomes (activation loss, terminal no-ops, unowned
active runs) never auto-match, which prevents duplicate Match after
serialized callers. The runner never starts work on construction;
``start``/``stop`` are idempotent and cancellation is clean. It performs no
network work beyond the existing registry/profile/model boundaries, which
tests inject as fakes.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import Select, and_, select

from app.db import session_scope
from app.profile_store import ProfileStore
from app.services.discovery import DiscoveryService, ExecutionOutcome
from app.services.maintenance import MaintenanceService
from app.services.scheduler import Scheduler
from app.services.scoring import (
    MAX_SCORE_BATCH,
    BulkScoreResult,
    build_client,
    resolve_profile,
    score_ids,
)
from app.settings_store import SettingsStore
from app.tables.identity import User
from app.tables.jobs import JobPostingRow, UserJobStateRow
from app.tables.scoring import JobScoreRow
from domain.job_query import closed_expression, listed_conditions
from domain.llm import LlmSettingsStore, LlmStoredSettings
from domain.scoring import FORMULA_VERSION_V2, MissingScoreModel, MissingScoreProfile

EMPTY_BACKLOG_BACKOFF_SECONDS = 300.0
FAILURE_BACKOFF_SECONDS = 60.0
NO_PROGRESS_BACKOFF_SECONDS = 60.0

logger = logging.getLogger("hireex.automation")


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _unscored_postings(user_id: UUID) -> Select[UUID]:
    """Apply automatic eligibility before either path takes its scoring batch."""
    scored = (
        select(JobScoreRow.posting_id)
        .where(JobScoreRow.user_id == user_id, JobScoreRow.posting_id == JobPostingRow.id)
        .exists()
    )
    return (
        select(JobPostingRow.id)
        .outerjoin(
            UserJobStateRow,
            and_(
                UserJobStateRow.user_id == user_id,
                UserJobStateRow.posting_id == JobPostingRow.id,
            ),
        )
        .where(
            ~scored,
            ~closed_expression(JobPostingRow.id),
            *listed_conditions(JobPostingRow),
            # A fresh discovery result need not have a user state yet.
            UserJobStateRow.action.is_distinct_from("skipped"),
        )
    )


def unscored_backlog_query(user_id: UUID) -> Select[UUID]:
    """Shared scope for the settings count and the next automatic batch."""
    return _unscored_postings(user_id).where(UserJobStateRow.posting_id.is_not(None))


def is_free_local_provider(provider: str) -> bool:
    """Backward-compatible provider-only check (free/local only)."""

    return provider in {"local", "apple_local"}


def is_free_model(provider: str, model: str | None) -> bool:
    """Explicit free gate on provider + stored model name.

    ``own_key`` is admitted only when the explicitly stored model name ends
    in ``:free`` (e.g. ``nvidia/nemotron-3-ultra-550b-a55b:free``); the API
    key's presence is never treated as pricing. ``local``/``apple_local``
    are the free/local providers. Anything else is never auto-called.
    """

    if provider in {"local", "apple_local"}:
        return True
    if provider == "own_key" and model:
        return model.endswith(":free") and len(model) > len(":free")
    return False


_ON_DEVICE_PROVIDERS = frozenset({"local", "apple_local"})


def awaiting_background_consent(settings: LlmStoredSettings) -> bool:
    """True for a remote model the user has not yet allowed to run unattended.

    Providers of free models may retain or train on what they receive, so a
    ``:free`` name alone never authorizes background sending.
    """

    return (
        settings.provider not in _ON_DEVICE_PROVIDERS
        and is_free_model(settings.provider, settings.model)
        and not settings.background_consent
    )


@dataclass
class AutomationRunner:
    """Background loop: enqueue due schedule, execute queued, auto-match."""

    discovery: DiscoveryService
    settings_store: SettingsStore
    profile_store: ProfileStore
    llm_store: LlmSettingsStore
    clock: Callable[[], datetime] = _utcnow
    scheduler: Scheduler | None = None
    local_single_user: bool = True
    poll_seconds: float = 1.0
    max_score_batch: int = MAX_SCORE_BATCH
    purge_interval_seconds: float = 900.0
    _next_purge: datetime | None = field(default=None, init=False, repr=False)
    client_factory: Callable[[LlmStoredSettings], object] | None = None

    _task: asyncio.Task[None] | None = field(default=None, init=False, repr=False)
    _stop: asyncio.Event | None = field(default=None, init=False, repr=False)
    _last_match_by_user: dict[UUID, BulkScoreResult] = field(
        default_factory=dict, init=False, repr=False
    )
    backlog_backoff_until: dict[UUID, datetime] = field(
        default_factory=dict, init=False, repr=False
    )

    @property
    def task(self) -> asyncio.Task[None] | None:
        return self._task

    def last_match_for(self, user_id: UUID) -> BulkScoreResult | None:
        """The last auto-match result recorded for exactly this user."""
        return self._last_match_by_user.get(user_id)

    def _set_last_match(self, user_id: UUID, result: BulkScoreResult | None) -> None:
        if result is None:
            self._last_match_by_user.pop(user_id, None)
        else:
            self._last_match_by_user[user_id] = result

    @property
    def last_match(self) -> BulkScoreResult | None:
        """Last result overall; retained only when unambiguous.

        With zero or one recorded user this is that user's result. With
        multiple recorded users it is ``None``, which prevents any caller
        from receiving another user's results. Prefer ``last_match_for``.
        """
        values = list(self._last_match_by_user.values())
        if len(values) == 1:
            return values[0]
        return None

    @last_match.setter
    def last_match(self, result: BulkScoreResult | None) -> None:
        values = list(self._last_match_by_user)
        if result is None:
            self._last_match_by_user.clear()
        elif values:
            self._last_match_by_user[values[0]] = result
        else:
            # No user recorded yet; retain for single-user tests by keying
            # under a sentinel that only returns through the ambiguous
            # property above. Status endpoints never read this path for
            # other users because they use last_match_for explicitly.
            self._last_match_by_user[UUID(int=0)] = result

    # -------------------------------------------------------------- lifecycle

    async def start(self) -> None:
        """Begin the background loop; idempotent — second call is a no-op."""
        if self._task is not None and not self._task.done():
            return
        self._stop = asyncio.Event()
        self._task = asyncio.create_task(self._loop(), name="hireex-automation")

    async def stop(self) -> None:
        """Stop the loop and await it; idempotent and cancellation-clean."""
        if self._task is None:
            return
        task, self._task = self._task, None
        if self._stop is not None:
            self._stop.set()
        if not task.done():
            task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        self._stop = None

    async def _loop(self) -> None:
        assert self._stop is not None
        while not self._stop.is_set():
            try:
                await self._purge_if_due()
            except Exception:
                logger.warning("retention purge failed", exc_info=True)
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.warning("automation tick failed", exc_info=True)
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self.poll_seconds)
            except TimeoutError:
                continue

    async def _purge_if_due(self) -> None:
        now = self.clock()
        if self._next_purge is not None and now < self._next_purge:
            return
        self._next_purge = now + timedelta(seconds=self.purge_interval_seconds)
        run = await MaintenanceService(self.settings_store.data_dir).purge_expired()
        if run.errors:
            logger.warning("retention purge incomplete: %s", sorted(run.errors))

    # ------------------------------------------------------------------ tick

    async def _is_eligible(self, user_id: UUID) -> bool:
        """Master switch: read fresh SettingsStore per tick (no stale cache)."""

        settings = await self.settings_store.get(user_id)
        return bool(settings.auto_pipeline)

    async def tick(self, *, user_id: UUID | None = None) -> None:
        """One supervised pass: schedules, one run + Match, then backlog sweep.

        When ``user_id`` is given only that user's work is considered;
        otherwise the scheduler's due set, the global queue, and any
        eligible backlog owners are drained. Users with
        ``auto_pipeline=false`` are never executed, auto-matched, or swept
        here; manual /execute remains available to them.
        """
        now = self.clock()
        if self.scheduler is not None:
            try:
                await self.scheduler.tick(now=now)
            except Exception:
                logger.warning("schedule tick failed", exc_info=True)

        outcome = await self._execute_one(user_id=user_id)
        if (
            outcome is not None
            and outcome.executed
            and outcome.run.status == "completed"
            and await self._is_eligible(outcome.run.user_id)
        ):
            try:
                await self._auto_match(outcome)
            except Exception:
                logger.warning("automatic match failed", exc_info=True)

        await self._sweep_backlog(user_id=user_id, now=None)

    async def _sweep_backlog(self, *, user_id: UUID | None, now: datetime | None = None) -> None:
        """Score unscored backlog for one (or each eligible) user, bounded.

        Independent of any discovery result: when ``user_id`` is None the
        distinct set of enabled users with either a due schedule or an
        unscored posting is swept. Failures are backoff-gated per user and
        never mark the sweep successful.
        """
        users = await self._backlog_users(user_id=user_id)
        for uid in users:
            try:
                await self._sweep_user_backlog(uid)
            except Exception:
                logger.warning("backlog sweep failed for user %s", uid, exc_info=True)

    async def _backlog_users(self, *, user_id: UUID | None) -> list[UUID]:
        if user_id is not None:
            return [user_id]
        found: set[UUID] = set()
        async with session_scope() as session:
            owners = (
                (await session.execute(select(User.id).order_by(User.id).limit(100)))
                .scalars()
                .all()
            )
        found.update(list(owners))
        if self.scheduler is not None:
            found.update(await self.scheduler.store.users())
        # Schedule files are the file-backed enumeration that stays visible
        # under the app role even when the users table is RLS-limited.
        return sorted(found)

    async def _sweep_user_backlog(self, user_id: UUID) -> None:
        now = self.clock()
        settings = await self.settings_store.get(user_id)
        if not settings.auto_pipeline:
            return
        limit = settings.score_limit
        if self._backoff_active(user_id, now):
            return
        # No backoff here: scoring starts on the first tick after the user agrees.
        if awaiting_background_consent(self.llm_store.read(user_id)):
            return
        attempted = 0
        # score_limit==0 means "all eligible" — still paged MAX_SCORE_BATCH
        # at a time so memory stays bounded. There is no batch-count cap:
        # progress is the termination condition. A batch that surfaces the
        # identical candidate set as the previous one made no progress
        # (scores did not persist), so the sweep stops with backoff instead
        # of looping forever. A fully-failed batch does the same.
        total_target = limit if limit > 0 else None
        previous_ids: tuple[UUID, ...] | None = None
        while True:
            batch_size = min(MAX_SCORE_BATCH, self.max_score_batch)
            batch_size = max(1, batch_size)
            remaining_target: int | None = None
            if total_target is not None:
                remaining_target = total_target - attempted
                if remaining_target <= 0:
                    break
                batch_size = min(batch_size, remaining_target)
            candidates = await self._unscored_backlog(user_id, limit=batch_size)
            if not candidates:
                self._set_backoff(user_id, EMPTY_BACKLOG_BACKOFF_SECONDS)
                break
            if previous_ids is not None and tuple(candidates) == previous_ids:
                self._set_backoff(user_id, NO_PROGRESS_BACKOFF_SECONDS)
                break
            previous_ids = tuple(candidates)
            result = await self._score_batch(user_id, candidates)
            attempted += len(result.results) + len(result.errors)
            if len(result.results) == 0:
                self._set_backoff(user_id, FAILURE_BACKOFF_SECONDS)
                break
            if len(candidates) < batch_size:
                break
            if total_target is not None and attempted >= total_target:
                break

    def _backoff_active(self, user_id: UUID, now: datetime) -> bool:
        until = self.backlog_backoff_until.get(user_id)
        return until is not None and until > now

    def _set_backoff(self, user_id: UUID, seconds: float) -> None:
        self.backlog_backoff_until[user_id] = self.clock() + timedelta(seconds=seconds)

    async def _unscored_backlog(self, user_id: UUID, *, limit: int) -> list[UUID]:
        """Newest postings with no score row for this user.

        Only postings the user has already seen (a ``user_job_states`` row)
        are eligible, so the shared corpus is never scored on behalf of a
        user who has not ingested it. ``job_scores`` row existence is the
        unscored marker.
        """
        statement = (
            unscored_backlog_query(user_id)
            .order_by(JobPostingRow.collected_at.desc(), JobPostingRow.id.desc())
            .limit(limit)
        )
        async with session_scope(user_id=user_id) as session:
            return list(await session.scalars(statement))

    async def _execute_one(self, *, user_id: UUID | None) -> ExecutionOutcome | None:
        if user_id is not None and not await self._is_eligible(user_id):
            return None
        await self.discovery.recover_orphans(user_id=user_id, now=self.clock())
        run = await self.discovery.claim_queued(
            user_id=user_id, now=self.clock(), eligible=self._is_eligible
        )
        if run is None:
            return None
        if not await self._is_eligible(run.user_id):
            return None
        return await self.discovery.execute(run.user_id, run.id)

    async def execute_with_auto_match(self, user_id: UUID, run_id: UUID) -> ExecutionOutcome:
        """Manual-route shared path: execute once, auto-match on provenance.

        Used by the UI ``execute`` route so a manual collection matches
        exactly like a worker collection. When the runner is unavailable the
        route falls back to ``DiscoveryService.execute`` alone.
        """

        outcome = await self.discovery.execute(user_id, run_id)
        if outcome.executed and outcome.run.status == "completed":
            try:
                await self._auto_match(outcome)
            except Exception:
                logger.warning("automatic match failed", exc_info=True)
        return outcome

    # -------------------------------------------------------------- auto-match

    async def _auto_match(self, outcome: ExecutionOutcome) -> None:
        """Score eligible postings in the order this run ingested them."""

        user_id = outcome.run.user_id
        candidates = await self._unscored_among(outcome.posting_ids, user_id)
        if not candidates:
            self._set_last_match(user_id, None)
            return

        stored = self.llm_store.read(user_id)
        if awaiting_background_consent(stored):
            logger.info("auto-match skipped for user %s: remote model not confirmed", user_id)
            self._set_last_match(user_id, None)
            return
        if not is_free_model(stored.provider, stored.model):
            logger.info(
                "auto-match skipped for user %s: provider/model is not free",
                user_id,
            )
            self._set_last_match(user_id, None)
            return

        try:
            profile, version = await resolve_profile(self.profile_store, user_id)
        except MissingScoreProfile:
            self._set_last_match(user_id, None)
            return

        client: object
        if self.client_factory is not None:
            client = self.client_factory(stored)
        else:
            try:
                client = build_client(stored, local_single_user=self.local_single_user)
            except MissingScoreModel:
                self._set_last_match(user_id, None)
                return

        try:
            self._set_last_match(
                user_id,
                await score_ids(
                    user_id=user_id,
                    ids=candidates[: max(1, self.max_score_batch)],
                    profile=profile,
                    profile_version=version,
                    settings=stored,
                    client=client,  # type: ignore[arg-type]
                    formula_version=FORMULA_VERSION_V2,
                ),
            )
        except Exception:
            logger.warning("automatic match scoring failed", exc_info=True)
            self._set_last_match(user_id, None)
        finally:
            aclose = getattr(client, "aclose", None)
            if aclose is not None:
                with contextlib.suppress(Exception):
                    await aclose()

    async def _score_batch(self, user_id: UUID, candidates: list[UUID]) -> BulkScoreResult:
        """Score one batch under the free-model gate; failures stay failures."""
        from app.services.scoring import ScoreFailure

        empty = BulkScoreResult(results=[], errors=[])
        if not candidates:
            return empty
        stored = self.llm_store.read(user_id)
        if awaiting_background_consent(stored):
            return empty
        if not is_free_model(stored.provider, stored.model):
            logger.info(
                "backlog sweep skipped for user %s: provider/model is not free",
                user_id,
            )
            return BulkScoreResult(
                results=[],
                errors=[
                    ScoreFailure(
                        posting_id=pid,
                        status=422,
                        detail="auto-match skipped: paid model not auto-called",
                    )
                    for pid in candidates
                ],
            )
        try:
            profile, version = await resolve_profile(self.profile_store, user_id)
        except MissingScoreProfile:
            return BulkScoreResult(
                results=[],
                errors=[
                    ScoreFailure(posting_id=pid, status=422, detail="profile required")
                    for pid in candidates
                ],
            )
        client: object
        if self.client_factory is not None:
            client = self.client_factory(stored)
        else:
            try:
                client = build_client(stored, local_single_user=self.local_single_user)
            except MissingScoreModel:
                return BulkScoreResult(
                    results=[],
                    errors=[
                        ScoreFailure(posting_id=pid, status=422, detail="no model configured")
                        for pid in candidates
                    ],
                )
        try:
            result = await score_ids(
                user_id=user_id,
                ids=candidates[: max(1, self.max_score_batch)],
                profile=profile,
                profile_version=version,
                settings=stored,
                client=client,  # type: ignore[arg-type]
                formula_version=FORMULA_VERSION_V2,
            )
            self._set_last_match(user_id, result)
            return result
        except Exception:
            logger.warning("backlog sweep scoring failed", exc_info=True)
            result = BulkScoreResult(
                results=[],
                errors=[
                    ScoreFailure(posting_id=pid, status=500, detail="scoring failed")
                    for pid in candidates
                ],
            )
            self._set_last_match(user_id, result)
            return result
        finally:
            aclose = getattr(client, "aclose", None)
            if aclose is not None:
                with contextlib.suppress(Exception):
                    await aclose()

    async def _unscored_among(self, posting_ids: tuple[UUID, ...], user_id: UUID) -> list[UUID]:
        """Preserve run order when filtering to eligible unscored postings.

        Empty provenance yields no query and no scoring.
        """

        if not posting_ids:
            return []
        statement = _unscored_postings(user_id).where(JobPostingRow.id.in_(posting_ids))
        async with session_scope(user_id=user_id) as session:
            eligible = set(await session.scalars(statement))
        return [pid for pid in posting_ids if pid in eligible]


def runner_for(request: object) -> AutomationRunner | None:  # pragma: no cover - helper
    """Return the app-state runner when the app exposes one."""

    existing = getattr(request.app.state, "automation_runner", None)  # type: ignore[attr-defined]
    return existing if isinstance(existing, AutomationRunner) else None


__all__ = [
    "EMPTY_BACKLOG_BACKOFF_SECONDS",
    "FAILURE_BACKOFF_SECONDS",
    "NO_PROGRESS_BACKOFF_SECONDS",
    "AutomationRunner",
    "awaiting_background_consent",
    "is_free_local_provider",
    "is_free_model",
    "runner_for",
]
