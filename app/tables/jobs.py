"""Canonical shared postings and per-user job pivots.

``job_postings`` is one shared corpus: all rows are readable, and writes happen
only through the narrow SECURITY DEFINER ``upsert_job_posting`` function created
by migration ``0005_jobs``; near-duplicate pointers are written only through
``link_job_duplicate`` from ``0006_ingest``. Direct table writes remain denied by
row-level security even when a forged transaction setting is present. ``user_job_states``
is the per-user pivot over that corpus; row-level security limits both visibility
and writes to the identity stamped on the transaction. Neither table grants a
user the right to rewrite another user's state or the canonical posting.
"""

from __future__ import annotations

import json
from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Numeric, String, Text, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from app.tables.base import Base
from domain.jobs import JobPosting, dedup_key

UPSERT_SQL = text(
    """
    SELECT public.upsert_job_posting(
        :dedup_key, :source, :source_job_id, :url, :title, :company, :location,
        :work_type, :salary_min, :salary_max, :salary_currency, :salary_period,
        CAST(:keywords AS jsonb), :description, :attribution, :posted_at,
        :collected_at, :first_seen_at, :last_seen_at
    )
    """
)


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
    work_type: Mapped[str | None] = mapped_column(String(16))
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


class JobDuplicateLinkRow(Base):
    """A near-duplicate pointer written only through the definer function."""

    __tablename__ = "job_duplicate_links"
    __table_args__ = (Index("job_duplicate_links_duplicate_of_idx", "duplicate_of"),)

    posting_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("job_postings.id", ondelete="CASCADE"),
        primary_key=True,
    )
    duplicate_of: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        ForeignKey("job_postings.id", ondelete="CASCADE"),
        nullable=False,
    )
    similarity: Mapped[Decimal] = mapped_column(Numeric(5, 4), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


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
        "keywords": json.dumps(list(posting.keywords), separators=(",", ":")),
        "description": posting.description,
        "attribution": posting.attribution,
        "posted_at": posting.posted_at,
        "collected_at": posting.collected_at,
        "first_seen_at": posting.first_seen_at,
        "last_seen_at": posting.last_seen_at,
    }


async def upsert_posting(session: AsyncSession, posting: JobPosting) -> JobPostingRow:
    """Insert a canonical posting or merge it into the existing row.

    The call goes through the fixed, SECURITY DEFINER ``upsert_job_posting``
    function; direct table writes are not part of the application role's path.
    The function preserves the first observation and original source URL and
    attribution, keeps ``last_seen_at``/``collected_at`` monotonic, ignores stale
    observations, and refuses to erase grounded optional fields with a sparse
    newer payload. The dedup key is computed by :func:`domain.jobs.dedup_key` and
    is unique, so a repeated ingest cannot create a copy.
    """

    posting_id: UUID = (await session.execute(UPSERT_SQL, _posting_values(posting))).scalar_one()
    row = await session.get(JobPostingRow, posting_id)
    if row is None:
        raise RuntimeError("upserted job posting is not visible")
    return row


LINK_DUPLICATE_SQL = text(
    """
    SELECT public.link_job_duplicate(:posting_id, :duplicate_of, :similarity)
    """
)


async def link_duplicate(
    session: AsyncSession, posting_id: UUID, duplicate_of: UUID, similarity: float
) -> bool:
    """Record one near-duplicate pointer through the narrow definer function.

    The database enforces a distinct, non-self pair and the 0.97 similarity
    floor; a repeated call is idempotent and returns ``False`` when the link
    already existed.
    """

    created: bool = (
        await session.execute(
            LINK_DUPLICATE_SQL,
            {
                "posting_id": posting_id,
                "duplicate_of": duplicate_of,
                "similarity": similarity,
            },
        )
    ).scalar_one()
    return created
