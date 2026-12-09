"""SQLModel tables and enums for discovery-agent runs.

Tables:
- ``discovery_schedules``: per-user schedule cadence and default attempt limits.
- ``discovery_attempts``: one row per discovery attempt, indexed for years of
  history per user (newest-first paging and outcome filtering) and global admin
  inspection.
- ``discovery_attempt_events``: ordered, timestamped log entries for an attempt.
"""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Any
from uuid import UUID, uuid4

import sqlalchemy as sa
from sqlalchemy import CheckConstraint, Index, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Column, Field, SQLModel


class AttemptPhase(StrEnum):
    """Lifecycle phase / terminal outcome of a discovery attempt."""

    QUEUED = "queued"
    ACTIVE = "active"
    COMPLETED = "completed"
    STOPPED_BY_USER = "stopped_by_user"
    LIMIT_REACHED = "limit_reached"
    FAILED = "failed"


TERMINAL_PHASES: frozenset[str] = frozenset(
    {
        AttemptPhase.COMPLETED.value,
        AttemptPhase.STOPPED_BY_USER.value,
        AttemptPhase.LIMIT_REACHED.value,
        AttemptPhase.FAILED.value,
    }
)

INFLIGHT_PHASES: frozenset[str] = frozenset(
    {
        AttemptPhase.QUEUED.value,
        AttemptPhase.ACTIVE.value,
    }
)


class LimitKind(StrEnum):
    """Which configured attempt bound terminated a run."""

    TIME = "time"
    NETWORK = "network"
    TOKENS = "tokens"


class TriggerKind(StrEnum):
    """How a discovery attempt was initiated."""

    MANUAL = "manual"
    SCHEDULED = "scheduled"
    TRIAGE_REFRESH = "triage_refresh"
    ADMIN_COLLECT = "admin_collect"


class EventLevel(StrEnum):
    """Severity of a human-readable attempt log entry."""

    INFO = "info"
    WARNING = "warning"
    ERROR = "error"


_JSON_VARIANT = sa.JSON().with_variant(JSONB(), "postgresql")


class DiscoverySchedule(SQLModel, table=True):
    """Per-user schedule and default bounds for discovery attempts."""

    __tablename__ = "discovery_schedules"
    __table_args__ = (
        Index(
            "idx_discovery_schedules_due",
            "enabled",
            "next_due_at",
        ),
        CheckConstraint(
            "cadence_minutes >= 15 AND cadence_minutes <= 10080",
            name="ck_discovery_schedules_cadence",
        ),
        CheckConstraint(
            "max_duration_seconds >= 10 AND max_duration_seconds <= 14400",
            name="ck_discovery_schedules_duration",
        ),
        CheckConstraint(
            "max_network_requests >= 1 AND max_network_requests <= 10000",
            name="ck_discovery_schedules_network",
        ),
        CheckConstraint(
            "max_model_tokens >= 0 AND max_model_tokens <= 5000000",
            name="ck_discovery_schedules_tokens",
        ),
    )

    user_id: UUID = Field(
        sa_column=Column(
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            primary_key=True,
        ),
    )
    enabled: bool = Field(default=False, nullable=False)
    cadence_minutes: int = Field(default=360, nullable=False)
    max_duration_seconds: int = Field(default=300, nullable=False)
    max_network_requests: int = Field(default=100, nullable=False)
    max_model_tokens: int = Field(default=50_000, nullable=False)
    next_due_at: datetime | None = Field(
        default=None,
        sa_column=Column(sa.DateTime(timezone=True), nullable=True),
    )
    updated_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_column=Column(sa.DateTime(timezone=True), nullable=False),
    )


class DiscoveryAttempt(SQLModel, table=True):
    """Record of a single discovery-agent attempt."""

    __tablename__ = "discovery_attempts"
    __table_args__ = (
        # Years of attempts per user: newest-first paging + outcome filter.
        Index(
            "idx_discovery_attempts_user_queued",
            "user_id",
            sa.desc("queued_at"),
            sa.desc("id"),
        ),
        Index(
            "idx_discovery_attempts_user_phase_queued",
            "user_id",
            "phase",
            sa.desc("queued_at"),
            sa.desc("id"),
        ),
        # Admin cross-user browsing and worker queue scanning.
        Index(
            "idx_discovery_attempts_queued_global",
            sa.desc("queued_at"),
            sa.desc("id"),
        ),
        Index(
            "idx_discovery_attempts_phase_global",
            "phase",
            sa.desc("queued_at"),
            sa.desc("id"),
        ),
        Index(
            "idx_discovery_attempts_inflight_user",
            "user_id",
            unique=True,
            postgresql_where=text("phase IN ('queued', 'active')"),
            sqlite_where=text("phase IN ('queued', 'active')"),
        ),
        Index(
            "idx_discovery_attempts_active_lease",
            "lease_expires_at",
            postgresql_where=text("phase = 'active'"),
            sqlite_where=text("phase = 'active'"),
        ),
        CheckConstraint(
            "phase IN ('queued', 'active', 'completed', 'stopped_by_user', 'limit_reached', 'failed')",
            name="ck_discovery_attempts_phase",
        ),
        CheckConstraint(
            "trigger_kind IN ('manual', 'scheduled', 'triage_refresh', 'admin_collect')",
            name="ck_discovery_attempts_trigger",
        ),
        CheckConstraint(
            "limit_hit IS NULL OR limit_hit IN ('time', 'network', 'tokens')",
            name="ck_discovery_attempts_limit_hit",
        ),
        CheckConstraint(
            "stop_actor_role IS NULL OR stop_actor_role IN ('user', 'admin')",
            name="ck_discovery_attempts_stop_role",
        ),
    )

    id: UUID = Field(
        default_factory=uuid4,
        sa_column=Column(sa.Uuid(), primary_key=True),
    )
    user_id: UUID = Field(
        sa_column=Column(
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
    )
    trigger_kind: str = Field(
        default=TriggerKind.MANUAL.value,
        sa_column=Column(sa.String(32), nullable=False),
    )
    phase: str = Field(
        default=AttemptPhase.QUEUED.value,
        sa_column=Column(sa.String(32), nullable=False),
    )
    outcome_reason: str | None = Field(
        default=None,
        sa_column=Column(sa.String(500), nullable=True),
    )
    limit_hit: str | None = Field(
        default=None,
        sa_column=Column(sa.String(16), nullable=True),
    )

    # Stop metadata (item 3 & item 8).
    stop_requested_at: datetime | None = Field(
        default=None,
        sa_column=Column(sa.DateTime(timezone=True), nullable=True),
    )
    stop_requested_by: UUID | None = Field(
        default=None,
        sa_column=Column(sa.Uuid(), nullable=True),
    )
    stop_actor_role: str | None = Field(
        default=None,
        sa_column=Column(sa.String(16), nullable=True),
    )

    # Timestamps (item 2).
    queued_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_column=Column(sa.DateTime(timezone=True), nullable=False),
    )
    started_at: datetime | None = Field(
        default=None,
        sa_column=Column(sa.DateTime(timezone=True), nullable=True),
    )
    heartbeat_at: datetime | None = Field(
        default=None,
        sa_column=Column(sa.DateTime(timezone=True), nullable=True),
    )
    lease_expires_at: datetime | None = Field(
        default=None,
        sa_column=Column(sa.DateTime(timezone=True), nullable=True),
    )
    finished_at: datetime | None = Field(
        default=None,
        sa_column=Column(sa.DateTime(timezone=True), nullable=True),
    )

    # Bounds snapshotted when attempt was created (item 4).
    limit_duration_seconds: int = Field(default=300, nullable=False)
    limit_network_requests: int = Field(default=100, nullable=False)
    limit_model_tokens: int = Field(default=50_000, nullable=False)

    # Activity & resource usage counters (item 5).
    sources_checked: int = Field(default=0, nullable=False)
    postings_found: int = Field(default=0, nullable=False)
    postings_new: int = Field(default=0, nullable=False)
    elapsed_seconds: float = Field(default=0.0, nullable=False)
    network_requests_used: int = Field(default=0, nullable=False)
    model_tokens_used: int = Field(default=0, nullable=False)


class DiscoveryAttemptEvent(SQLModel, table=True):
    """Time-ordered, human-readable log entry for one discovery attempt."""

    __tablename__ = "discovery_attempt_events"
    __table_args__ = (
        UniqueConstraint(
            "attempt_id",
            "seq",
            name="uq_discovery_attempt_events_attempt_seq",
        ),
        Index(
            "idx_discovery_attempt_events_attempt_seq",
            "attempt_id",
            "seq",
        ),
        CheckConstraint(
            "severity IN ('info', 'warning', 'error')",
            name="ck_discovery_attempt_events_severity",
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    attempt_id: UUID = Field(
        sa_column=Column(
            sa.Uuid(),
            sa.ForeignKey("discovery_attempts.id", ondelete="CASCADE"),
            nullable=False,
        ),
    )
    seq: int = Field(nullable=False)
    occurred_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_column=Column(sa.DateTime(timezone=True), nullable=False),
    )
    severity: str = Field(
        default=EventLevel.INFO.value,
        sa_column=Column(sa.String(16), nullable=False),
    )
    message: str = Field(
        sa_column=Column(sa.String(1000), nullable=False),
    )
    details_json: dict[str, Any] | None = Field(
        default=None,
        sa_column=Column(_JSON_VARIANT, nullable=True),
    )
