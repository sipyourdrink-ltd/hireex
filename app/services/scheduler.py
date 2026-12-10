"""Durable per-user discovery schedules and due-run enqueueing.

A schedule is a small per-user document (enabled, cadence, run mode, next due
time and a bounded trigger history) written atomically beneath the settings data
directory. Nothing is due until an enabled schedule's ``next_run_at`` passes, and
a disabled schedule is never considered. One scheduler tick enqueues at most the
runs that are due through the same :class:`DiscoveryService` entrypoint the UI
and MCP use; it never performs network work itself and never runs on import or
startup. A bounded FIFO worker drains the queue.

The document is intentionally file-backed so schedules exist without a schema
change. When a first-class ``discovery_schedules`` table is admitted, only
:class:`ScheduleStore` needs a new implementation; the scheduler contract stays
the same.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import tempfile
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator

from app.services.discovery import DiscoveryService, RunMode

MIN_INTERVAL_SECONDS = 60
MAX_INTERVAL_SECONDS = 30 * 24 * 60 * 60
MAX_TRIGGERS = 50
SCHEDULE_DIRECTORY = "schedules"
SCHEDULE_FILE = "discovery.json"
logger = logging.getLogger(__name__)


class UnsafeSchedulePath(RuntimeError):
    """A schedule path would leave the data directory."""


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _moment(value: datetime | None) -> datetime:
    if value is None:
        return _utcnow()
    if value.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    return value.astimezone(UTC)


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.utcoffset() is None:
        raise ValueError("timestamp must be timezone-aware")
    return value.astimezone(UTC)


class TriggerRecord(BaseModel):
    """One schedule firing: when it happened and which run it enqueued."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    at: datetime
    run_id: UUID
    status: Literal["queued"] = "queued"

    @field_validator("at")
    @classmethod
    def _utc(cls, value: datetime) -> datetime:
        return _aware(value)  # type: ignore[return-value]


class DiscoverySchedule(BaseModel):
    """The complete validated schedule document for one user."""

    model_config = ConfigDict(extra="forbid")

    enabled: StrictBool = False
    interval_seconds: int = Field(
        default=24 * 60 * 60, ge=MIN_INTERVAL_SECONDS, le=MAX_INTERVAL_SECONDS
    )
    mode: RunMode = "lite"
    next_run_at: datetime | None = None
    last_run_at: datetime | None = None
    last_run_id: UUID | None = None
    triggers: list[TriggerRecord] = Field(default_factory=list)

    @field_validator("next_run_at", "last_run_at")
    @classmethod
    def _utc(cls, value: datetime | None) -> datetime | None:
        return _aware(value)

    @field_validator("triggers")
    @classmethod
    def _bounded(cls, value: list[TriggerRecord]) -> list[TriggerRecord]:
        if len(value) > MAX_TRIGGERS:
            raise ValueError(f"at most {MAX_TRIGGERS} triggers are retained")
        return value


class SchedulePatch(BaseModel):
    """Partial schedule update; omitted fields keep their stored values."""

    model_config = ConfigDict(extra="forbid")

    enabled: StrictBool | None = None
    interval_seconds: int | None = Field(
        default=None, ge=MIN_INTERVAL_SECONDS, le=MAX_INTERVAL_SECONDS
    )
    mode: RunMode | None = None
    next_run_at: datetime | None = None

    @field_validator("next_run_at")
    @classmethod
    def _utc(cls, value: datetime | None) -> datetime | None:
        return _aware(value)


def _atomic_write(path: Path, payload: dict[str, object]) -> None:
    directory = path.parent
    directory.mkdir(parents=True, exist_ok=True)
    encoded = json.dumps(payload, sort_keys=True, indent=2) + "\n"
    descriptor, temporary = tempfile.mkstemp(dir=directory, prefix=".schedule-")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temporary)
        raise


def _validate_user_id(user_id: object) -> UUID:
    if not isinstance(user_id, UUID):
        raise UnsafeSchedulePath("user id must be a UUID")
    return user_id


class ScheduleStore:
    """File-backed per-user schedules with atomic replacement."""

    def __init__(self, root: Path) -> None:
        self._root = Path(root)
        if self._root.is_symlink():
            raise UnsafeSchedulePath("schedule directory must not be a symlink")

    @property
    def root(self) -> Path:
        return self._root

    def path(self, user_id: UUID) -> Path:
        identifier = _validate_user_id(user_id)
        directory = self._root / SCHEDULE_DIRECTORY
        target = directory / str(identifier) / SCHEDULE_FILE
        resolved_root = directory.resolve()
        resolved_parent = target.parent.resolve() if target.parent.exists() else target.parent
        if not str(resolved_parent).startswith(str(resolved_root)):
            raise UnsafeSchedulePath("schedule path escapes the data directory")
        return target

    async def get(self, user_id: UUID) -> DiscoverySchedule:
        target = self.path(user_id)
        if not target.is_file() or target.is_symlink():
            return DiscoverySchedule()
        try:
            payload = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return DiscoverySchedule()
        if not isinstance(payload, dict):
            return DiscoverySchedule()
        try:
            return DiscoverySchedule.model_validate(payload)
        except ValueError:
            return DiscoverySchedule()

    async def put(self, user_id: UUID, schedule: DiscoverySchedule) -> None:
        _atomic_write(self.path(user_id), schedule.model_dump(mode="json"))

    async def users(self) -> list[UUID]:
        directory = self._root / SCHEDULE_DIRECTORY
        if not directory.is_dir():
            return []
        users: list[UUID] = []
        for entry in sorted(directory.iterdir()):
            if not entry.is_dir() or entry.is_symlink():
                continue
            try:
                users.append(UUID(entry.name))
            except ValueError:
                continue
        return users


@dataclass(frozen=True, slots=True)
class Trigger:
    user_id: UUID
    at: datetime
    run_id: UUID
    status: Literal["queued"] = "queued"


EligiblePredicate = Callable[[UUID], "Awaitable[bool]"]


@dataclass
class Scheduler:
    """Enqueue due scheduled runs through the shared discovery entrypoint.

    ``eligible`` is an optional per-user predicate (the SettingsStore
    ``auto_pipeline`` master switch in the app wiring). When supplied, users
    for whom it returns False are skipped without advancing their schedule
    bookkeeping — their due time stays put until they opt back in. When
    omitted, the legacy behavior (schedule alone decides) is preserved for
    direct Scheduler users in tooling/tests.
    """

    store: ScheduleStore
    discovery: DiscoveryService
    clock: Callable[[], datetime] = _utcnow
    eligible: EligiblePredicate | None = None
    # The app shares one Scheduler between its routes and worker. Serialize a
    # user's read/modify/write operations within that process, including enqueue.
    _locks: dict[UUID, asyncio.Lock] = field(default_factory=dict, init=False, repr=False)

    def _user_lock(self, user_id: UUID) -> asyncio.Lock:
        return self._locks.setdefault(user_id, asyncio.Lock())

    def moment(self, now: datetime | None = None) -> datetime:
        return _moment(now if now is not None else self.clock())

    async def get(self, user_id: UUID) -> DiscoverySchedule:
        return await self.store.get(user_id)

    async def configure(
        self,
        user_id: UUID,
        patch: SchedulePatch,
        *,
        now: datetime | None = None,
    ) -> DiscoverySchedule:
        async with self._user_lock(user_id):
            moment = self.moment(now)
            current = await self.store.get(user_id)
            values = current.model_dump()
            changes = patch.model_dump(exclude_unset=True)
            was_enabled = current.enabled
            values.update({key: value for key, value in changes.items() if value is not None})
            updated = DiscoverySchedule.model_validate(values)
            if updated.enabled and patch.next_run_at is None and (
                not was_enabled or updated.next_run_at is None
            ):
                updated = updated.model_copy(
                    update={"next_run_at": moment + timedelta(seconds=updated.interval_seconds)}
                )
            if not updated.enabled:
                updated = updated.model_copy(update={"next_run_at": None})
            await self.store.put(user_id, updated)
            return updated

    async def disable(self, user_id: UUID, *, now: datetime | None = None) -> DiscoverySchedule:
        return await self.configure(user_id, SchedulePatch(enabled=False), now=now)

    async def due(self, *, now: datetime | None = None) -> list[tuple[UUID, DiscoverySchedule]]:
        moment = self.moment(now)
        due: list[tuple[UUID, DiscoverySchedule]] = []
        for user_id in await self.store.users():
            schedule = await self.store.get(user_id)
            if not schedule.enabled or schedule.next_run_at is None:
                continue
            if schedule.next_run_at <= moment:
                due.append((user_id, schedule))
        return due

    async def tick(self, *, now: datetime | None = None) -> list[Trigger]:
        moment = self.moment(now)
        triggers: list[Trigger] = []
        for user_id in await self.store.users():
            try:
                async with self._user_lock(user_id):
                    # Re-read after taking the lock: another tick or a user edit
                    # may have changed the due slot while this tick was waiting.
                    schedule = await self.store.get(user_id)
                    if (
                        not schedule.enabled
                        or schedule.next_run_at is None
                        or schedule.next_run_at > moment
                    ):
                        continue
                    if self.eligible is not None and not await self.eligible(user_id):
                        continue
                    run = await self.discovery.start(user_id, mode=schedule.mode, now=moment)
                    record = TriggerRecord(at=moment, run_id=run.id)
                    history = [record, *schedule.triggers][:MAX_TRIGGERS]
                    updated = schedule.model_copy(
                        update={
                            "last_run_at": moment,
                            "last_run_id": run.id,
                            "next_run_at": moment + timedelta(seconds=schedule.interval_seconds),
                            "triggers": history,
                        }
                    )
                    await self.store.put(user_id, updated)
                    triggers.append(Trigger(user_id=user_id, at=moment, run_id=run.id))
            except Exception as exc:
                # One corrupt schedule or failed enqueue must not block other
                # users. Cancellation still propagates; private error text does
                # not enter logs. The failed schedule stays due for a later tick.
                logger.warning("Scheduled discovery could not be enqueued (%s)", type(exc).__name__)
        return triggers

    async def triggers(self, user_id: UUID) -> list[TriggerRecord]:
        schedule = await self.store.get(user_id)
        return schedule.triggers


__all__ = [
    "MAX_INTERVAL_SECONDS",
    "MAX_TRIGGERS",
    "MIN_INTERVAL_SECONDS",
    "DiscoverySchedule",
    "SchedulePatch",
    "ScheduleStore",
    "Scheduler",
    "Trigger",
    "TriggerRecord",
]
