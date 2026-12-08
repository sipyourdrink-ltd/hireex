"""Automatic Discovery execution and safe automatic Match after collection.

Option A master-switch contract: ``auto_pipeline=false`` blocks *background*
schedule/worker/auto-match **only**; explicit manual ``POST /execute`` stays
allowed and may auto-match (``execute_with_auto_match`` is shared by both).
One runner owns the background lifecycle that the lifespan starts and stops:

* scheduled due runs are enqueued via :meth:`Scheduler.tick` (disabled
  schedules never fire);
* queued runs are claimed FIFO and executed through the existing
  :class:`DiscoveryService` entrypoint — the same call the UI ``execute``
  route makes — so pause/stop is honored at every checkpoint;
* after a run that reaches ``completed`` AND was actually executed by this
  caller (``outcome.executed``), Match scores only ``outcome.posting_ids``
  — the exact canonical ids this execution ingested — that still have no
  score row for this user, capped at ``MAX_SCORE_BATCH``. This is run
  provenance, not a global corpus diff: a posting that existed before the
  run (backlog, even if unscored) is never scored by this run. A posting
  re-collected by this run *is* eligible when still unscored (the canonical
  corpus is shared; each run contributes its own ingest IDs). Only when the
  caller's provider+model is explicitly free (``local``/``apple_local`` or
  an ``own_key`` model ending ``:free``): paid models and non-``:free``
  own_key models are never auto-called. Per-item failures stay failures.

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
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import select

from app.db import session_scope
from app.profile_store import ProfileStore
from app.services.discovery import DiscoveryService, ExecutionOutcome
from app.services.scheduler import Scheduler
from app.services.scoring import (
    MAX_SCORE_BATCH,
    BulkScoreResult,
    build_client,
    resolve_profile,
    score_ids,
)
from app.settings_store import SettingsStore
from app.tables.scoring import JobScoreRow
from domain.llm import LlmSettingsStore, LlmStoredSettings
from domain.scoring import MissingScoreModel, MissingScoreProfile

logger = logging.getLogger("hireex.automation")


def _utcnow() -> datetime:
    return datetime.now(UTC)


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
    client_factory: Callable[[LlmStoredSettings], object] | None = None

    _task: asyncio.Task[None] | None = field(default=None, init=False, repr=False)
    _stop: asyncio.Event | None = field(default=None, init=False, repr=False)
    last_match: BulkScoreResult | None = field(default=None, init=False, repr=False)

    @property
    def task(self) -> asyncio.Task[None] | None:
        return self._task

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
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.warning("automation tick failed", exc_info=True)
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self.poll_seconds)
            except TimeoutError:
                continue

    # ------------------------------------------------------------------ tick

    async def _is_eligible(self, user_id: UUID) -> bool:
        """Master switch: read fresh SettingsStore per tick (no stale cache)."""

        settings = await self.settings_store.get(user_id)
        return bool(settings.auto_pipeline)

    async def tick(self, *, user_id: UUID | None = None) -> None:
        """One supervised pass: schedules, then one queued run + its Match.

        When ``user_id`` is given only that user's work is considered;
        otherwise the scheduler's due set and the global queue are drained.
        Users with ``auto_pipeline=false`` are never executed or auto-matched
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

    async def execute_with_auto_match(
        self, user_id: UUID, run_id: UUID
    ) -> ExecutionOutcome:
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
        """Score only postings this run ingested, still unscored for this user."""

        user_id = outcome.run.user_id
        candidates = await self._unscored_among(outcome.posting_ids, user_id)
        if not candidates:
            self.last_match = None
            return

        stored = self.llm_store.read(user_id)
        if not is_free_model(stored.provider, stored.model):
            logger.info(
                "auto-match skipped for user %s: provider/model is not free",
                user_id,
            )
            self.last_match = None
            return

        try:
            profile, version = await resolve_profile(self.profile_store, user_id)
        except MissingScoreProfile:
            self.last_match = None
            return

        client: object
        if self.client_factory is not None:
            client = self.client_factory(stored)
        else:
            try:
                client = build_client(
                    stored, local_single_user=self.local_single_user
                )
            except MissingScoreModel:
                self.last_match = None
                return

        try:
            self.last_match = await score_ids(
                user_id=user_id,
                ids=candidates[: max(1, self.max_score_batch)],
                profile=profile,
                profile_version=version,
                settings=stored,
                client=client,  # type: ignore[arg-type]
            )
        except Exception:
            logger.warning("automatic match scoring failed", exc_info=True)
            self.last_match = None
        finally:
            aclose = getattr(client, "aclose", None)
            if aclose is not None:
                with contextlib.suppress(Exception):
                    await aclose()

    async def _unscored_among(
        self, posting_ids: tuple[UUID, ...], user_id: UUID
    ) -> list[UUID]:
        """Filter provenance IDs to those with no score row for this user.

        Empty provenance yields no query and no scoring.
        """

        if not posting_ids:
            return []
        async with session_scope(user_id=user_id) as session:
            rows = (
                await session.execute(
                    select(JobScoreRow.posting_id).where(
                        JobScoreRow.user_id == user_id,
                        JobScoreRow.posting_id.in_(list(dict.fromkeys(posting_ids))),
                    )
                )
            ).all()
            scored = {row[0] for row in rows}
        return [pid for pid in posting_ids if pid not in scored]


def runner_for(request: object) -> AutomationRunner | None:  # pragma: no cover - helper
    """Return the app-state runner when the app exposes one."""

    existing = getattr(request.app.state, "automation_runner", None)  # type: ignore[attr-defined]
    return existing if isinstance(existing, AutomationRunner) else None


__all__ = [
    "AutomationRunner",
    "is_free_local_provider",
    "is_free_model",
    "runner_for",
]
