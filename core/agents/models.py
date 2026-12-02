"""SQLModel table classes for the autonomous-discovery agent (A-01).

Seven ``agent_*`` tables mirror blueprint §1 nodes: Company, Signal,
JobPosting, Query, Probe, AuditEntry, plus a SignalChannel registry.
Every §1.3 invariant is enforced at the DB level (unique indexes, CHECK
constraints, append-only triggers installed by the migration).

``metadata`` is reserved by SQLAlchemy declarative classes, so tables
that expose a Postgres ``metadata JSONB`` column surface it through a
Python attribute named ``meta_`` mapped via ``Column("metadata", ...)``.
Pydantic DTOs in :mod:`core.agents.schemas` use the plain ``metadata``
name because pydantic has no such reservation.

File > 400 LOC: seven cohesive SQLModel classes stay co-located so the
``agent_*`` schema reads as one unit. Splitting by table would fragment
the FK + CHECK invariants that reference each other.
"""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Any
from uuid import UUID, uuid4

from pgvector.sqlalchemy import Vector
from pydantic import field_validator
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import (
    JSONB,
    TIMESTAMP,
    UUID as PGUUID,
)
from sqlmodel import Field, SQLModel


class CompanyStatus(StrEnum):
    """Lifecycle of an ``agent_companies`` row."""

    TRACKED = "tracked"
    DORMANT = "dormant"
    DEAD = "dead"


class JobPostingStatus(StrEnum):
    """Lifecycle of an ``agent_job_postings`` row."""

    LIVE = "live"
    STALE = "stale"
    CLOSED = "closed"
    NOT_FOUND = "404"


class JobWorkType(StrEnum):
    """Work arrangement for an ``agent_job_postings`` row."""

    REMOTE = "remote"
    HYBRID = "hybrid"
    ONSITE = "onsite"
    UNKNOWN = "unknown"


class QueryIntent(StrEnum):
    """Intent tag for an ``agent_queries`` row."""

    SEED = "seed"
    EXPANSION_PROBE = "expansion_probe"
    RECOVERY = "recovery"


class QueryChannel(StrEnum):
    """Channel that an ``agent_queries`` row is fired against.

    Mirrors the ``ck_agent_queries_channel`` CHECK constraint, which
    still admits historical channel values so existing rows load. Only
    ``google`` / ``duckduckgo`` (the web-search tool) are fired today.
    """

    GOOGLE = "google"
    LINKEDIN = "linkedin"
    DUCKDUCKGO = "duckduckgo"
    HN = "hn"
    TWITTER = "twitter"
    GREENHOUSE = "greenhouse"
    LEVER = "lever"


class ProbeKind(StrEnum):
    """Kinds of cached LLM probe for the ``agent_probes`` row."""

    EXTRACT_CUSTOM_HTML = "extract_custom_html"
    CLASSIFY_SIGNAL = "classify_signal"
    RELEVANCE_GATE = "relevance_gate"
    BOOT_DECOMPOSITION = "boot_decomposition"


def _utcnow() -> datetime:
    """Return timezone-aware UTC ``datetime`` for default_factory."""
    return datetime.now(UTC)


def _ensure_tz(v: Any) -> Any:
    """Coerce naive ``datetime`` to UTC; pass ``None`` and aware values through."""
    if v is None:
        return None
    if isinstance(v, datetime) and v.tzinfo is None:
        return v.replace(tzinfo=UTC)
    return v


class AgentCompany(SQLModel, table=True):
    """Company node — primary hub of the discovery graph.

    Dedup key is ``domain`` (lowercased). Fuzzy-name collisions stay as
    separate rows until a domain-level signal merges them.
    """

    __tablename__ = "agent_companies"
    __table_args__ = (
        Index("idx_agent_companies_domain", "domain", unique=True),
        Index("idx_agent_companies_status", "status"),
        Index("idx_agent_companies_last_probed", "last_probed_ts"),
        CheckConstraint(
            "hiring_probability >= 0.0 AND hiring_probability <= 1.0",
            name="ck_agent_companies_hiring_prob",
        ),
        CheckConstraint(
            "status IN ('tracked', 'dormant', 'dead')",
            name="ck_agent_companies_status",
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    uuid: UUID = Field(
        default_factory=uuid4,
        sa_column=Column(PGUUID(as_uuid=True), unique=True, nullable=False),
    )
    name_canonical: str = Field(max_length=300)
    domain: str = Field(max_length=255)
    aliases: list[str] = Field(
        default_factory=list,
        sa_column=Column(JSONB, nullable=False, server_default="[]"),
    )
    ats: dict[str, Any] = Field(
        default_factory=dict,
        sa_column=Column(JSONB, nullable=False, server_default="{}"),
    )
    careers_url: str | None = Field(default=None, max_length=2000)
    discovered_via: str | None = Field(default=None, max_length=100)
    hiring_probability: float = Field(default=0.0, ge=0.0, le=1.0)
    status: CompanyStatus = Field(
        default=CompanyStatus.TRACKED,
        sa_column=Column(String(16), nullable=False, server_default="tracked"),
    )
    first_seen_ts: datetime = Field(
        default_factory=_utcnow,
        sa_column=Column(TIMESTAMP(timezone=True), nullable=False),
    )
    last_probed_ts: datetime | None = Field(
        default=None,
        sa_column=Column(TIMESTAMP(timezone=True)),
    )
    meta_: dict[str, Any] = Field(
        default_factory=dict,
        sa_column=Column("metadata", JSONB, nullable=False, server_default="{}"),
    )
    created_at: datetime = Field(
        default_factory=_utcnow,
        sa_column=Column(TIMESTAMP(timezone=True), nullable=False),
    )
    updated_at: datetime = Field(
        default_factory=_utcnow,
        sa_column=Column(TIMESTAMP(timezone=True), nullable=False),
    )

    @field_validator("domain", mode="before")
    @classmethod
    def _lower_domain(cls, v: str) -> str:
        """Lowercase on write — dedup invariant §1.3.1 depends on it."""
        if not isinstance(v, str) or not v.strip():
            raise ValueError("domain must be a non-empty string")
        return v.strip().lower()

    @field_validator(
        "first_seen_ts",
        "last_probed_ts",
        "created_at",
        "updated_at",
        mode="before",
    )
    @classmethod
    def _tz_aware(cls, v: Any) -> Any:
        """Coerce naive datetimes to UTC."""
        return _ensure_tz(v)


class AgentSignal(SQLModel, table=True):
    """Append-only signal row. Only ``consumed_ts`` may change post-insert.

    Immutability is enforced by the DB trigger installed in the migration;
    this class documents the invariant for readers.
    """

    __tablename__ = "agent_signals"
    __table_args__ = (
        Index("idx_agent_signals_source_channel", "source_channel"),
        Index("idx_agent_signals_observed_ts", "observed_ts"),
        CheckConstraint(
            "signal_strength >= 0.0 AND signal_strength <= 1.0",
            name="ck_agent_signals_strength",
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    uuid: UUID = Field(
        default_factory=uuid4,
        sa_column=Column(PGUUID(as_uuid=True), unique=True, nullable=False),
    )
    source_channel: str = Field(max_length=64)
    raw_text: str = Field(sa_column=Column(Text, nullable=False))
    url: str | None = Field(default=None, max_length=2000)
    entity_mentions: list[dict[str, Any]] = Field(
        default_factory=list,
        sa_column=Column(JSONB, nullable=False, server_default="[]"),
    )
    signal_strength: float = Field(default=0.0, ge=0.0, le=1.0)
    observed_ts: datetime = Field(
        default_factory=_utcnow,
        sa_column=Column(TIMESTAMP(timezone=True), nullable=False),
    )
    consumed_ts: datetime | None = Field(
        default=None,
        sa_column=Column(TIMESTAMP(timezone=True)),
    )
    session_id: UUID | None = Field(
        default=None,
        sa_column=Column(PGUUID(as_uuid=True)),
    )
    meta_: dict[str, Any] = Field(
        default_factory=dict,
        sa_column=Column("metadata", JSONB, nullable=False, server_default="{}"),
    )
    created_at: datetime = Field(
        default_factory=_utcnow,
        sa_column=Column(TIMESTAMP(timezone=True), nullable=False),
    )

    @field_validator("observed_ts", "consumed_ts", "created_at", mode="before")
    @classmethod
    def _tz_aware(cls, v: Any) -> Any:
        """Coerce naive datetimes to UTC."""
        return _ensure_tz(v)


class AgentJobPosting(SQLModel, table=True):
    """Staging buffer for discovered job postings (§10 output contract).

    UNIQUE(source_channel, external_id) enforces §1.3.2. ``duplicate_of``
    points at the canonical row after 2-layer dedup (hash + embedding).
    """

    __tablename__ = "agent_job_postings"
    __table_args__ = (
        UniqueConstraint(
            "source_channel",
            "external_id",
            name="uq_agent_job_postings_src_ext",
        ),
        Index("idx_agent_job_postings_company", "company_id"),
        Index("idx_agent_job_postings_status", "status"),
        Index("idx_agent_job_postings_first_seen", "first_seen_ts"),
        Index("idx_agent_job_postings_duplicate_of", "duplicate_of"),
        CheckConstraint(
            "work_type IN ('remote', 'hybrid', 'onsite', 'unknown')",
            name="ck_agent_job_postings_work_type",
        ),
        CheckConstraint(
            "status IN ('live', 'stale', 'closed', '404')",
            name="ck_agent_job_postings_status",
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    uuid: UUID = Field(
        default_factory=uuid4,
        sa_column=Column(PGUUID(as_uuid=True), unique=True, nullable=False),
    )
    company_id: int = Field(
        sa_column=Column(
            BigInteger,
            ForeignKey("agent_companies.id", ondelete="RESTRICT"),
            nullable=False,
        ),
    )
    external_id: str = Field(max_length=200)
    source_channel: str = Field(max_length=64)
    role_title: str = Field(max_length=500)
    role_location: str | None = Field(default=None, max_length=300)
    work_type: JobWorkType = Field(
        default=JobWorkType.UNKNOWN,
        sa_column=Column(String(16), nullable=False, server_default="unknown"),
    )
    description_text: str | None = Field(
        default=None,
        sa_column=Column(Text),
    )
    apply_url: str = Field(max_length=2000)
    posted_date: datetime | None = Field(
        default=None,
        sa_column=Column(TIMESTAMP(timezone=True)),
    )
    first_seen_ts: datetime = Field(
        default_factory=_utcnow,
        sa_column=Column(TIMESTAMP(timezone=True), nullable=False),
    )
    last_verified_ts: datetime | None = Field(
        default=None,
        sa_column=Column(TIMESTAMP(timezone=True)),
    )
    promoted_ts: datetime | None = Field(
        default=None,
        sa_column=Column(TIMESTAMP(timezone=True)),
    )
    status: JobPostingStatus = Field(
        default=JobPostingStatus.LIVE,
        sa_column=Column(String(16), nullable=False, server_default="live"),
    )
    duplicate_of: int | None = Field(
        default=None,
        sa_column=Column(
            BigInteger,
            ForeignKey("agent_job_postings.id", ondelete="SET NULL"),
        ),
    )
    embedding: list[float] | None = Field(
        default=None,
        sa_column=Column(Vector(384)),
    )
    session_id: UUID | None = Field(
        default=None,
        sa_column=Column(PGUUID(as_uuid=True)),
    )
    provenance: dict[str, Any] = Field(
        default_factory=dict,
        sa_column=Column(JSONB, nullable=False, server_default="{}"),
    )
    meta_: dict[str, Any] = Field(
        default_factory=dict,
        sa_column=Column("metadata", JSONB, nullable=False, server_default="{}"),
    )
    created_at: datetime = Field(
        default_factory=_utcnow,
        sa_column=Column(TIMESTAMP(timezone=True), nullable=False),
    )

    @field_validator(
        "posted_date",
        "first_seen_ts",
        "last_verified_ts",
        "promoted_ts",
        "created_at",
        mode="before",
    )
    @classmethod
    def _tz_aware(cls, v: Any) -> Any:
        """Coerce naive datetimes to UTC."""
        return _ensure_tz(v)


class AgentQuery(SQLModel, table=True):
    """Query row — one per fired search/expansion probe."""

    __tablename__ = "agent_queries"
    __table_args__ = (
        Index("idx_agent_queries_channel", "channel"),
        Index("idx_agent_queries_cost_decay", "cost_decay"),
        CheckConstraint("yield_count >= 0", name="ck_agent_queries_yield_positive"),
        CheckConstraint(
            "cost_decay >= 0.0 AND cost_decay <= 1.0",
            name="ck_agent_queries_cost_decay",
        ),
        CheckConstraint(
            "intent IN ('seed', 'expansion_probe', 'recovery')",
            name="ck_agent_queries_intent",
        ),
        CheckConstraint(
            "channel IN ('google', 'linkedin', 'duckduckgo', 'hn', 'twitter', "
            "'greenhouse', 'lever')",
            name="ck_agent_queries_channel",
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    uuid: UUID = Field(
        default_factory=uuid4,
        sa_column=Column(PGUUID(as_uuid=True), unique=True, nullable=False),
    )
    text: str = Field(max_length=500)
    intent: QueryIntent = Field(
        sa_column=Column(String(32), nullable=False),
    )
    channel: QueryChannel = Field(
        sa_column=Column(String(32), nullable=False),
    )
    fired_ts: datetime | None = Field(
        default=None,
        sa_column=Column(TIMESTAMP(timezone=True)),
    )
    yield_count: int = Field(default=0, ge=0)
    cost_decay: float = Field(default=1.0, ge=0.0, le=1.0)
    session_id: UUID | None = Field(
        default=None,
        sa_column=Column(PGUUID(as_uuid=True)),
    )
    meta_: dict[str, Any] = Field(
        default_factory=dict,
        sa_column=Column("metadata", JSONB, nullable=False, server_default="{}"),
    )
    created_at: datetime = Field(
        default_factory=_utcnow,
        sa_column=Column(TIMESTAMP(timezone=True), nullable=False),
    )
    updated_at: datetime = Field(
        default_factory=_utcnow,
        sa_column=Column(TIMESTAMP(timezone=True), nullable=False),
    )

    @field_validator("fired_ts", "created_at", "updated_at", mode="before")
    @classmethod
    def _tz_aware(cls, v: Any) -> Any:
        """Coerce naive datetimes to UTC."""
        return _ensure_tz(v)


class AgentProbe(SQLModel, table=True):
    """Cached LLM probe — keyed by ``(kind, input_hash)`` per §1.3.5."""

    __tablename__ = "agent_probes"
    __table_args__ = (
        UniqueConstraint(
            "kind",
            "input_hash",
            name="uq_agent_probes_kind_hash",
        ),
        Index("idx_agent_probes_ts", "ts"),
        CheckConstraint(
            "kind IN ('extract_custom_html', 'classify_signal', "
            "'relevance_gate', 'boot_decomposition')",
            name="ck_agent_probes_kind",
        ),
        CheckConstraint("token_cost >= 0", name="ck_agent_probes_token_cost"),
        CheckConstraint("duration_ms >= 0", name="ck_agent_probes_duration"),
    )

    id: int | None = Field(default=None, primary_key=True)
    uuid: UUID = Field(
        default_factory=uuid4,
        sa_column=Column(PGUUID(as_uuid=True), unique=True, nullable=False),
    )
    kind: ProbeKind = Field(
        sa_column=Column(String(32), nullable=False),
    )
    input_hash: str = Field(max_length=64)
    output: dict[str, Any] = Field(
        sa_column=Column(JSONB, nullable=False),
    )
    token_cost: int = Field(default=0, ge=0)
    duration_ms: int = Field(default=0, ge=0)
    model_used: str | None = Field(default=None, max_length=100)
    session_id: UUID | None = Field(
        default=None,
        sa_column=Column(PGUUID(as_uuid=True)),
    )
    ts: datetime = Field(
        default_factory=_utcnow,
        sa_column=Column(TIMESTAMP(timezone=True), nullable=False),
    )

    @field_validator("ts", mode="before")
    @classmethod
    def _tz_aware(cls, v: Any) -> Any:
        """Coerce naive datetimes to UTC."""
        return _ensure_tz(v)


class AgentAuditEntry(SQLModel, table=True):
    """Append-only HMAC-chained audit log (§11 shape).

    The DB trigger installed in the migration rejects updates, deletes,
    and inserts that break the ``prev_hash`` chain. App-side helpers for
    computing / verifying ``entry_hash`` live in :mod:`core.agents.audit`.
    """

    __tablename__ = "agent_audit_entries"
    __table_args__ = (
        Index("idx_agent_audit_entries_ts", "ts"),
        Index("idx_agent_audit_entries_event", "event"),
    )

    id: int | None = Field(default=None, primary_key=True)
    uuid: UUID = Field(
        default_factory=uuid4,
        sa_column=Column(PGUUID(as_uuid=True), unique=True, nullable=False),
    )
    ts: datetime = Field(
        default_factory=_utcnow,
        sa_column=Column(TIMESTAMP(timezone=True), nullable=False),
    )
    event: str = Field(max_length=64)
    inputs_hash: str = Field(max_length=64)
    outputs_hash: str | None = Field(default=None, max_length=64)
    prev_hash: str | None = Field(default=None, max_length=64)
    entry_hash: str = Field(
        max_length=64,
        sa_column=Column(String(64), unique=True, nullable=False),
    )
    ref_ids: dict[str, Any] = Field(
        default_factory=dict,
        sa_column=Column(JSONB, nullable=False, server_default="{}"),
    )
    notes: str | None = Field(default=None, sa_column=Column(Text))
    session_id: UUID | None = Field(
        default=None,
        sa_column=Column(PGUUID(as_uuid=True)),
    )

    @field_validator("ts", mode="before")
    @classmethod
    def _tz_aware(cls, v: Any) -> Any:
        """Coerce naive datetimes to UTC."""
        return _ensure_tz(v)


class AgentSignalChannel(SQLModel, table=True):
    """Registry of signal channels and their polling config.

    MT-14 added the durable scheduling state needed to make the agent
    truly autonomous: ``next_fire_at`` is the source of truth the
    coordinator consults on every tick (see
    :func:`core.agents.reseed.reseed_due_channels`); ``status`` /
    ``consecutive_failures`` / ``quarantined_until`` implement the
    3-strikes self-heal rule defined in :mod:`core.agents.quarantine`.
    """

    __tablename__ = "agent_signal_channels"
    __table_args__ = (
        Index("idx_agent_signal_channels_enabled", "enabled"),
        CheckConstraint(
            "poll_freq_seconds >= 60",
            name="ck_agent_signal_channels_poll",
        ),
        CheckConstraint(
            "last_observed_count >= 0",
            name="ck_agent_signal_channels_count",
        ),
    )

    id: int | None = Field(default=None, primary_key=True)
    uuid: UUID = Field(
        default_factory=uuid4,
        sa_column=Column(PGUUID(as_uuid=True), unique=True, nullable=False),
    )
    # MT-255: nullable for back-compat with the legacy global rows; the
    # composite unique on (user_id, kind) ships in migration 0013 and
    # the legacy single-column unique survives only for ``user_id IS
    # NULL`` rows. Once every install has fully migrated, a follow-up
    # tightens this to NOT NULL.
    user_id: UUID | None = Field(
        default=None,
        sa_column=Column(PGUUID(as_uuid=True), nullable=True, index=True),
    )
    kind: str = Field(
        sa_column=Column(String(64), nullable=False),
    )
    poll_freq_seconds: int = Field(
        sa_column=Column(Integer, nullable=False),
    )
    last_fired_ts: datetime | None = Field(
        default=None,
        sa_column=Column(TIMESTAMP(timezone=True)),
    )
    last_observed_count: int = Field(
        default=0,
        sa_column=Column(Integer, nullable=False, server_default="0"),
    )
    enabled: bool = Field(
        default=True,
        sa_column=Column(Boolean, nullable=False, server_default="true"),
    )
    config: dict[str, Any] = Field(
        default_factory=dict,
        sa_column=Column(JSONB, nullable=False, server_default="{}"),
    )
    # MT-14 — re-seed scheduling state.  ``next_fire_at`` IS NULL means
    # "fire on next tick"; the partial index in migration 0003 covers
    # the (next_fire_at, status) predicate the reseed query uses.
    next_fire_at: datetime | None = Field(
        default=None,
        sa_column=Column(TIMESTAMP(timezone=True)),
    )
    last_status: str | None = Field(
        default=None,
        sa_column=Column(Text),
    )
    last_error: str | None = Field(
        default=None,
        sa_column=Column(Text),
    )
    consecutive_failures: int = Field(
        default=0,
        sa_column=Column(Integer, nullable=False, server_default="0"),
    )
    quarantined_until: datetime | None = Field(
        default=None,
        sa_column=Column(TIMESTAMP(timezone=True)),
    )
    status: str = Field(
        default="active",
        sa_column=Column(Text, nullable=False, server_default="active"),
    )
    created_at: datetime = Field(
        default_factory=_utcnow,
        sa_column=Column(TIMESTAMP(timezone=True), nullable=False),
    )
    updated_at: datetime = Field(
        default_factory=_utcnow,
        sa_column=Column(TIMESTAMP(timezone=True), nullable=False),
    )

    @field_validator(
        "last_fired_ts",
        "next_fire_at",
        "quarantined_until",
        "created_at",
        "updated_at",
        mode="before",
    )
    @classmethod
    def _tz_aware(cls, v: Any) -> Any:
        """Coerce naive datetimes to UTC."""
        return _ensure_tz(v)


class AgentHealthSnapshot(SQLModel, table=True):
    """Periodic per-user health capture (MT-14).

    Written every 5 minutes by the snapshot cron (see
    :func:`core.agents.health.capture_health_snapshot`). The
    ``payload`` JSONB carries the same shape returned by
    ``GET /agent/health`` so historic values can be replayed without
    reading every ``agent_*`` table again.
    """

    __tablename__ = "agent_health_snapshots"

    id: int | None = Field(default=None, primary_key=True)
    # MT-140: column type was BIGINT before users.id flipped to UUID.
    # Migration 2026_04_26_0002 retypes the column + installs the FK.
    user_id: UUID | None = Field(
        default=None,
        sa_column=Column(
            PGUUID(as_uuid=True),
            ForeignKey("users.id", ondelete="CASCADE"),
            nullable=True,
        ),
    )
    captured_at: datetime = Field(
        default_factory=_utcnow,
        sa_column=Column(TIMESTAMP(timezone=True), nullable=False),
    )
    payload: dict[str, Any] = Field(
        default_factory=dict,
        sa_column=Column(JSONB, nullable=False),
    )
    queue_depth: int = Field(
        default=0,
        sa_column=Column(Integer, nullable=False),
    )
    current_task_id: str | None = Field(
        default=None,
        sa_column=Column(Text),
    )

    @field_validator("captured_at", mode="before")
    @classmethod
    def _tz_aware(cls, v: Any) -> Any:
        """Coerce naive datetimes to UTC."""
        return _ensure_tz(v)


__all__ = [
    "AgentAuditEntry",
    "AgentCompany",
    "AgentHealthSnapshot",
    "AgentJobPosting",
    "AgentProbe",
    "AgentQuery",
    "AgentSignal",
    "AgentSignalChannel",
    "CompanyStatus",
    "JobPostingStatus",
    "JobWorkType",
    "ProbeKind",
    "QueryChannel",
    "QueryIntent",
]
