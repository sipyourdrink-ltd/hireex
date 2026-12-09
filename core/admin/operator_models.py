"""SQLModel tables for the operator and admin console.

Tables:
- ``operator_model_config``: singleton operator-only model check config & last result.
- ``background_job_controls``: per-task enabled/disabled state and running guard.
- ``operator_invites``: expirable, withdrawable copyable-link/email invitations.
- ``user_admin_states``: deactivation and undo-window deletion lifecycle per user.
- ``discovery_control_state``: singleton service-wide discovery pause/resume switch.
- ``discovery_source_failures``: sanitized per-source failure records for cross-user grouping.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID, uuid4

import sqlalchemy as sa
from sqlalchemy import CheckConstraint, Index
from sqlmodel import Column, Field, SQLModel


class OperatorModelConfig(SQLModel, table=True):
    """Singleton operator model check configuration and last check outcome.

    Never stores or reads any end-user's API key; holds only what the operator
    explicitly saves for operator health checks.
    """

    __tablename__ = "operator_model_config"
    __table_args__ = (
        CheckConstraint(
            "provider IN ('local', 'openai_compatible')",
            name="ck_operator_model_config_provider",
        ),
    )

    id: int = Field(default=1, primary_key=True)
    provider: str = Field(
        default="local",
        sa_column=Column(sa.String(32), nullable=False),
    )
    base_url: str = Field(
        default="",
        sa_column=Column(sa.String(500), nullable=False),
    )
    model: str = Field(
        default="",
        sa_column=Column(sa.String(200), nullable=False),
    )
    api_key: str | None = Field(
        default=None,
        sa_column=Column(sa.Text(), nullable=True),
    )
    last_checked_at: datetime | None = Field(
        default=None,
        sa_column=Column(sa.DateTime(timezone=True), nullable=True),
    )
    last_check_ok: bool | None = Field(
        default=None,
        sa_column=Column(sa.Boolean(), nullable=True),
    )
    last_check_latency_ms: int | None = Field(
        default=None,
        sa_column=Column(sa.Integer(), nullable=True),
    )
    last_check_reply: str | None = Field(
        default=None,
        sa_column=Column(sa.String(500), nullable=True),
    )
    last_check_message: str | None = Field(
        default=None,
        sa_column=Column(sa.String(500), nullable=True),
    )
    updated_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_column=Column(sa.DateTime(timezone=True), nullable=False),
    )


class BackgroundJobControl(SQLModel, table=True):
    """Enable/disable toggle and overlap guard for each scheduled job."""

    __tablename__ = "background_job_controls"

    task_id: str = Field(
        sa_column=Column(sa.String(64), primary_key=True),
    )
    enabled: bool = Field(default=True, nullable=False)
    running_since: datetime | None = Field(
        default=None,
        sa_column=Column(sa.DateTime(timezone=True), nullable=True),
    )
    updated_by: UUID | None = Field(
        default=None,
        sa_column=Column(sa.Uuid(), nullable=True),
    )
    updated_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_column=Column(sa.DateTime(timezone=True), nullable=False),
    )


class OperatorInvite(SQLModel, table=True):
    """Copyable-link or e-mail invitation with expiry and withdrawal."""

    __tablename__ = "operator_invites"
    __table_args__ = (
        Index("idx_operator_invites_email", "email"),
        Index("idx_operator_invites_status", "status", "expires_at"),
        CheckConstraint(
            "status IN ('pending', 'accepted', 'withdrawn', 'expired')",
            name="ck_operator_invites_status",
        ),
    )

    id: UUID = Field(
        default_factory=uuid4,
        sa_column=Column(sa.Uuid(), primary_key=True),
    )
    email: str = Field(
        sa_column=Column(sa.String(320), nullable=False),
    )
    token: str = Field(
        sa_column=Column(sa.String(128), nullable=False, unique=True),
    )
    status: str = Field(
        default="pending",
        sa_column=Column(sa.String(32), nullable=False),
    )
    expires_at: datetime = Field(
        sa_column=Column(sa.DateTime(timezone=True), nullable=False),
    )
    sent_via_email: bool = Field(default=False, nullable=False)
    created_by: UUID | None = Field(
        default=None,
        sa_column=Column(sa.Uuid(), nullable=True),
    )
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_column=Column(sa.DateTime(timezone=True), nullable=False),
    )
    withdrawn_at: datetime | None = Field(
        default=None,
        sa_column=Column(sa.DateTime(timezone=True), nullable=True),
    )


class UserAdminState(SQLModel, table=True):
    """Per-user operator lifecycle state (deactivation and undo-window deletion)."""

    __tablename__ = "user_admin_states"
    __table_args__ = (
        Index("idx_user_admin_states_delete_after", "delete_after_at"),
    )

    user_id: UUID = Field(
        sa_column=Column(
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            primary_key=True,
        ),
    )
    deactivated_at: datetime | None = Field(
        default=None,
        sa_column=Column(sa.DateTime(timezone=True), nullable=True),
    )
    pending_delete_at: datetime | None = Field(
        default=None,
        sa_column=Column(sa.DateTime(timezone=True), nullable=True),
    )
    delete_after_at: datetime | None = Field(
        default=None,
        sa_column=Column(sa.DateTime(timezone=True), nullable=True),
    )
    delete_undo_seconds: int | None = Field(
        default=None,
        sa_column=Column(sa.Integer(), nullable=True),
    )
    paused_schedule_was_enabled: bool = Field(default=False, nullable=False)
    updated_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_column=Column(sa.DateTime(timezone=True), nullable=False),
    )


class DiscoveryControlState(SQLModel, table=True):
    """Singleton service-wide pause/resume control for starting new discovery runs."""

    __tablename__ = "discovery_control_state"

    id: int = Field(default=1, primary_key=True)
    paused: bool = Field(default=False, nullable=False)
    paused_at: datetime | None = Field(
        default=None,
        sa_column=Column(sa.DateTime(timezone=True), nullable=True),
    )
    paused_by: UUID | None = Field(
        default=None,
        sa_column=Column(sa.Uuid(), nullable=True),
    )
    pause_reason: str | None = Field(
        default=None,
        sa_column=Column(sa.String(300), nullable=True),
    )
    updated_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_column=Column(sa.DateTime(timezone=True), nullable=False),
    )


class DiscoverySourceFailure(SQLModel, table=True):
    """Sanitized source-level failure record for cross-user source health grouping."""

    __tablename__ = "discovery_source_failures"
    __table_args__ = (
        Index(
            "idx_discovery_source_failures_source_time",
            "source_name",
            sa.desc("occurred_at"),
        ),
        Index(
            "idx_discovery_source_failures_user_time",
            "user_id",
            sa.desc("occurred_at"),
        ),
    )

    id: int | None = Field(
        default=None,
        sa_column=Column(sa.Integer(), primary_key=True, autoincrement=True),
    )
    attempt_id: UUID = Field(
        sa_column=Column(
            sa.Uuid(),
            sa.ForeignKey("discovery_attempts.id", ondelete="CASCADE"),
            nullable=False,
        ),
    )
    user_id: UUID = Field(
        sa_column=Column(
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
    )
    source_name: str = Field(
        sa_column=Column(sa.String(64), nullable=False),
    )
    source_label: str = Field(
        sa_column=Column(sa.String(128), nullable=False),
    )
    error_category: str = Field(
        sa_column=Column(sa.String(64), nullable=False),
    )
    message: str = Field(
        sa_column=Column(sa.String(300), nullable=False),
    )
    occurred_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_column=Column(sa.DateTime(timezone=True), nullable=False),
    )


__all__ = [
    "BackgroundJobControl",
    "DiscoveryControlState",
    "DiscoverySourceFailure",
    "OperatorInvite",
    "OperatorModelConfig",
    "UserAdminState",
]
