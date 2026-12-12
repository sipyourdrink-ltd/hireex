"""The settings document's optional pack subscription."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from domain.packs.index import Fingerprint, HttpsUrl, ScopeSelection


class PackSubscriptionConfig(ScopeSelection):
    index_url: HttpsUrl
    interval_hours: Annotated[int, Field(ge=1, le=24 * 365)] | None = None


class PackSubscriptionStatus(BaseModel):
    model_config = ConfigDict(extra="forbid")

    config: PackSubscriptionConfig
    pinned_publisher_key: Fingerprint | None = None
    pending_publisher_key: Fingerprint | None = None
    pending_preview_id: UUID | None = None
    last_success_at: AwareDatetime | None = None
    last_attempt_at: AwareDatetime | None = None
    last_error: str | None = None
    paused: bool = False


class PackSubscription(PackSubscriptionStatus):
    managed_boards: dict[str, list[str]] = Field(default_factory=dict)
    managed_source_flags: list[str] = Field(default_factory=list)
    managed_job_ids: list[UUID] = Field(default_factory=list)
