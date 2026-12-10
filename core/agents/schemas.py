"""Pydantic v2 DTOs for the discovery agent (A-01).

Used at LLM/API boundaries. No SQLModel inheritance, no ORM behaviour.
Strict config: ``extra="forbid"`` so stray keys from LLM outputs fail
fast instead of silently dropping. The :class:`JobPostingOutput` DTO
mirrors blueprint §10's output contract.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from core.agents.models import (
    CompanyStatus,
    JobPostingStatus,
    JobWorkType,
    ProbeKind,
    QueryChannel,
    QueryIntent,
)


class CompanyDTO(BaseModel):
    """Boundary DTO for :class:`AgentCompany`."""

    model_config = ConfigDict(extra="forbid")

    uuid: UUID
    name_canonical: str = Field(min_length=1, max_length=300)
    domain: str = Field(min_length=1, max_length=255)
    aliases: list[str] = Field(default_factory=list)
    ats: dict[str, Any] = Field(default_factory=dict)
    careers_url: str | None = Field(default=None, max_length=2000)
    discovered_via: str | None = Field(default=None, max_length=100)
    hiring_probability: float = Field(ge=0.0, le=1.0)
    status: CompanyStatus
    first_seen_ts: datetime
    last_probed_ts: datetime | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("domain", mode="before")
    @classmethod
    def _lower_domain(cls, v: Any) -> Any:
        """Lowercase/trim so DTO and DB use the same dedup key."""
        if isinstance(v, str):
            return v.strip().lower()
        return v


class SignalDTO(BaseModel):
    """Boundary DTO for :class:`AgentSignal`."""

    model_config = ConfigDict(extra="forbid")

    uuid: UUID
    source_channel: str = Field(min_length=1, max_length=64)
    raw_text: str = Field(min_length=1)
    url: str | None = Field(default=None, max_length=2000)
    entity_mentions: list[dict[str, Any]] = Field(default_factory=list)
    signal_strength: float = Field(ge=0.0, le=1.0)
    observed_ts: datetime
    consumed_ts: datetime | None = None
    session_id: UUID | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class JobPostingProvenanceDTO(BaseModel):
    """Structured shape for the ``provenance`` JSONB column."""

    model_config = ConfigDict(extra="forbid")

    query_id: UUID | None = None
    signal_ids: list[UUID] = Field(default_factory=list)
    probe_ids: list[UUID] = Field(default_factory=list)


class JobPostingDTO(BaseModel):
    """Boundary DTO for :class:`AgentJobPosting`."""

    model_config = ConfigDict(extra="forbid")

    uuid: UUID
    company: CompanyDTO
    external_id: str = Field(min_length=1, max_length=200)
    source_channel: str = Field(min_length=1, max_length=64)
    role_title: str = Field(min_length=1, max_length=500)
    role_location: str | None = Field(default=None, max_length=300)
    work_type: JobWorkType = JobWorkType.UNKNOWN
    description_text: str | None = None
    apply_url: str = Field(min_length=1, max_length=2000)
    posted_date: datetime | None = None
    first_seen_ts: datetime
    last_verified_ts: datetime | None = None
    promoted_ts: datetime | None = None
    status: JobPostingStatus = JobPostingStatus.LIVE
    duplicate_of: UUID | None = None
    session_id: UUID | None = None
    provenance: JobPostingProvenanceDTO = Field(
        default_factory=JobPostingProvenanceDTO,
    )
    metadata: dict[str, Any] = Field(default_factory=dict)


class QueryDTO(BaseModel):
    """Boundary DTO for :class:`AgentQuery`."""

    model_config = ConfigDict(extra="forbid")

    uuid: UUID
    text: str = Field(min_length=1, max_length=500)
    intent: QueryIntent
    channel: QueryChannel
    fired_ts: datetime | None = None
    yield_count: int = Field(default=0, ge=0)
    cost_decay: float = Field(default=1.0, ge=0.0, le=1.0)
    session_id: UUID | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class ProbeDTO(BaseModel):
    """Boundary DTO for :class:`AgentProbe`."""

    model_config = ConfigDict(extra="forbid")

    uuid: UUID
    kind: ProbeKind
    input_hash: str = Field(min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$")
    output: dict[str, Any]
    token_cost: int = Field(default=0, ge=0)
    duration_ms: int = Field(default=0, ge=0)
    model_used: str | None = Field(default=None, max_length=100)
    session_id: UUID | None = None
    ts: datetime


class AuditEntryDTO(BaseModel):
    """Boundary DTO for :class:`AgentAuditEntry` (blueprint §11)."""

    model_config = ConfigDict(extra="forbid")

    uuid: UUID
    ts: datetime
    event: str = Field(min_length=1, max_length=64)
    inputs_hash: str = Field(
        min_length=64,
        max_length=64,
        pattern=r"^[0-9a-f]{64}$",
    )
    outputs_hash: str | None = Field(
        default=None,
        pattern=r"^[0-9a-f]{64}$",
    )
    prev_hash: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    entry_hash: str = Field(
        min_length=64,
        max_length=64,
        pattern=r"^[0-9a-f]{64}$",
    )
    ref_ids: dict[str, Any] = Field(default_factory=dict)
    notes: str | None = None
    session_id: UUID | None = None


class SignalChannelDTO(BaseModel):
    """Boundary DTO for :class:`AgentSignalChannel`."""

    model_config = ConfigDict(extra="forbid")

    uuid: UUID
    kind: str = Field(min_length=1, max_length=64)
    poll_freq_seconds: int = Field(ge=60)
    last_fired_ts: datetime | None = None
    last_observed_count: int = Field(default=0, ge=0)
    enabled: bool = True
    config: dict[str, Any] = Field(default_factory=dict)


class JobPostingOutput(BaseModel):
    """Blueprint §10 output-contract shape emitted by the coordinator.

    Flatter than :class:`JobPostingDTO` — fields match the JSON Lines
    schema the agent hands off to downstream consumers, after 2-layer
    dedup and relevance gating.
    """

    model_config = ConfigDict(extra="forbid")

    uuid: UUID
    company_domain: str = Field(min_length=1, max_length=255)
    company_name: str = Field(min_length=1, max_length=300)
    external_id: str = Field(min_length=1, max_length=200)
    source_channel: str = Field(min_length=1, max_length=64)
    role_title: str = Field(min_length=1, max_length=500)
    role_location: str | None = Field(default=None, max_length=300)
    work_type: JobWorkType = JobWorkType.UNKNOWN
    description_text: str | None = None
    apply_url: str = Field(min_length=1, max_length=2000)
    posted_date: datetime | None = None
    first_seen_ts: datetime
    last_verified_ts: datetime | None = None
    status: JobPostingStatus = JobPostingStatus.LIVE
    provenance: JobPostingProvenanceDTO = Field(
        default_factory=JobPostingProvenanceDTO,
    )


__all__ = [
    "AuditEntryDTO",
    "CompanyDTO",
    "JobPostingDTO",
    "JobPostingOutput",
    "JobPostingProvenanceDTO",
    "ProbeDTO",
    "QueryDTO",
    "SignalChannelDTO",
    "SignalDTO",
]
