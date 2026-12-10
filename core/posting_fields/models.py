"""SQLModel storage for structured posting fields, verbatim evidence, and user overrides."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Any
from uuid import UUID, uuid4

import sqlalchemy as sa
from sqlalchemy import CheckConstraint, Index, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Column, Field, SQLModel

# Exact field names defined by `core.db.models.JobListing` and `api.schemas.JobRow`.
STRUCTURED_FIELD_NAMES: tuple[str, ...] = (
    "role_title",
    "company_title",
    "role_location",
    "work_type",
    "salary_min",
    "salary_max",
    "salary_currency",
    "keywords_extracted",
)


class StructuringStatus(StrEnum):
    """Processing state of a posting's field structuring."""

    PENDING = "pending"
    STRUCTURED = "structured"
    UNPROCESSED_LIMIT = "unprocessed_limit"
    NO_MODEL = "no_model"
    FAILED = "failed"


_JSON_VARIANT = sa.JSON().with_variant(JSONB(), "postgresql")


class PostingFieldRecord(SQLModel, table=True):
    """Per-user structured fields, verbatim evidence quotes, and user corrections."""

    __tablename__ = "posting_field_records"
    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "posting_id",
            name="uq_posting_field_records_user_posting",
        ),
        Index(
            "idx_posting_field_records_user_status",
            "user_id",
            "status",
        ),
        CheckConstraint(
            "status IN ('pending', 'structured', 'unprocessed_limit', 'no_model', 'failed')",
            name="ck_posting_field_records_status",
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
    posting_id: int = Field(nullable=False, index=True)
    status: str = Field(
        default=StructuringStatus.PENDING.value,
        sa_column=Column(sa.String(32), nullable=False),
    )
    status_message: str | None = Field(
        default=None,
        sa_column=Column(sa.String(500), nullable=True),
    )
    raw_text_snapshot: str = Field(
        default="",
        sa_column=Column(sa.Text(), nullable=False),
    )
    extracted_fields_json: dict[str, Any] = Field(
        default_factory=dict,
        sa_column=Column(_JSON_VARIANT, nullable=False),
    )
    evidence_json: dict[str, str] = Field(
        default_factory=dict,
        sa_column=Column(_JSON_VARIANT, nullable=False),
    )
    user_overrides_json: dict[str, Any] = Field(
        default_factory=dict,
        sa_column=Column(_JSON_VARIANT, nullable=False),
    )
    model_used: str | None = Field(
        default=None,
        sa_column=Column(sa.String(160), nullable=True),
    )
    tokens_used: int = Field(default=0, nullable=False)
    processed_at: datetime | None = Field(
        default=None,
        sa_column=Column(sa.DateTime(timezone=True), nullable=True),
    )
    updated_at: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        sa_column=Column(sa.DateTime(timezone=True), nullable=False),
    )
