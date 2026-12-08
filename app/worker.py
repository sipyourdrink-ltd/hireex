"""Bounded discovery worker: reclaim leases, claim FIFO, execute one slice.

The worker owns no schedule and no timer of its own. Constructing it performs no
work and pushes no network request; a caller (a process supervisor, a manual tick
or a test) decides when it drains the queue. Every slice is bounded by the run's
declared session limits and the service's tick envelope, so a single claim can
never run unbounded.

The optional ``eligible`` predicate mirrors the production
:class:`AutomationRunner`'s ``auto_pipeline`` gate: when supplied, ineligible
users' queued runs are skipped in bounded selection (never claimed, never
fetched). The production background path is ``AutomationRunner`` (wired in the
app lifespan); this worker is the simpler drain used by tests and any external
supervisor — they pass ``eligible=None`` (default, eligible for all) in unit
fixtures, and production callers pass the same SettingsStore predicate.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from app.services.discovery import DiscoveryService, ExecutionOutcome


def _utcnow() -> datetime:
    return datetime.now(UTC)


@dataclass
class DiscoveryWorker:
    """Claims and executes queued discovery runs for the configured identity.

    ``eligible`` is an optional per-user predicate (production: the
    ``auto_pipeline`` master switch). When supplied, ineligible users are
    never claimed or executed by this worker. Default ``None`` preserves the
    legacy unit-fixture behavior (all queued runs eligible).
    """

    discovery: DiscoveryService
    clock: Callable[[], datetime] = _utcnow
    idle_seconds: float = 1.0
    max_slices: int = 10
    eligible: Callable[[UUID], Awaitable[bool]] | None = None

    async def tick(
        self, *, user_id: UUID | None = None
    ) -> ExecutionOutcome | None:
        """Recover orphaned runs, then execute at most one queued run."""

        await self.discovery.recover_orphans(user_id=user_id, now=self.clock())
        run = await self.discovery.claim_queued(
            user_id=user_id, now=self.clock(), eligible=self.eligible
        )
        if run is None:
            return None
        return await self.discovery.execute(run.user_id, run.id)

    async def drain(
        self, *, user_id: UUID | None = None, max_runs: int | None = None
    ) -> list[ExecutionOutcome]:
        """Execute queued runs until the queue is empty or the cap is reached."""

        cap = self.max_slices if max_runs is None else max(0, max_runs)
        outcomes: list[ExecutionOutcome] = []
        for _ in range(cap):
            outcome = await self.tick(user_id=user_id)
            if outcome is None:
                break
            outcomes.append(outcome)
        return outcomes

    async def run_forever(
        self,
        stop: asyncio.Event,
        *,
        user_id: UUID | None = None,
        sleep: Callable[[float], object] = asyncio.sleep,
    ) -> None:
        """Drain while the stop event is clear; sleep only when the queue is idle."""

        while not stop.is_set():
            outcome = await self.tick(user_id=user_id)
            if outcome is None:
                await sleep(self.idle_seconds)  # type: ignore[misc]


__all__ = ["DiscoveryWorker"]
