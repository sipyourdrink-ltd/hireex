"""Discovery run lifecycle, limits, usage, and event contracts.

A discovery run is a bounded, per-user unit of work. This module is the single
source of truth for which status changes are legal, how usage is compared with
the declared limits, and what a repository must expose. It is pure: it performs
no I/O, chooses no clock, and never calls a model or provider.

The persistence layer in :mod:`app.tables.discovery` enforces the same rules
transactionally under row-level security and stores every accepted change as an
append-only, per-run sequenced event.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal, Protocol
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

RunStatus = Literal[
    "queued",
    "active",
    "paused",
    "completed",
    "stopped_by_user",
    "limit_reached",
    "failed",
]
StopActor = Literal["user", "system", "limit", "admin"]
EventKind = Literal[
    "created",
    "transitioned",
    "heartbeat",
    "usage",
    "limit_reached",
    "reclaimed",
]
EventSeverity = Literal["info", "warning", "error"]
LimitDimension = Literal["time", "network", "tokens"]

RUN_STATUSES: tuple[RunStatus, ...] = (
    "queued",
    "active",
    "paused",
    "completed",
    "stopped_by_user",
    "limit_reached",
    "failed",
)
TERMINAL_RUN_STATUSES: frozenset[RunStatus] = frozenset(
    {"completed", "stopped_by_user", "limit_reached", "failed"}
)
OPEN_RUN_STATUSES: frozenset[RunStatus] = frozenset({"queued", "active", "paused"})

TRANSITIONS: dict[RunStatus, frozenset[RunStatus]] = {
    "queued": frozenset({"active", "stopped_by_user", "failed"}),
    "active": frozenset(
        {"paused", "completed", "stopped_by_user", "limit_reached", "failed"}
    ),
    "paused": frozenset({"active", "stopped_by_user", "failed"}),
    "completed": frozenset(),
    "stopped_by_user": frozenset(),
    "limit_reached": frozenset(),
    "failed": frozenset(),
}

MAX_WALL_SECONDS = 7 * 24 * 60 * 60
MAX_NETWORK_CALLS = 1_000_000
MAX_TOKENS = 100_000_000
MAX_REASON_LENGTH = 500
MAX_MESSAGE_LENGTH = 500

DEFAULT_MAX_WALL_SECONDS = 60 * 60
DEFAULT_MAX_NETWORK_CALLS = 500
DEFAULT_MAX_TOKENS = 200_000


class InvalidTransition(ValueError):
    """A requested status change is not part of the lifecycle."""

    def __init__(self, current: str, target: str) -> None:
        super().__init__(f"run status {current!r} cannot become {target!r}")
        self.current = current
        self.target = target


def is_terminal(status: RunStatus) -> bool:
    return status in TERMINAL_RUN_STATUSES


def can_transition(current: RunStatus, target: RunStatus) -> bool:
    return target in TRANSITIONS.get(current, frozenset())


def assert_transition(current: RunStatus, target: RunStatus) -> None:
    if not can_transition(current, target):
        raise InvalidTransition(current, target)


def _aware(value: datetime, name: str) -> datetime:
    if value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware")
    return value.astimezone(UTC)


class RunLimits(BaseModel):
    """Bounded ceilings applied to one run.

    Zero is meaningful for call and token limits: no work of that kind may be
    performed. Wall time must allow at least one second.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    max_wall_seconds: int = Field(
        default=DEFAULT_MAX_WALL_SECONDS, ge=1, le=MAX_WALL_SECONDS
    )
    max_network_calls: int = Field(
        default=DEFAULT_MAX_NETWORK_CALLS, ge=0, le=MAX_NETWORK_CALLS
    )
    max_tokens: int = Field(default=DEFAULT_MAX_TOKENS, ge=0, le=MAX_TOKENS)


class RunUsage(BaseModel):
    """Counters observed for one run at a single instant."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    wall_seconds: float = Field(default=0.0, ge=0.0, le=float(MAX_WALL_SECONDS))
    network_calls: int = Field(default=0, ge=0, le=MAX_NETWORK_CALLS)
    tokens: int = Field(default=0, ge=0, le=MAX_TOKENS)


def limit_breach(limits: RunLimits, usage: RunUsage) -> LimitDimension | None:
    """Return the first exhausted dimension, in time/network/token order."""

    if usage.wall_seconds >= limits.max_wall_seconds:
        return "time"
    if usage.network_calls >= limits.max_network_calls:
        return "network"
    if usage.tokens >= limits.max_tokens:
        return "tokens"
    return None


class DiscoveryRun(BaseModel):
    """One run as the repository reports it to callers."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: UUID
    user_id: UUID
    status: RunStatus
    limits: RunLimits
    usage: RunUsage
    stop_actor: StopActor | None = None
    stop_reason: str | None = Field(default=None, max_length=MAX_REASON_LENGTH)
    created_at: datetime
    updated_at: datetime
    started_at: datetime | None = None
    activated_at: datetime | None = None
    paused_at: datetime | None = None
    stopped_at: datetime | None = None
    completed_at: datetime | None = None
    heartbeat_at: datetime | None = None
    lease_expires_at: datetime | None = None

    @field_validator(
        "created_at",
        "updated_at",
        "started_at",
        "activated_at",
        "paused_at",
        "stopped_at",
        "completed_at",
        "heartbeat_at",
        "lease_expires_at",
    )
    @classmethod
    def _utc(cls, value: datetime | None, info: object) -> datetime | None:
        if value is None:
            return None
        name = getattr(info, "field_name", "timestamp")
        return _aware(value, name)


class RunEvent(BaseModel):
    """One append-only, per-run sequenced change."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    run_id: UUID
    user_id: UUID
    sequence: int = Field(ge=1)
    kind: EventKind
    severity: EventSeverity
    from_status: RunStatus | None = None
    to_status: RunStatus | None = None
    actor: StopActor | None = None
    message: str | None = Field(default=None, max_length=MAX_MESSAGE_LENGTH)
    details: dict[str, object] = Field(default_factory=dict)
    created_at: datetime

    @field_validator("created_at")
    @classmethod
    def _utc(cls, value: datetime) -> datetime:
        return _aware(value, "created_at")


class DiscoveryRepository(Protocol):
    """Async persistence boundary consumed by the discovery worker.

    Implementations bind a database session; the protocol keeps the worker and
    the pure state machine independent of SQLAlchemy.
    """

    async def start_run(
        self,
        user_id: UUID,
        *,
        limits: RunLimits | None = None,
        now: datetime | None = None,
    ) -> DiscoveryRun: ...

    async def get_run(self, user_id: UUID, run_id: UUID) -> DiscoveryRun | None: ...

    async def activate_run(
        self,
        user_id: UUID,
        run_id: UUID,
        *,
        now: datetime | None = None,
        lease_seconds: int | None = None,
    ) -> DiscoveryRun: ...

    async def pause_run(
        self, user_id: UUID, run_id: UUID, *, now: datetime | None = None
    ) -> DiscoveryRun: ...

    async def complete_run(
        self, user_id: UUID, run_id: UUID, *, now: datetime | None = None
    ) -> DiscoveryRun: ...

    async def stop_run(
        self,
        user_id: UUID,
        run_id: UUID,
        *,
        actor: StopActor = "user",
        reason: str | None = None,
        now: datetime | None = None,
    ) -> DiscoveryRun: ...

    async def fail_run(
        self,
        user_id: UUID,
        run_id: UUID,
        *,
        reason: str | None = None,
        now: datetime | None = None,
    ) -> DiscoveryRun: ...

    async def heartbeat(
        self,
        user_id: UUID,
        run_id: UUID,
        *,
        now: datetime | None = None,
        lease_seconds: int | None = None,
    ) -> DiscoveryRun: ...

    async def record_usage(
        self,
        user_id: UUID,
        run_id: UUID,
        *,
        network_calls: int = 0,
        tokens: int = 0,
        now: datetime | None = None,
        lease_seconds: int | None = None,
    ) -> DiscoveryRun: ...

    async def reclaim_expired_leases(
        self, *, now: datetime | None = None
    ) -> list[UUID]: ...

    async def list_events(self, user_id: UUID, run_id: UUID) -> list[RunEvent]: ...
