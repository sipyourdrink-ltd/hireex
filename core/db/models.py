"""
Database models for the HireEx application.

Provides SQLModel-based database models with enhanced type safety,
validation, and performance optimizations for 2025 standards.
"""

from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any
from uuid import UUID, uuid4

from pgvector.sqlalchemy import Vector as _pgvector_Vector
from pydantic import field_validator, model_validator
import sqlalchemy as sa
from sqlalchemy import CheckConstraint, ForeignKey, Index, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import (
    CITEXT,
    INET,
    JSONB,
    TIMESTAMP,
    UUID as PGUUID,
)
from sqlmodel import Column, Field, SQLModel

# Sonar S1192: hoist heavily-duplicated FK target literals so the schema
# stays mechanically searchable and a future ``users.id`` rename is a
# one-line edit. These are *string identifiers*, not Python objects —
# extracting them does not change SQLAlchemy semantics.
_FK_USERS_ID = "users.id"
_FK_JOB_LISTINGS_ID = "job_listings.id"


def _coerce_tz_aware(v: Any) -> datetime | None:
    """Sonar S4144 dedup helper — single-source the ``ensure_timezone_aware``
    validator body that lived inline on JobListing / FilteredJobListing /
    OpenRouterKey. Each ORM class still owns its own ``@field_validator``
    decorator (the field-name list differs per class) but routes through
    here so the coercion logic is one-and-done.

    Args:
        v: arbitrary inbound value. ``None`` and ``datetime`` instances are
            preserved (with naive datetimes promoted to UTC); everything
            else collapses to ``None`` so a stray pre-coerced string from
            a legacy fixture cannot poison the row.

    Returns:
        ``None`` or a tz-aware ``datetime``.
    """
    if v is None:
        return None
    if isinstance(v, datetime):
        if v.tzinfo is None:
            return v.replace(tzinfo=UTC)
        return v
    # Anything that is neither None nor a datetime is treated as missing.
    return None


def _validate_description_length(v: str) -> str:
    """Reject role descriptions shorter than 10 chars; trim whitespace.

    Sonar S4144 dedup — identical to the ``validate_description_length``
    body that lived on both JobListing and FilteredJobListing.
    """
    if len(v.strip()) < 10:
        raise ValueError("Job description must be at least 10 characters")
    return v.strip()


def _validate_url_format(v: str) -> str:
    """Reject URLs without an http(s) scheme.

    Sonar S4144 dedup — identical to the ``validate_url_format`` body
    that lived on both JobListing and FilteredJobListing.
    """
    if not v.startswith(("http://", "https://")):
        raise ValueError("Job posting URL must be a valid HTTP/HTTPS URL")
    return v


def _validate_salary_range_consistency(
    salary_min: Decimal | None,
    salary_max: Decimal | None,
) -> None:
    """Raise when the salary band is inverted.

    Sonar S4144 dedup — identical body to the ``validate_salary_range``
    ``@model_validator(mode='after')`` on both job-listing tables.
    """
    if salary_min and salary_max and salary_min > salary_max:
        raise ValueError("Minimum salary cannot be greater than maximum salary")


class WorkType(StrEnum):
    """Work arrangement types for job listings."""

    REMOTE = "remote"
    ONSITE = "onsite"
    HYBRID = "hybrid"
    UNKNOWN = "unknown"


class ApplicationStatus(StrEnum):
    """Application status tracking for job listings."""

    NOT_APPLIED = "not_applied"
    APPLIED = "applied"
    INTERVIEW_SCHEDULED = "interview_scheduled"
    INTERVIEW_COMPLETED = "interview_completed"
    REJECTED = "rejected"
    OFFER_RECEIVED = "offer_received"
    OFFER_ACCEPTED = "offer_accepted"
    OFFER_DECLINED = "offer_declined"
    WITHDRAWN = "withdrawn"
    IRRELEVANT = "irrelevant"  # For prefiltered/filtered jobs
    # Legacy values from database
    PURE_DATA = "PURE_DATA"
    HEBREW = "HEBREW"
    OFF_POSTING = "OFF_POSTING"


class JobListing(SQLModel, table=True):
    """Job listing model with enhanced validation and performance optimizations.

    Represents a job opportunity from any source with comprehensive metadata,
    scoring information, and audit trails for production use.
    """

    __tablename__ = "job_listings"
    # MT-04 dropped score columns + CHECKs from this table (they live on
    # JobScore now). The legacy idx_job_listings_unified_score and
    # ck_*_score_range constraints are gone — do NOT re-add them.
    #
    # MT-581: ``score_reused_from`` is a self-FK with ``ON DELETE SET NULL``;
    # without a btree on the referencing column, every parent delete /
    # NULL-flip seq-scans the whole table to find dependents. Mirrors the
    # ``duplicate_of`` partial index landed in migration
    # ``2026_04_22_0005_semantic_dedup.py`` so the autogenerate diff is
    # zero against the post-MT-581 DB.
    __table_args__ = (
        Index(
            "idx_job_listings_source_external_id", "source", "external_id", unique=True
        ),
        Index("idx_job_listings_posting_date", "posting_date"),
        Index("idx_job_listings_collection_date", "collection_date"),
        Index("idx_job_listings_is_being_scored", "is_being_scored"),
        Index("idx_job_listings_application_status", "application_status"),
        Index(
            "idx_job_listings_duplicate_of",
            "duplicate_of",
            postgresql_where=text("duplicate_of IS NOT NULL"),
        ),
        Index(
            "idx_job_listings_score_reused_from",
            "score_reused_from",
            postgresql_where=text("score_reused_from IS NOT NULL"),
        ),
        # MT-583: GIN containment indexes on the hot JSONB columns. We
        # use ``jsonb_path_ops`` (containment-only operator class) — it
        # is half the size of the default ``jsonb_ops`` and supports the
        # ``@>`` operator that every consumer needs. Add ``jsonb_ops``
        # only if a future query needs ``?`` / ``?|`` / ``?&`` (key
        # existence). ``raw_payload`` is intentionally omitted: the blob
        # is large enough that GIN-build cost beats the read-side
        # benefit until a concrete consumer lands.
        Index(
            "gin_job_listings_tags",
            "tags",
            postgresql_using="gin",
            postgresql_ops={"tags": "jsonb_path_ops"},
        ),
        Index(
            "gin_job_listings_keywords",
            "keywords_extracted",
            postgresql_using="gin",
            postgresql_ops={"keywords_extracted": "jsonb_path_ops"},
        ),
        Index(
            "gin_job_listings_industries",
            "industries",
            postgresql_using="gin",
            postgresql_ops={"industries": "jsonb_path_ops"},
        ),
        CheckConstraint("applicants_count >= 0", name="ck_applicants_count_positive"),
        CheckConstraint("char_length(role_title) <= 500", name="ck_role_title_length"),
        CheckConstraint(
            "char_length(company_title) <= 200", name="ck_company_title_length"
        ),
        CheckConstraint(
            "char_length(external_id) <= 100", name="ck_external_id_length"
        ),
    )

    # Primary key and identifiers
    id: int | None = Field(default=None, primary_key=True)
    uuid: UUID = Field(
        default_factory=uuid4,
        sa_column=Column(PGUUID(as_uuid=True), unique=True, nullable=False),
    )
    source: str = Field(
        max_length=50, index=True, description="Job source (e.g., 'greenhouse')"
    )
    external_id: str = Field(
        max_length=100, index=True, description="External job ID from source"
    )

    # Core job information
    role_title: str = Field(max_length=500, description="Job title")
    company_title: str = Field(max_length=200, description="Company name")
    role_location: str = Field(max_length=200, description="Job location")
    role_description: str = Field(description="Full job description")
    # MT-800-followup: SQLModel auto-binds Python str-Enum subclasses to a
    # Postgres ENUM TYPE whose name is the lowercased class name
    # (``worktype``). The pre-genesis migration only created a VARCHAR(20)
    # with a CHECK constraint, so every INSERT that hits the type-cast
    # path fails with ``UndefinedObjectError: type "worktype" does not
    # exist`` and the entire ingest cycle saves zero rows. Pin the
    # column shape to a plain string so SQLModel doesn't synthesize the
    # missing enum type.
    work_type: WorkType = Field(
        default=WorkType.UNKNOWN,
        sa_column=Column(sa.String(20), nullable=False, server_default="unknown"),
        description="Work arrangement type",
    )
    job_posting_url: str = Field(
        max_length=2000, description="URL to original job posting"
    )

    # Temporal information
    posting_date: datetime | None = Field(
        default=None,
        sa_column=Column(TIMESTAMP(timezone=True)),
        description="When job was posted",
    )
    collection_date: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_column=Column(TIMESTAMP(timezone=True)),
        description="When job was collected by our system",
    )
    expiry_date: datetime | None = Field(
        default=None,
        sa_column=Column(TIMESTAMP(timezone=True)),
        description="When job posting expires",
    )

    # Application tracking
    # MT-800-followup: same shape as work_type — SQLModel would auto-bind
    # to a Postgres ENUM TYPE ``applicationstatus`` that the migrations
    # never created (column is plain VARCHAR with a CHECK constraint).
    # Pin to String so the synthesized enum cast is never attempted.
    application_status: ApplicationStatus = Field(
        default=ApplicationStatus.NOT_APPLIED,
        sa_column=Column(
            sa.String(40),
            nullable=False,
            index=True,
            server_default="not_applied",
        ),
        description="Current application status",
    )
    applied_date: datetime | None = Field(
        default=None,
        sa_column=Column(TIMESTAMP(timezone=True)),
        description="When application was submitted",
    )
    rejection_date: datetime | None = Field(
        default=None,
        sa_column=Column(TIMESTAMP(timezone=True)),
        description="When application was rejected",
    )

    # Job metadata
    tags: list[str] = Field(
        default_factory=list,
        sa_column=Column(JSONB),
        description="Job tags and categories",
    )
    applicants_count: int | None = Field(
        default=None, ge=0, description="Number of applicants"
    )
    easyapply: bool = Field(
        default=False, description="Whether job supports easy apply"
    )
    salary_min: Decimal | None = Field(
        default=None, decimal_places=2, description="Minimum salary"
    )
    salary_max: Decimal | None = Field(
        default=None, decimal_places=2, description="Maximum salary"
    )
    salary_currency: str | None = Field(
        default=None, max_length=3, description="Salary currency code"
    )

    # Scoring lives on `JobScore` per user (MT-04). The columns that
    # used to live here (match/penalty/risk/friction/unified score, the
    # 0-10 axes, ai_model_reasoning, tailoring_hint) were dropped by
    # migration 2026_04_25_0004. Only the runtime mutex flag + a couple
    # of metadata fields remain here.
    is_being_scored: bool = Field(
        default=False, index=True, description="Whether job is currently being scored"
    )
    prefilter_match_score: float | None = Field(
        default=None, ge=0, le=1, description="Prefilter relevance score (0-1)"
    )
    ai_model_version: str | None = Field(
        default=None, max_length=50, description="AI model version used"
    )
    scoring_date: datetime | None = Field(
        default=None,
        sa_column=Column(TIMESTAMP(timezone=True)),
        description="When job was last scored",
    )

    # Compressed data for performance
    compressed_summary: str | None = Field(
        default=None, description="Compressed job summary"
    )
    keywords_extracted: list[str] = Field(
        default_factory=list,
        sa_column=Column(JSONB),
        description="Extracted keywords from job description",
    )

    # Raw data storage
    raw_payload: dict[str, Any] = Field(
        default_factory=dict,
        sa_column=Column(JSONB),
        description="Raw job data from source",
    )

    # Audit fields
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_column=Column(TIMESTAMP(timezone=True)),
        description="Record creation timestamp",
    )
    updated_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_column=Column(TIMESTAMP(timezone=True)),
        description="Record last update timestamp",
    )
    version: int = Field(default=1, description="Record version for optimistic locking")

    # MT-551: ``user_action`` / ``user_action_ts`` / ``user_action_reason``
    # used to live here as single-tenant columns. MT-510 moved triage
    # writes onto the per-(user, job) ``job_scores`` row but left the
    # legacy columns writable; the migration ``2026_04_27_0004`` drops
    # them. The ORM model no longer surfaces them so a stray write would
    # AttributeError loudly instead of leaking cross-tenant.

    # Stack-optimization 2026-04-22 (T310): native source facets, provenance,
    # dedup + freshness. Kept in sync with alembic migration 2026_04_22_0001.
    # Population lives in T-311; this ticket only establishes schema.
    job_type: str | None = Field(
        default=None,
        description="Native facet: 'full-time' | 'part-time' | 'contract' | 'intern'",
    )
    seniority_level: str | None = Field(
        default=None,
        description="Native facet: 'entry' | 'mid' | 'senior' | 'staff' | 'director'",
    )
    industries: list[str] = Field(
        default_factory=list,
        sa_column=Column(JSONB),
        description="Native industry facets reported by the source",
    )
    job_functions: list[str] = Field(
        default_factory=list,
        sa_column=Column(JSONB),
        description="Native job-function facets reported by the source",
    )
    first_seen: datetime | None = Field(
        default=None,
        sa_column=Column(TIMESTAMP(timezone=True)),
        description="When this canonical job was first observed",
    )
    last_seen: datetime | None = Field(
        default=None,
        sa_column=Column(TIMESTAMP(timezone=True)),
        description="When this canonical job was most recently observed",
    )
    search_query: str | None = Field(
        default=None,
        description="Search query that surfaced the job (provenance)",
    )
    search_location: str | None = Field(
        default=None,
        description="Search location that surfaced the job (provenance)",
    )
    dedup_hash: str | None = Field(
        default=None,
        index=True,
        max_length=64,
        description="SHA256(NFKC-casefold('title|company|location')); ADR-011",
    )
    low_competition: bool | None = Field(
        default=None,
        description="Derived low-competition flag; populated later",
    )

    # Soft-delete flag (ticket 2026-04-22-jobs-table-overhaul #60). Default
    # list views hide archived rows; toggled via POST /jobs/{id}/archive.
    is_archived: bool = Field(
        default=False,
        description="Soft-delete flag; archived rows are hidden by default",
    )

    # Semantic dedup cross-links (ticket 2026-04-22-semantic-dedup-and-
    # score-reuse, migration 2026_04_22_0005). When a new row lands with
    # cosine >= threshold against an existing one, ``duplicate_of`` points
    # at that source row, ``semantic_sim`` stores the cosine for operator
    # inspection, and ``score_reused_from`` records which row's scored
    # axes got copied over (usually == duplicate_of, kept separate so a
    # future "re-score the dup but keep the link" policy can split them).
    duplicate_of: int | None = Field(
        default=None,
        foreign_key=_FK_JOB_LISTINGS_ID,
        description="Row whose content is semantically identical to this one",
    )
    semantic_sim: float | None = Field(
        default=None,
        ge=0.0,
        le=1.0,
        description="Cosine similarity with duplicate_of (0..1)",
    )
    score_reused_from: int | None = Field(
        default=None,
        foreign_key=_FK_JOB_LISTINGS_ID,
        description="Row whose scored axes were copied into this one",
    )

    # Verification-flow timestamp (migration 2026_04_23_0007). Set by the
    # background URL-verification worker after it (re)confirms the posting
    # is still live. Internal to the verification flow — not surfaced in
    # JobRow / web API yet. Indexed for "oldest-verified first" scans.
    last_verified_ts: datetime | None = Field(
        default=None,
        sa_column=Column(TIMESTAMP(timezone=True)),
        description="When the URL-verification worker last confirmed the posting",
    )

    @field_validator(
        "posting_date",
        "collection_date",
        "created_at",
        "updated_at",
        "applied_date",
        "rejection_date",
        "expiry_date",
        "scoring_date",
        "first_seen",
        "last_seen",
        "last_verified_ts",
        mode="before",
    )
    def ensure_timezone_aware(cls, v) -> datetime | None:
        """Coerce naive datetimes to UTC; see :func:`_coerce_tz_aware`."""
        return _coerce_tz_aware(v)

    @field_validator("role_description", mode="before")
    def validate_description_length(cls, v: str) -> str:
        """Validate job description length; see :func:`_validate_description_length`."""
        return _validate_description_length(v)

    @field_validator("job_posting_url", mode="before")
    def validate_url_format(cls, v: str) -> str:
        """Validate URL scheme; see :func:`_validate_url_format`."""
        return _validate_url_format(v)

    @model_validator(mode="after")
    def validate_salary_range(self) -> "JobListing":
        """Reject inverted salary band; see :func:`_validate_salary_range_consistency`."""
        _validate_salary_range_consistency(self.salary_min, self.salary_max)
        return self

    def update_timestamp(self) -> None:
        """Update the timestamp and increment version."""
        self.updated_at = datetime.now(UTC)
        self.version += 1

    @property
    def is_expired(self) -> bool:
        """Check if job posting has expired."""
        if not self.expiry_date:
            return False
        return datetime.now(UTC) > self.expiry_date

    @property
    def days_since_posted(self) -> int | None:
        """Calculate days since job was posted."""
        if not self.posting_date:
            return None
        delta = datetime.now(UTC) - self.posting_date
        return delta.days

    class Config:
        json_encoders = {
            datetime: lambda dt: dt.isoformat(),
            Decimal: lambda d: float(d) if d else None,
            UUID: str,
        }
        validate_assignment = True
        use_enum_values = True


class OpenRouterKey(SQLModel, table=True):
    """Streamlined API key management model focused on core functionality.

    Provides secure storage and management of OpenRouter API keys
    with essential usage tracking and rate limiting.
    """

    __tablename__ = "openrouter_keys"
    __table_args__ = (
        Index("idx_openrouter_keys_key_value", "key_value", unique=True),
        Index("idx_openrouter_keys_in_use", "in_use"),
        Index("idx_openrouter_keys_disabled_until", "disabled_until"),
        Index("idx_openrouter_keys_is_active", "is_active"),
        Index("idx_openrouter_keys_daily_usage", "daily_usage_count"),
        CheckConstraint("usage_count >= 0", name="ck_usage_count_positive"),
        CheckConstraint("daily_usage_count >= 0", name="ck_daily_usage_count_positive"),
        CheckConstraint("daily_limit > 0", name="ck_daily_limit_positive"),
    )

    # Primary identification
    id: int | None = Field(default=None, primary_key=True)
    uuid: UUID = Field(
        default_factory=uuid4,
        sa_column=Column(PGUUID(as_uuid=True), unique=True, nullable=False),
    )
    key_value: str = Field(max_length=200, unique=True, description="API key value")
    key_name: str | None = Field(
        default=None, max_length=100, description="Human-readable key name"
    )

    # Core usage tracking
    in_use: bool = Field(
        default=False, index=True, description="Whether key is currently in use"
    )
    is_active: bool = Field(
        default=True, index=True, description="Whether key is active and usable"
    )
    usage_count: int = Field(
        default=0, ge=0, description="Total usage count (lifetime)"
    )
    daily_usage_count: int = Field(
        default=0, ge=0, description="Usage count for current day"
    )

    # Rate limiting
    daily_limit: int = Field(default=50, gt=0, description="Daily usage limit")

    # Timing and availability
    disabled_until: datetime | None = Field(
        default=None,
        sa_column=Column(TIMESTAMP(timezone=True)),
        description="When key becomes available again",
    )
    last_used_at: datetime | None = Field(
        default=None,
        sa_column=Column(TIMESTAMP(timezone=True)),
        description="Last successful use",
    )
    last_reset_at: datetime | None = Field(
        default=None,
        sa_column=Column(TIMESTAMP(timezone=True)),
        description="Last daily reset",
    )

    # Key metadata
    is_free_tier: bool = Field(
        default=True, description="Whether this is a free tier key"
    )

    # Audit fields
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_column=Column(TIMESTAMP(timezone=True)),
        description="Key creation timestamp",
    )
    updated_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_column=Column(TIMESTAMP(timezone=True)),
        description="Last update timestamp",
    )
    expires_at: datetime | None = Field(
        default=None,
        sa_column=Column(TIMESTAMP(timezone=True)),
        description="Key expiration date",
    )

    @field_validator("key_value", mode="before")
    def validate_key_format(cls, v: str) -> str:
        """Validate API key format."""
        if not v or len(v.strip()) < 10:
            raise ValueError("API key must be at least 10 characters")
        return v.strip()

    @field_validator(
        "disabled_until",
        "last_used_at",
        "created_at",
        "updated_at",
        "last_reset_at",
        "expires_at",
        mode="before",
    )
    def ensure_timezone_aware(cls, v) -> datetime | None:
        """Coerce naive datetimes to UTC; see :func:`_coerce_tz_aware`."""
        return _coerce_tz_aware(v)

    def is_available(self) -> bool:
        """Check if key is available for use."""
        if not self.is_active or self.in_use:
            return False

        if self.disabled_until and datetime.now(UTC) < self.disabled_until:
            return False

        if self.daily_usage_count >= self.daily_limit:
            return False

        return not (self.expires_at and datetime.now(UTC) > self.expires_at)

    def update_usage_stats(self, success: bool = True) -> None:
        """Update usage statistics after API call."""
        self.usage_count += 1
        self.daily_usage_count += 1

        if success:
            self.last_used_at = datetime.now(UTC)

        self.updated_at = datetime.now(UTC)

    def reset_daily_usage(self) -> None:
        """Reset daily usage counters."""
        self.daily_usage_count = 0
        self.last_reset_at = datetime.now(UTC)
        self.updated_at = datetime.now(UTC)

    @property
    def usage_percentage(self) -> float:
        """Calculate daily usage as percentage."""
        return (
            (self.daily_usage_count / self.daily_limit) * 100
            if self.daily_limit > 0
            else 0
        )

    class Config:
        json_encoders = {
            datetime: lambda dt: dt.isoformat(),
            UUID: str,
        }
        validate_assignment = True
        use_enum_values = True


class FilteredJobListing(SQLModel, table=True):
    """Filtered job listing model with identical schema to JobListing.

    Stores job listings that were filtered out by the LLM pre-filter
    as irrelevant to the candidate profile. Maintains same structure
    for potential re-evaluation and analysis.
    """

    __tablename__ = "filtered_jobs"
    # Score columns + their CHECKs / indexes were removed from the
    # Python model alongside MT-04's drop on `job_listings`. The
    # physical `filtered_jobs` table still has the columns (separate
    # from `job_listings` — MT-04 didn't drop them on `filtered_jobs`),
    # but no production code path queries them via the ORM. A
    # follow-up Alembic migration will mirror the drop here too;
    # until then the columns sit unused on disk, harmless.
    __table_args__ = (
        Index(
            "idx_filtered_jobs_source_external_id", "source", "external_id", unique=True
        ),
        Index("idx_filtered_jobs_posting_date", "posting_date"),
        Index("idx_filtered_jobs_collection_date", "collection_date"),
        Index("idx_filtered_jobs_is_being_scored", "is_being_scored"),
        Index("idx_filtered_jobs_application_status", "application_status"),
        CheckConstraint(
            "applicants_count >= 0", name="ck_filtered_applicants_count_positive"
        ),
        CheckConstraint(
            "char_length(role_title) <= 500", name="ck_filtered_role_title_length"
        ),
        CheckConstraint(
            "char_length(company_title) <= 200", name="ck_filtered_company_title_length"
        ),
        CheckConstraint(
            "char_length(external_id) <= 100", name="ck_filtered_external_id_length"
        ),
    )

    # Primary key and identifiers
    id: int | None = Field(default=None, primary_key=True)
    uuid: UUID = Field(
        default_factory=uuid4,
        sa_column=Column(PGUUID(as_uuid=True), unique=True, nullable=False),
    )
    source: str = Field(
        max_length=50, index=True, description="Job source (e.g., 'greenhouse')"
    )
    external_id: str = Field(
        max_length=100, index=True, description="External job ID from source"
    )

    # Core job information
    role_title: str = Field(max_length=500, description="Job title")
    company_title: str = Field(max_length=200, description="Company name")
    role_location: str = Field(max_length=200, description="Job location")
    role_description: str = Field(description="Full job description")
    # MT-800-followup: SQLModel auto-binds Python str-Enum subclasses to a
    # Postgres ENUM TYPE whose name is the lowercased class name
    # (``worktype``). The pre-genesis migration only created a VARCHAR(20)
    # with a CHECK constraint, so every INSERT that hits the type-cast
    # path fails with ``UndefinedObjectError: type "worktype" does not
    # exist`` and the entire ingest cycle saves zero rows. Pin the
    # column shape to a plain string so SQLModel doesn't synthesize the
    # missing enum type.
    work_type: WorkType = Field(
        default=WorkType.UNKNOWN,
        sa_column=Column(sa.String(20), nullable=False, server_default="unknown"),
        description="Work arrangement type",
    )
    job_posting_url: str = Field(
        max_length=2000, description="URL to original job posting"
    )

    # Temporal information
    posting_date: datetime | None = Field(
        default=None,
        sa_column=Column(TIMESTAMP(timezone=True)),
        description="When job was posted",
    )
    collection_date: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_column=Column(TIMESTAMP(timezone=True)),
        description="When job was collected by our system",
    )
    expiry_date: datetime | None = Field(
        default=None,
        sa_column=Column(TIMESTAMP(timezone=True)),
        description="When job posting expires",
    )

    # Application tracking
    # MT-800-followup: same shape as work_type — SQLModel would auto-bind
    # to a Postgres ENUM TYPE ``applicationstatus`` that the migrations
    # never created (column is plain VARCHAR with a CHECK constraint).
    # Pin to String so the synthesized enum cast is never attempted.
    application_status: ApplicationStatus = Field(
        default=ApplicationStatus.NOT_APPLIED,
        sa_column=Column(
            sa.String(40),
            nullable=False,
            index=True,
            server_default="not_applied",
        ),
        description="Current application status",
    )
    applied_date: datetime | None = Field(
        default=None,
        sa_column=Column(TIMESTAMP(timezone=True)),
        description="When application was submitted",
    )
    rejection_date: datetime | None = Field(
        default=None,
        sa_column=Column(TIMESTAMP(timezone=True)),
        description="When application was rejected",
    )

    # Job metadata
    tags: list[str] = Field(
        default_factory=list,
        sa_column=Column(JSONB),
        description="Job tags and categories",
    )
    applicants_count: int | None = Field(
        default=None, ge=0, description="Number of applicants"
    )
    easyapply: bool = Field(
        default=False, description="Whether job supports easy apply"
    )
    salary_min: Decimal | None = Field(
        default=None, decimal_places=2, description="Minimum salary"
    )
    salary_max: Decimal | None = Field(
        default=None, decimal_places=2, description="Maximum salary"
    )
    salary_currency: str | None = Field(
        default=None, max_length=3, description="Salary currency code"
    )

    # Scoring lives on `JobScore` per user (MT-04). The columns that
    # used to live here (match/penalty/risk/friction/unified score, the
    # 0-10 axes, ai_model_reasoning, tailoring_hint) were dropped by
    # migration 2026_04_25_0004. Only the runtime mutex flag + a couple
    # of metadata fields remain here.
    is_being_scored: bool = Field(
        default=False, index=True, description="Whether job is currently being scored"
    )
    prefilter_match_score: float | None = Field(
        default=None, ge=0, le=1, description="Prefilter relevance score (0-1)"
    )
    ai_model_version: str | None = Field(
        default=None, max_length=50, description="AI model version used"
    )
    scoring_date: datetime | None = Field(
        default=None,
        sa_column=Column(TIMESTAMP(timezone=True)),
        description="When job was last scored",
    )

    # Compressed data for performance
    compressed_summary: str | None = Field(
        default=None, description="Compressed job summary"
    )
    keywords_extracted: list[str] = Field(
        default_factory=list,
        sa_column=Column(JSONB),
        description="Extracted keywords from job description",
    )

    # Raw data storage
    raw_payload: dict[str, Any] = Field(
        default_factory=dict,
        sa_column=Column(JSONB),
        description="Raw job data from source",
    )

    # Audit fields
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_column=Column(TIMESTAMP(timezone=True)),
        description="Record creation timestamp",
    )
    updated_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_column=Column(TIMESTAMP(timezone=True)),
        description="Record last update timestamp",
    )
    version: int = Field(default=1, description="Record version for optimistic locking")

    @field_validator(
        "posting_date",
        "collection_date",
        "created_at",
        "updated_at",
        "applied_date",
        "rejection_date",
        "expiry_date",
        "scoring_date",
        mode="before",
    )
    def ensure_timezone_aware(cls, v) -> datetime | None:
        """Coerce naive datetimes to UTC; see :func:`_coerce_tz_aware`."""
        return _coerce_tz_aware(v)

    @field_validator("role_description", mode="before")
    def validate_description_length(cls, v: str) -> str:
        """Validate job description length; see :func:`_validate_description_length`."""
        return _validate_description_length(v)

    @field_validator("job_posting_url", mode="before")
    def validate_url_format(cls, v: str) -> str:
        """Validate URL scheme; see :func:`_validate_url_format`."""
        return _validate_url_format(v)

    @model_validator(mode="after")
    def validate_salary_range(self) -> "FilteredJobListing":
        """Reject inverted salary band; see :func:`_validate_salary_range_consistency`."""
        _validate_salary_range_consistency(self.salary_min, self.salary_max)
        return self

    def update_timestamp(self) -> None:
        """Update the timestamp and increment version."""
        self.updated_at = datetime.now(UTC)
        self.version += 1

    @property
    def is_expired(self) -> bool:
        """Check if job posting has expired."""
        if not self.expiry_date:
            return False
        return datetime.now(UTC) > self.expiry_date

    @property
    def days_since_posted(self) -> int | None:
        """Calculate days since job was posted."""
        if not self.posting_date:
            return None
        delta = datetime.now(UTC) - self.posting_date
        return delta.days

    class Config:
        json_encoders = {
            datetime: lambda dt: dt.isoformat(),
            Decimal: lambda d: float(d) if d else None,
            UUID: str,
        }
        validate_assignment = True
        use_enum_values = True


class JobScore(SQLModel, table=True):
    """Per-(user, job) score row.

    Replaces the legacy single-user scoring side table with a user-scoped
    variant cherry-picked from the local ``multiuser`` branch (MT-01).
    One row per ``(user_id, job_id)``. ``user_id`` was VARCHAR(100) until
    MT-38 retypes it to ``uuid`` (matching ``users.id``) and adds the FK;
    the legacy stack-symmetry columns (``job_type`` / ``seniority_level``
    / ``industries`` / ``job_functions`` / ``first_seen`` / ``last_seen``
    / ``search_query`` / ``search_location`` / ``dedup_hash`` /
    ``low_competition``) are intentionally dropped — they were never read
    in production and already live on ``job_listings``.
    """

    __tablename__ = "job_scores"
    __table_args__ = (
        UniqueConstraint("user_id", "job_id", name="uq_job_scores_user_job"),
        Index("ix_job_scores_user_id", "user_id"),
        Index("idx_job_scores_job_id", "job_id"),
        Index("idx_job_scores_unified_score", "unified_score"),
    )

    id: int | None = Field(default=None, primary_key=True)
    user_id: UUID = Field(
        sa_column=Column(
            PGUUID(as_uuid=True),
            ForeignKey(_FK_USERS_ID, ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
    )
    job_id: int = Field(foreign_key=_FK_JOB_LISTINGS_ID)

    match_score: float | None = Field(default=None, ge=0, le=100)
    penalty_score: float | None = Field(default=None, ge=0, le=100)
    risk_score: float | None = Field(default=None, ge=0, le=100)
    friction_score: float | None = Field(default=None, ge=0, le=100)
    unified_score: float | None = Field(default=None, ge=0, le=100)

    role_fit: float | None = Field(default=None, ge=0, le=10)
    stack_match: float | None = Field(default=None, ge=0, le=10)
    ai_depth: float | None = Field(default=None, ge=0, le=10)
    salary_potential: float | None = Field(default=None, ge=0, le=10)
    growth: float | None = Field(default=None, ge=0, le=10)

    ai_model_version: str | None = Field(default=None, max_length=50)
    ai_model_reasoning: str | None = Field(default=None)
    # ``tailoring_hint`` lives on the live ``job_scores`` schema (added
    # by migration 2026_04_25_0004); the SQLModel field was missing
    # before MT-07 even though the upsert wrapper persists it.
    tailoring_hint: str | None = Field(default=None)
    score_origin: str | None = Field(default="native", max_length=64)
    # MT-07: cosine similarity to the donor row when ``score_origin``
    # encodes a copy (``copied_from_user_<UUID>``). NULL on every
    # native / LLM-scored row.
    score_origin_similarity: float | None = Field(default=None)

    # MT-16: per-row model + cost audit. Populated by
    # :mod:`core.scoring.with_quote`; NULL on legacy rows + free-model
    # paths that bypass the wallet wrapper.
    model_used: str | None = Field(default=None)
    prompt_tokens: int | None = Field(default=None)
    completion_tokens: int | None = Field(default=None)
    cost_cents_actual: int | None = Field(default=None)
    cost_cents_charged: int | None = Field(default=None)

    # MT-124: revision of the user's profile that produced this score.
    # Bumped by ``recompute_user_embedding`` on every profile commit.
    # Rows where ``profile_revision < users.profile_revision`` are
    # treated as unscored by the selection in
    # ``flows.score._get_unscored_jobs`` and re-scored on the next tick.
    profile_revision: int = Field(default=1, nullable=False)

    # MT-311 — one-sentence summary the scorer emits next to ``reasoning``.
    # The drawer renders this in attributed agent voice; legacy rows fall
    # back to the first sentence of ``ai_model_reasoning`` client-side.
    reasoning_summary: str | None = Field(default=None)

    # MT-318 — structured CV ↔ JD evidence persisted as JSONB. Shape:
    # ``{"matched": [...], "missing": [...], "bonus": [...]}``. Null on
    # legacy rows; the drawer hides the "What we matched" block when
    # ``matched`` is empty.
    match_evidence: dict | None = Field(
        default=None,
        sa_column=Column(JSONB, nullable=True),
    )

    # MT-317 — closed-enum tag explaining why the platform pre-filtered
    # this row. ``visa``/``location``/``comp_floor``/``il_only``/``other``
    # / NULL. The drawer renders the polite empty-state when set; the
    # CHECK constraint lives in migration 2026_04_26_0017.
    dealbreaker_reason: str | None = Field(default=None, max_length=32)

    # MT-510 — per-user triage state. ``user_action`` / ``user_action_ts``
    # / ``user_action_reason`` were added to the table by
    # ``2026_04_21_0001`` but were missing from this SQLModel mirror;
    # ``is_archived`` is added by ``2026_04_27_0002``. Mutations live
    # here so one tenant's "applied" / "skipped" / "archive" never
    # overwrites another tenant's row on the SHARED ``job_listings``
    # corpus.
    user_action: str | None = Field(default=None)
    user_action_ts: datetime | None = Field(
        default=None,
        sa_column=Column(TIMESTAMP(timezone=True), nullable=True),
    )
    user_action_reason: str | None = Field(default=None)
    is_archived: bool = Field(default=False, nullable=False)

    # MT-556 — per-(user, job) scoring mutex. Replaces the cross-tenant
    # ``job_listings.is_being_scored`` boolean which serialised tenants
    # on the shared corpus row. ``is_in_flight`` is claimed at
    # SELECT-and-lock time; ``in_flight_started_at`` records the
    # wall-clock so the sweeper in ``core/maintenance/score_locks.py``
    # can release stale claims past 15 min (parity with MT-129's legacy
    # stale-lock CTE).
    is_in_flight: bool = Field(default=False, nullable=False)
    in_flight_started_at: datetime | None = Field(
        default=None,
        sa_column=Column(TIMESTAMP(timezone=True), nullable=True),
    )

    # Staleness fix (2026-04-30): days since posting_date at scoring
    # time. Snapshotted by ``flows/score.py`` so the persisted
    # ``unified_score`` decay survives a read-path query that doesn't
    # join back to ``job_listings.posting_date``. Nullable for rows
    # scored before the column existed and for sources without a
    # posting_date (some RSS rows).
    posting_age_days_at_score: float | None = Field(default=None)

    created_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_column=Column(TIMESTAMP(timezone=True)),
    )
    updated_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_column=Column(TIMESTAMP(timezone=True)),
    )

    class Config:
        json_encoders = {
            datetime: lambda dt: dt.isoformat(),
        }
        validate_assignment = True


class User(SQLModel, table=True):
    """Application-level user record, keyed by GoTrue's ``auth.users.id``.

    GoTrue owns the credential lifecycle (magic-link issuance, JWT signing,
    refresh). This row is the app-side projection: it carries app-only
    fields (``display_name``, ``is_admin``, plan + billing handles,
    ``last_active_at``) and is the FK target for every user-scoped table
    created by MT-04+.

    Plan slugs are ``free`` / ``plus`` / ``pro`` (per the MT-02 amendment;
    the older ``standard`` / ``premium`` slugs from earlier drafts map to
    ``plus`` / ``pro``). The ``billing_*`` fields are provider-agnostic
    (per MT-09 amendment 3) — Wave 5 swaps in Lemon Squeezy as the v1
    provider; populated by MT-09.
    """

    __tablename__ = "users"
    # MT-582: non-negativity guards on every cents-denominated runtime
    # column. ``wallet_ledger.balance_after_cents`` was already CHECK-ed
    # in migration 0014 but the live ``users`` columns the app reads
    # against had no DB-side floor — a code regression dropping the
    # ``max(0, balance - amount)`` clamp would silently land a negative
    # balance and finance reconciliation could not spot it. Mirroring
    # the constraints in ``__table_args__`` keeps autogenerate diffs
    # honest if a future column rename / drop forgets to update the
    # migration.
    __table_args__ = (
        CheckConstraint(
            "plan IN ('free','plus','pro')",
            name="ck_users_plan_slug",
        ),
        CheckConstraint(
            "wallet_balance_cents >= 0",
            name="ck_users_wallet_balance_nonneg",
        ),
        CheckConstraint(
            "wallet_lifetime_topup_cents >= 0",
            name="ck_users_wallet_lifetime_topup_nonneg",
        ),
        CheckConstraint(
            "monthly_credit_cents >= 0",
            name="ck_users_monthly_credit_nonneg",
        ),
        CheckConstraint(
            "pro_taster_quota_used_in_cycle >= 0",
            name="ck_users_pro_taster_quota_nonneg",
        ),
        CheckConstraint(
            "openrouter_limit_cents >= 0",
            name="ck_users_openrouter_limit_nonneg",
        ),
    )

    id: UUID = Field(
        default_factory=uuid4,
        sa_column=Column(PGUUID(as_uuid=True), primary_key=True),
    )
    email: str = Field(
        sa_column=Column(CITEXT(), nullable=False, unique=True, index=True),
    )
    display_name: str | None = Field(default=None)
    is_admin: bool = Field(default=False, nullable=False)
    # MT-19: env-allowlist mirror; flipped on first login for the
    # addresses listed in ``HIREEX_ADMIN__ULTRA_ADMINS``.
    is_ultra_admin: bool = Field(default=False, nullable=False)
    plan: str = Field(default="free", nullable=False)
    # MT-51: Nerd Pack paid addon (~$1.99/mo, 15% off when bundled). Rides
    # on top of the user's base plan; admins implicitly bypass the gate.
    has_nerd_pack: bool = Field(default=False, nullable=False)
    nerd_pack_until: datetime | None = Field(
        default=None,
        sa_column=Column(TIMESTAMP(timezone=True), nullable=True),
    )
    org_id: UUID | None = Field(
        default=None,
        sa_column=Column(PGUUID(as_uuid=True), nullable=True, index=True),
    )
    # MT-19: RGDP soft-delete tombstone. Non-NULL ⇒ row is hidden from
    # every list/lookup the API exposes; the dashboard reads through it.
    deleted_at: datetime | None = Field(
        default=None,
        sa_column=Column(TIMESTAMP(timezone=True), nullable=True),
    )
    # MT-09 will populate. Provider-agnostic naming per MT-09 amendment 3.
    billing_customer_id: str | None = Field(default=None)
    billing_subscription_id: str | None = Field(default=None)
    # MT-08 cycle bookkeeping (migration 2026_04_25_0005). ``plan_started_at``
    # / ``plan_renews_at`` mark the current plan-cycle window;
    # ``pro_taster_quota_used_in_cycle`` is the Plus → Pro 10-call "tasting"
    # counter (amendment 2026-04-25-b). All three are populated by MT-09's
    # webhook; this ticket only ships the schema + the consumer paths.
    plan_started_at: datetime | None = Field(
        default=None,
        sa_column=Column(TIMESTAMP(timezone=True)),
    )
    plan_renews_at: datetime | None = Field(
        default=None,
        sa_column=Column(TIMESTAMP(timezone=True)),
    )
    pro_taster_quota_used_in_cycle: int = Field(default=0, nullable=False)
    # MT-524: dunning grace timer. Stamped by the LS
    # ``subscription_payment_failed`` webhook to ``now()+7d`` (LS retry
    # window). Cleared by ``subscription_payment_success`` /
    # ``subscription_updated`` to active. Non-NULL ⇒ surface the
    # "Your last payment failed; we'll retry on YYYY-MM-DD" banner on
    # /account. The LS-side ``subscription_expired`` still drives the
    # actual downgrade — this column is the user-facing breadcrumb that
    # closes the gap between the failed charge and the eventual demote.
    payment_grace_until: datetime | None = Field(
        default=None,
        sa_column=Column(TIMESTAMP(timezone=True), nullable=True),
    )
    # MT-16: per-user OpenRouter key handle + wallet bookkeeping.
    # ``openrouter_key_hash`` is the public 12-char audit handle;
    # ``openrouter_key_id`` is OR's stable name (used for
    # revocation / limit bumps). Both are NULL until the first-login
    # provision hook lands a fresh OR key.
    openrouter_key_hash: str | None = Field(default=None)
    openrouter_key_id: str | None = Field(default=None)
    wallet_balance_cents: int = Field(default=0, nullable=False)
    wallet_lifetime_topup_cents: int = Field(default=0, nullable=False)
    monthly_credit_cents: int = Field(default=0, nullable=False)
    monthly_credit_resets_at: datetime | None = Field(
        default=None,
        sa_column=Column(TIMESTAMP(timezone=True)),
    )
    # MT-23: cached OpenRouter sub-key spend cap (USD-cents). Mirrors the
    # authoritative OR Management API limit so the runtime can answer
    # "what's this user's cap?" without a round-trip. Free users get 0,
    # so a stray paid-model call dies at L4 (OR returns 402 immediately).
    openrouter_limit_cents: int = Field(default=0, nullable=False)
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_column=Column(TIMESTAMP(timezone=True), nullable=False),
    )
    last_active_at: datetime | None = Field(
        default=None,
        sa_column=Column(TIMESTAMP(timezone=True)),
    )
    # MT-07: profile-text embedding for cross-user score reuse. NULL
    # until the user finishes onboarding (or the one-shot recompute
    # script backfills). The column is mapped via ``pgvector.sqlalchemy``
    # so SQLModel treats it as a generic ``Optional[list[float]]`` —
    # the read/write path goes through ``core/scoring/reuse.py`` which
    # binds the ``Vector`` type explicitly.
    profile_embedding: list[float] | None = Field(
        default=None,
        sa_column=Column(_pgvector_Vector(384), nullable=True),
    )
    # MT-15: marks rows created by seed_synthetic_profiles.py. Retention
    # sweeps and analytics filters MUST exclude is_synthetic=TRUE rows so
    # study fixtures survive quarterly re-runs. The partial index
    # idx_users_is_synthetic (migration 20260425_mt15) covers fast scans.
    is_synthetic: bool = Field(
        default=False,
        sa_column=Column(
            "is_synthetic",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("FALSE"),
        ),
    )
    # MT-124: monotonic profile generation. Bumped by every successful
    # ``recompute_user_embedding`` call so the LEFT JOIN in
    # ``flows.score._get_unscored_jobs`` can exclude ``job_scores`` rows
    # whose ``profile_revision`` lags the current user state — those
    # rows are treated as "unscored under this profile" and re-scored
    # transparently on the next tick.
    profile_revision: int = Field(default=1, nullable=False)
    # MT-930 — per-user ``unified_score`` floor for /score. NULL = no
    # floor (legacy). Range 0..100 enforced at the DB layer.
    min_unified_score: int | None = Field(
        default=None,
        sa_column=Column(sa.Integer(), nullable=True),
    )
    # MT-963 — role-archetype catalogue selection. Shape:
    # ``{"prefer": ["fde", ...], "avoid": ["mobile", ...]}``.
    # Read by the deterministic re-rank step; NULL = no boost.
    role_preferences: dict[str, Any] | None = Field(
        default=None,
        sa_column=Column(JSONB, nullable=True),
    )
    # MT-932 — geo bucket multi-select. Shape:
    # ``{"buckets": ["remote_abroad","remote_local","hybrid_local","onsite_local"]}``.
    # NULL = no filter (default — show everything).
    geo_preferences: dict[str, Any] | None = Field(
        default=None,
        sa_column=Column(JSONB, nullable=True),
    )


class UserSession(SQLModel, table=True):
    """App-side session projection; one row per issued GoTrue JWT.

    Lets us revoke without going through GoTrue, and lets us ship a
    ``last_active_at`` independent of GoTrue's refresh window.
    """

    __tablename__ = "user_sessions"

    id: UUID = Field(
        default_factory=uuid4,
        sa_column=Column(PGUUID(as_uuid=True), primary_key=True),
    )
    user_id: UUID = Field(
        sa_column=Column(
            PGUUID(as_uuid=True),
            ForeignKey(_FK_USERS_ID, ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
    )
    jwt_id: str = Field(nullable=False, unique=True)  # the JWT ``jti`` claim
    refresh_token_hash: str | None = Field(default=None)
    last_active_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_column=Column(TIMESTAMP(timezone=True), nullable=False),
    )
    expires_at: datetime = Field(
        sa_column=Column(TIMESTAMP(timezone=True), nullable=False),
    )
    # MT-141: column on disk is INET (migration 2026_04_26_0003 retypes
    # the legacy TEXT column). Explicit ``Column(INET)`` here keeps the
    # asyncpg type tag aligned so a fresh /auth/callback insert works
    # against both legacy (post-migration) and brand-new databases.
    ip: str | None = Field(default=None, sa_column=Column(INET))
    user_agent: str | None = Field(default=None)
    revoked_at: datetime | None = Field(
        default=None,
        sa_column=Column(TIMESTAMP(timezone=True)),
    )


class AgentRun(SQLModel, table=True):
    """One RQ job lifecycle row — owned by MT-11.

    Captures the full timeline of a curated-registry job (daemon tick,
    onboarding first-run, score fan-out) per user. Append-only audit
    telemetry; the corpus tables (``job_listings``, ``job_scores``,
    ``agent_*``) are untouched by this row's lifecycle.

    Status transitions are linear: ``queued`` → ``running`` →
    (``succeeded`` | ``failed`` | ``cancelled``). The runner writes
    ``cancel_signaled = TRUE`` when ``/agent/stop`` publishes the
    Redis pub/sub cancel; the worker observes it and flips
    ``status = 'cancelled'`` at the next 300 ms tick boundary.
    """

    __tablename__ = "agent_runs"
    __table_args__ = (
        Index(
            "idx_agent_runs_user_status_created",
            "user_id",
            "status",
            "created_at",
        ),
        Index("idx_agent_runs_user_created", "user_id", "created_at"),
    )

    id: UUID = Field(
        default_factory=uuid4,
        sa_column=Column(PGUUID(as_uuid=True), primary_key=True),
    )
    user_id: UUID = Field(
        sa_column=Column(
            PGUUID(as_uuid=True),
            ForeignKey(_FK_USERS_ID, ondelete="CASCADE"),
            nullable=False,
        ),
    )
    registry_name: str = Field(nullable=False)
    # Stored as the underlying enum text — SQLModel maps the string to
    # the Postgres ``agent_run_status`` ENUM via the migration.
    status: str = Field(default="queued", nullable=False)
    started_at: datetime | None = Field(
        default=None,
        sa_column=Column(TIMESTAMP(timezone=True)),
    )
    finished_at: datetime | None = Field(
        default=None,
        sa_column=Column(TIMESTAMP(timezone=True)),
    )
    exit_code: int | None = Field(default=None)
    log_tail: str | None = Field(default=None)
    pid: int | None = Field(default=None)
    cancel_signaled: bool = Field(default=False, nullable=False)
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_column=Column(TIMESTAMP(timezone=True), nullable=False),
    )


class BillingAccount(SQLModel, table=True):
    """1:1 billing-side projection of a HireEx ``users`` row (MT-09).

    The runtime ``users.billing_customer_id`` column is the live join
    key; this row carries the audit-friendly metadata (provider name,
    account status, presentment currency) that finance reporting needs
    without having to hit the LS API. Provider-agnostic shape per
    amendment 2026-04-25-c — Lemon Squeezy is v1, native Stripe later.
    """

    __tablename__ = "billing_accounts"

    id: UUID = Field(
        default_factory=uuid4,
        sa_column=Column(PGUUID(as_uuid=True), primary_key=True),
    )
    user_id: UUID = Field(
        sa_column=Column(
            PGUUID(as_uuid=True),
            ForeignKey(_FK_USERS_ID, ondelete="CASCADE"),
            nullable=False,
            unique=True,
        ),
    )
    provider: str = Field(default="lemonsqueezy", nullable=False)
    external_customer_id: str | None = Field(default=None)
    status: str = Field(default="active", nullable=False)
    presentment_currency: str = Field(default="USD", nullable=False)
    metadata_json: dict[str, Any] = Field(
        default_factory=dict,
        sa_column=Column(JSONB),
    )
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_column=Column(TIMESTAMP(timezone=True), nullable=False),
    )
    updated_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_column=Column(TIMESTAMP(timezone=True), nullable=False),
    )


class SubscriptionSnapshot(SQLModel, table=True):
    """Append-only history row per LS ``subscription_*`` event (MT-09).

    The latest row per ``user_id`` is the audit reflection of the live
    ``users.plan`` / ``users.plan_renews_at`` state; gating still reads
    the runtime column. ``raw_event_id`` lets us trace each snapshot to
    the originating webhook for replay analysis.
    """

    __tablename__ = "subscription_snapshots"
    __table_args__ = (
        Index(
            "idx_sub_snapshots_user_captured",
            "user_id",
            "captured_at",
        ),
    )

    id: UUID = Field(
        default_factory=uuid4,
        sa_column=Column(PGUUID(as_uuid=True), primary_key=True),
    )
    user_id: UUID = Field(
        sa_column=Column(
            PGUUID(as_uuid=True),
            ForeignKey(_FK_USERS_ID, ondelete="CASCADE"),
            nullable=False,
        ),
    )
    external_subscription_id: str | None = Field(default=None)
    plan: str = Field(nullable=False)
    status: str = Field(nullable=False)
    current_period_start: datetime | None = Field(
        default=None,
        sa_column=Column(TIMESTAMP(timezone=True)),
    )
    current_period_end: datetime | None = Field(
        default=None,
        sa_column=Column(TIMESTAMP(timezone=True)),
    )
    cancel_at_period_end: bool = Field(default=False, nullable=False)
    raw_event_id: str | None = Field(default=None)
    metadata_json: dict[str, Any] = Field(
        default_factory=dict,
        sa_column=Column(JSONB),
    )
    captured_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_column=Column(TIMESTAMP(timezone=True), nullable=False),
    )


class EntitlementSnapshot(SQLModel, table=True):
    """Derived feature matrix per cycle, captured for finance audit (MT-09)."""

    __tablename__ = "entitlement_snapshots"
    __table_args__ = (
        Index(
            "idx_ent_snapshots_user_captured",
            "user_id",
            "captured_at",
        ),
    )

    id: UUID = Field(
        default_factory=uuid4,
        sa_column=Column(PGUUID(as_uuid=True), primary_key=True),
    )
    user_id: UUID = Field(
        sa_column=Column(
            PGUUID(as_uuid=True),
            ForeignKey(_FK_USERS_ID, ondelete="CASCADE"),
            nullable=False,
        ),
    )
    plan: str = Field(nullable=False)
    features_json: dict[str, Any] = Field(
        default_factory=dict,
        sa_column=Column(JSONB),
    )
    captured_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_column=Column(TIMESTAMP(timezone=True), nullable=False),
    )


class InvoiceSnapshot(SQLModel, table=True):
    """One row per LS invoice — finance reporting + customer history."""

    __tablename__ = "invoice_snapshots"
    __table_args__ = (
        Index(
            "idx_invoice_snapshots_user_captured",
            "user_id",
            "captured_at",
        ),
    )

    id: UUID = Field(
        default_factory=uuid4,
        sa_column=Column(PGUUID(as_uuid=True), primary_key=True),
    )
    user_id: UUID = Field(
        sa_column=Column(
            PGUUID(as_uuid=True),
            ForeignKey(_FK_USERS_ID, ondelete="CASCADE"),
            nullable=False,
        ),
    )
    external_invoice_id: str | None = Field(default=None)
    amount_due_cents: int = Field(default=0, nullable=False)
    # Net revenue (LS subtotal, ex-tax) — replaces the old gross-only field.
    amount_paid_cents: int = Field(default=0, nullable=False)
    # LS-remitted tax component; NULL on legacy rows pre-migration.
    tax_cents: int | None = Field(default=None)
    # Customer-facing gross charge = amount_paid_cents + tax_cents.
    gross_cents: int | None = Field(default=None)
    currency: str = Field(default="USD", nullable=False)
    status: str = Field(nullable=False)
    hosted_invoice_url: str | None = Field(default=None)
    metadata_json: dict[str, Any] = Field(
        default_factory=dict,
        sa_column=Column(JSONB),
    )
    captured_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_column=Column(TIMESTAMP(timezone=True), nullable=False),
    )


class PlanPrice(SQLModel, table=True):
    """Current LS price/variant id per plan slug (MT-09).

    The seed script (``scripts/seed_lemonsqueezy.py``) writes one
    ``active=TRUE`` row per ``plan ∈ {plus, pro}``. The partial unique
    index ``uq_plan_prices_active`` keeps the "exactly one active price
    per plan" invariant; older rows survive with ``active=FALSE`` so
    price history is auditable.
    """

    __tablename__ = "plan_prices"

    id: UUID = Field(
        default_factory=uuid4,
        sa_column=Column(PGUUID(as_uuid=True), primary_key=True),
    )
    plan: str = Field(nullable=False)
    provider: str = Field(default="lemonsqueezy", nullable=False)
    external_product_id: str | None = Field(default=None)
    external_price_id: str = Field(nullable=False)
    currency: str = Field(default="USD", nullable=False)
    amount_cents: int = Field(nullable=False)
    interval: str = Field(default="month", nullable=False)
    active: bool = Field(default=True, nullable=False)
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_column=Column(TIMESTAMP(timezone=True), nullable=False),
    )
    updated_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_column=Column(TIMESTAMP(timezone=True), nullable=False),
    )


class WebhookInbox(SQLModel, table=True):
    """At-least-once delivery idempotency for billing webhooks (MT-09).

    ``(provider, event_id)`` is UNIQUE — a re-delivered LS event hits
    ``ON CONFLICT DO NOTHING`` and the HTTP route returns 200
    immediately without re-running the dispatcher. ``error`` + ``attempts``
    feed the MT-13 reconcile sweep that retries failed handlers.
    """

    __tablename__ = "webhook_inbox"
    __table_args__ = (
        UniqueConstraint(
            "provider",
            "event_id",
            name="uq_webhook_inbox_provider_event",
        ),
        # MT-583: GIN containment index on the raw payload — admin
        # triage queries reach for ``payload @> '{...}'`` to locate a
        # specific webhook by field, and a seq scan blew past the
        # statement timeout on a 30 K-row corpus.
        Index(
            "gin_webhook_inbox_payload",
            "payload",
            postgresql_using="gin",
            postgresql_ops={"payload": "jsonb_path_ops"},
        ),
    )

    id: UUID = Field(
        default_factory=uuid4,
        sa_column=Column(PGUUID(as_uuid=True), primary_key=True),
    )
    provider: str = Field(nullable=False)
    event_id: str = Field(nullable=False)
    kind: str | None = Field(default=None)
    payload: dict[str, Any] = Field(
        default_factory=dict,
        sa_column=Column(JSONB),
    )
    received_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_column=Column(TIMESTAMP(timezone=True), nullable=False),
    )
    processed_at: datetime | None = Field(
        default=None,
        sa_column=Column(TIMESTAMP(timezone=True)),
    )
    error: str | None = Field(default=None)
    attempts: int = Field(default=0, nullable=False)


class ScoreReuseAudit(SQLModel, table=True):
    """One row per shadow-mode evaluation in the cross-user reuse path (MT-07).

    Recorded when the wrapper finds a viable donor while
    ``HIREEX_SCORING__USER_SIM_SHADOW=true``: the LLM call still fires
    and lands in ``job_scores``, the would-have-been-copied unified
    score lands here together with the actual LLM unified score and
    the absolute ``agreement_delta``. MT-15 reads from this table to
    decide whether — and at what τ — to flip shadow off.

    Append-only telemetry; the retention sweep belongs to MT-13.
    ``donor_user_id`` is ``ON DELETE SET NULL`` so a donor account
    deletion does not erase the historical agreement series.
    """

    __tablename__ = "score_reuse_audit"
    __table_args__ = (
        Index(
            "idx_score_reuse_audit_user_created",
            "user_id",
            "created_at",
        ),
        # MT-581: ``job_id`` carries ``ON DELETE CASCADE`` against
        # ``job_listings.id`` — every parent delete fans out into a seq
        # scan of the audit table without this btree. The donor index
        # already declared elsewhere does NOT help; the planner needs
        # the FK column itself.
        Index("idx_score_reuse_audit_job_id", "job_id"),
    )

    id: int | None = Field(default=None, primary_key=True)
    user_id: UUID = Field(
        sa_column=Column(
            PGUUID(as_uuid=True),
            ForeignKey(_FK_USERS_ID, ondelete="CASCADE"),
            nullable=False,
        ),
    )
    job_id: int = Field(
        sa_column=Column(
            ForeignKey(_FK_JOB_LISTINGS_ID, ondelete="CASCADE"),
            nullable=False,
        ),
    )
    donor_user_id: UUID | None = Field(
        default=None,
        sa_column=Column(
            PGUUID(as_uuid=True),
            ForeignKey(_FK_USERS_ID, ondelete="SET NULL"),
            nullable=True,
        ),
    )
    similarity: float = Field(nullable=False)
    llm_score_unified: float | None = Field(default=None)
    copied_score_unified: float = Field(nullable=False)
    agreement_delta: float | None = Field(default=None)
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_column=Column(TIMESTAMP(timezone=True), nullable=False),
    )


class ModelCall(SQLModel, table=True):
    """Per-LLM-call audit row (MT-16).

    Append-only — one row per ``core.billing.wallet.consume_call`` even
    for free-tier models (cost columns clamp to zero). Rendered on
    ``GET /wallet`` as the "recent calls" tail and consumed by finance
    reconciliation jobs that walk the model spend by tier.
    """

    __tablename__ = "model_calls"
    __table_args__ = (
        Index("idx_model_calls_user_created", "user_id", "created_at"),
        Index("idx_model_calls_model_created", "model", "created_at"),
        # MT-581: ``job_id`` carries ``ON DELETE SET NULL`` against
        # ``job_listings.id``. With ``model_calls`` growing ~30 K
        # rows/day, retention sweeps that touch even one parent row
        # seq-scanned the whole audit table — the partial index keeps
        # the index tiny while still covering every cascade lookup.
        Index(
            "idx_model_calls_job_id",
            "job_id",
            postgresql_where=text("job_id IS NOT NULL"),
        ),
    )

    # MT-143: column on disk is BIGSERIAL; map the model PK to BIGINT so
    # SQLAlchemy / SQLModel autogenerate diffs report zero drift and the
    # binding cannot overflow at 2^31 rows.
    id: int | None = Field(
        default=None,
        sa_column=Column(
            sa.BigInteger,
            primary_key=True,
            autoincrement=True,
        ),
    )
    user_id: UUID = Field(
        sa_column=Column(
            PGUUID(as_uuid=True),
            ForeignKey(_FK_USERS_ID, ondelete="CASCADE"),
            nullable=False,
        ),
    )
    job_id: int | None = Field(
        default=None,
        sa_column=Column(
            ForeignKey(_FK_JOB_LISTINGS_ID, ondelete="SET NULL"),
            nullable=True,
        ),
    )
    model: str = Field(nullable=False)
    prompt_tokens: int | None = Field(default=None)
    completion_tokens: int | None = Field(default=None)
    cost_cents_actual: int = Field(default=0, nullable=False)
    cost_cents_charged: int = Field(default=0, nullable=False)
    or_generation_id: str | None = Field(default=None)
    tier_min: str | None = Field(default=None)
    # MT-23: lifecycle tag for the cost-runaway defence-in-depth chain.
    # ``'authorising'`` is written by L3 (wallet pre-row) before the OR
    # call lands; the OR-result flips it to ``'completed'`` on 2xx or
    # ``'rejected_by_or'`` on 402 (= an L1/L2/L3 escape). The default is
    # ``'completed'`` so existing rows pre-MT-23 keep working.
    status: str = Field(default="completed", nullable=False)
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_column=Column(TIMESTAMP(timezone=True), nullable=False),
    )


class WalletLedger(SQLModel, table=True):
    """Signed-amount append-only wallet journal (MT-16).

    The wallet's source of truth for "how did the balance get here?".
    Every ``topup`` / ``spend`` / ``monthly_credit_refill`` / ``refund``
    / ``manual_adjustment`` writes a row; the running
    ``balance_after_cents`` snapshot is the canonical post-image used
    by finance reconciliation.
    """

    __tablename__ = "wallet_ledger"
    __table_args__ = (Index("idx_wallet_ledger_user_created", "user_id", "created_at"),)

    id: int | None = Field(default=None, primary_key=True)
    user_id: UUID = Field(
        sa_column=Column(
            PGUUID(as_uuid=True),
            ForeignKey(_FK_USERS_ID, ondelete="CASCADE"),
            nullable=False,
        ),
    )
    kind: str = Field(nullable=False)
    amount_cents: int = Field(nullable=False)
    balance_after_cents: int = Field(nullable=False)
    ref_table: str | None = Field(default=None)
    ref_id: str | None = Field(default=None)
    note: str | None = Field(default=None)
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_column=Column(TIMESTAMP(timezone=True), nullable=False),
    )


class CompaniesSeed(SQLModel, table=True):
    """Seed table of Israeli tech companies (MT-360).

    Sourced from ``mluggy/techmap`` (MIT-licensed); ~7,950 active
    companies geocoded against ``ica.justice.gov.il``. Keyed on
    ``cp_number`` (ח.פ — the 9-digit Israeli company-registry id),
    which is also the upstream JSON filename. ATS handle columns
    (``greenhouse_id`` / ``lever_id`` / ``breezy_id`` / ``comeet_id``)
    feed :func:`core.sources.ats_extractor.resolve_ats_url` so the
    ingest planner prefers a canonical JD-listing URL over a Tavily
    fan-out when both are available.

    See ``dev/runbooks/data-sources.md`` for the import script and
    re-pull cadence.
    """

    __tablename__ = "companies_seed"
    __table_args__ = (
        Index("idx_companies_seed_active", "is_active"),
        Index("idx_companies_seed_greenhouse", "greenhouse_id"),
        Index("idx_companies_seed_lever", "lever_id"),
        Index("idx_companies_seed_breezy", "breezy_id"),
        Index("idx_companies_seed_comeet", "comeet_id"),
        # MT-583: GIN containment index on ``addresses`` — the MT-360
        # ingest planner pulls by ``addresses[*].city`` and currently
        # filters client-side; a containment query on a city/region
        # blob seq-scans the full 7,950-row table without this index.
        Index(
            "gin_companies_seed_addresses",
            "addresses",
            postgresql_using="gin",
            postgresql_ops={"addresses": "jsonb_path_ops"},
        ),
    )

    cp_number: str = Field(primary_key=True, max_length=16)
    name: str = Field(nullable=False)
    description: str | None = Field(default=None)
    category_id: int | None = Field(default=None)
    size_band: str | None = Field(default=None, max_length=4)
    website_url: str | None = Field(default=None)
    careers_url: str | None = Field(default=None)
    # Legacy dataset identifiers; columns kept for schema parity with
    # migration 2026_04_26_0018, no longer populated by the importer.
    linkedin_id: str | None = Field(default=None)
    linkedin_num: str | None = Field(default=None)
    crunchbase_id: str | None = Field(default=None)
    ivc_id: str | None = Field(default=None)
    finder_id: str | None = Field(default=None)
    x_id: str | None = Field(default=None)
    facebook_id: str | None = Field(default=None)
    breezy_id: str | None = Field(default=None)
    comeet_id: str | None = Field(default=None)
    greenhouse_id: str | None = Field(default=None)
    lever_id: str | None = Field(default=None)
    addresses: list[dict[str, Any]] | None = Field(
        default=None,
        sa_column=Column(JSONB),
    )
    is_multinational: bool = Field(default=False, nullable=False)
    is_active: bool = Field(default=True, nullable=False)
    created_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_column=Column(TIMESTAMP(timezone=True), nullable=False),
    )
    updated_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_column=Column(TIMESTAMP(timezone=True), nullable=False),
    )


# Register agent_* tables on SQLModel.metadata so env.py's autogenerate sees them.
from core.agents import models as _agent_models  # noqa: E402, F401
