"""Per-user job scores with row-level security.

One row per (user, posting) records the adapted score, the raw model-fit score,
the deterministic formula inputs, the model's criteria/evidence/missing
requirements, its tailoring narrative, and the provider receipt (model, usage,
cost). Visibility and writes are limited to the identity stamped on the
transaction; another user cannot read or alter these rows.

``formula_version`` 1 rows predate the v2 assessment contract: their
``assessment``/multipliers/tier/recommendation stay empty (``{}``/``NULL``)
and are never reinterpreted. Version 2 rows store the full nine-field
assessment, the haircut/age multipliers and tier/recommendation; ``score`` is
the v2 final and ``raw_score``/``model_fit`` the positive base.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, Integer, Numeric, String, Text, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.tables.base import Base


class JobScoreRow(Base):
    __tablename__ = "job_scores"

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
    score: Mapped[Decimal] = mapped_column(Numeric(8, 4), nullable=False)
    raw_score: Mapped[Decimal] = mapped_column(Numeric(8, 4), nullable=False)
    model_fit: Mapped[Decimal] = mapped_column(Numeric(8, 4), nullable=False)
    freshness: Mapped[Decimal] = mapped_column(Numeric(8, 4), nullable=False)
    criteria: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    evidence: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    missing_requirements: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    reasoning: Mapped[str] = mapped_column(Text, nullable=False)
    tailoring: Mapped[str] = mapped_column(Text, nullable=False)
    model: Mapped[str] = mapped_column(String(120), nullable=False)
    requested_model: Mapped[str] = mapped_column(String(120), nullable=False)
    # Exact selected provider/route/account/controls/credential binding. This is
    # a one-way digest; API receipts never expose it or the underlying key.
    # Legacy NULL rows miss the cache once and are upgraded on the next score.
    model_config_fingerprint: Mapped[str | None] = mapped_column(String(64))
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    prompt_tokens: Mapped[int | None] = mapped_column(Integer)
    completion_tokens: Mapped[int | None] = mapped_column(Integer)
    total_tokens: Mapped[int | None] = mapped_column(Integer)
    cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))
    latency_ms: Mapped[Decimal | None] = mapped_column(Numeric(12, 3))
    posting_hash: Mapped[str | None] = mapped_column(String(64))
    profile_version: Mapped[int] = mapped_column(Integer, nullable=False)
    formula_version: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("1"), default=1
    )
    assessment: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb"), default=dict
    )
    haircut_multiplier: Mapped[Decimal | None] = mapped_column(Numeric(8, 4))
    age_multiplier: Mapped[Decimal | None] = mapped_column(Numeric(8, 4))
    tier: Mapped[str | None] = mapped_column(String(8))
    recommendation: Mapped[str | None] = mapped_column(String(16))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
