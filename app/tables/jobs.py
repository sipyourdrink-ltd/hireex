"""Canonical shared postings and per-user job pivots.

``job_postings`` is one shared corpus: all rows are readable, and only a
trusted ingest transaction may insert or update them. ``user_job_states`` is the
per-user pivot over that corpus; row-level security limits both visibility and
writes to the identity stamped on the transaction. Neither table grants a user
the right to rewrite another user's state or the canonical posting.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Numeric,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from app.tables.base import Base
from domain.jobs import JobPosting, dedup_key

JOB_INGEST_SETTING = "app.job_ingest"


class JobPostingRow(Base):
    __tablename__ = "job_postings"
    __table_args__ = (
        Index("job_postings_company_idx", "company"),
        Index("job_postings_collected_at_idx", "collected_at"),
    )

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )
    dedup_key: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    source: Mapped[str] = mapped_column(String(64), nullable=False)
    source_job_id: Mapped[str | None] = mapped_column(String(255))
    url: Mapped[str] = mapped_column(Text, nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    company: Mapped[str] = mapped_column(Text, nullable=False)
    location: Mapped[str | None] = mapped_column(Text)
    work_type: Mapped[str] = mapped_column(String(16), nullable=False)
    salary_min: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    salary_max: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    salary_currency: Mapped[str | None] = mapped_column(String(3))
    salary_period: Mapped[str | None] = mapped_column(String(16))
    keywords: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    description: Mapped[str] = mapped_column(Text, nullable=False)
    attribution: Mapped[str] = mapped_column(Text, nullable=False)
    posted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    collected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class UserJobStateRow(Base):
    __tablename__ = "user_job_states"
    __table_args__ = (Index("user_job_states_posting_id_idx", "posting_id"),)

    user_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        primary_key=True,
    )
    posting_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("job_postings.id", ondelete="CASCADE"),
        primary_key=True,
    )
    action: Mapped[str] = mapped_column(
        String(16), nullable=False, default="open", server_default=text("'open'")
    )
    archived: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


def _posting_values(posting: JobPosting) -> dict[str, object]:
    return {
        "dedup_key": dedup_key(posting),
        "source": posting.source,
        "source_job_id": posting.source_job_id,
        "url": posting.url,
        "title": posting.title,
        "company": posting.company,
        "location": posting.location,
        "work_type": posting.work_type,
        "salary_min": posting.salary_min,
        "salary_max": posting.salary_max,
        "salary_currency": posting.salary_currency,
        "salary_period": posting.salary_period,
        "keywords": list(posting.keywords),
        "description": posting.description,
        "attribution": posting.attribution,
        "posted_at": posting.posted_at,
        "collected_at": posting.collected_at,
        "first_seen_at": posting.first_seen_at,
        "last_seen_at": posting.last_seen_at,
    }


async def upsert_posting(session: AsyncSession, posting: JobPosting) -> JobPostingRow:
    """Insert a canonical posting or refresh the existing row by its stable key.

    The first observation and its original source URL/attribution are preserved;
    later sightings advance ``last_seen_at`` monotonically and may refresh the
    grounded content. The dedup key is computed by :func:`domain.jobs.dedup_key`
    and is unique in the database, so a repeated ingest cannot create a copy.
    """

    values = _posting_values(posting)
    insert_statement = pg_insert(JobPostingRow).values(**values)
    statement = insert_statement.on_conflict_do_update(
        index_elements=[JobPostingRow.dedup_key],
        set_={
            "title": insert_statement.excluded.title,
            "company": insert_statement.excluded.company,
            "location": insert_statement.excluded.location,
            "work_type": insert_statement.excluded.work_type,
            "salary_min": insert_statement.excluded.salary_min,
            "salary_max": insert_statement.excluded.salary_max,
            "salary_currency": insert_statement.excluded.salary_currency,
            "salary_period": insert_statement.excluded.salary_period,
            "keywords": insert_statement.excluded.keywords,
            "description": insert_statement.excluded.description,
            "posted_at": insert_statement.excluded.posted_at,
            "collected_at": insert_statement.excluded.collected_at,
            "last_seen_at": func.greatest(
                JobPostingRow.last_seen_at, insert_statement.excluded.last_seen_at
            ),
        },
    ).returning(JobPostingRow)
    row: JobPostingRow = (await session.scalars(statement)).one()
    return row


async def enable_job_ingest(session: AsyncSession) -> None:
    """Stamp the trusted ingest context required by the shared-corpus policies."""

    await session.execute(
        text("SELECT set_config(:setting, 'on', true)"),
        {"setting": JOB_INGEST_SETTING},
    )
