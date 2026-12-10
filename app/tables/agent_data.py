"""Per-user discovery inputs and observations.

``watched_companies`` is a named preference; a board slug exists only when the
owner typed one together with its source, so no company name is ever turned into
a board guess. ``agent_signals`` and ``agent_signal_consumptions`` are
append-only observations: a signal is written once and a consumption marks it
seen once, and database triggers refuse mutation even for the table owner. A
signal is grounded to a watched company at insert time but keeps no foreign key
to that company, so deleting a preference never rewrites observation history.
``agent_queries`` records an intended search before it fires, ``agent_probes``
caches a model answer for thirty days by kind and input hash, and
``hunt_results`` grounds a discovery outcome to an existing posting rather than
a fabricated URL.

Every table is per-user with row-level security; visibility and writes are
limited to the identity stamped on the transaction.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy import text as sa_text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

from app.tables.base import Base
from domain.sources.signals import SIGNAL_CHANNELS

COMPANY_SOURCES: tuple[str, ...] = ("greenhouse", "lever", "ashby")
SIGNAL_CHANNELS_WITH_SEARCH: tuple[str, ...] = (*SIGNAL_CHANNELS, "web_search")
SIGNAL_RESOLUTIONS: tuple[str, ...] = ("resolved", "ambiguous", "unresolved")
SIGNAL_CLASSIFICATIONS: tuple[str, ...] = (
    "not_configured",
    "deterministic",
    "model",
    "error",
)
QUERY_INTENTS: tuple[str, ...] = ("seed", "expansion_probe", "recovery")
QUERY_CHANNELS: tuple[str, ...] = ("web_search", "board", "hn", "funding_rss")
PROBE_KINDS: tuple[str, ...] = (
    "classify_signal",
    "relevance_gate",
    "boot_decomposition",
)
MAX_COMPANY_NAME = 200
MAX_SLUG = 100
MAX_QUERY_TEXT = 500
MAX_INPUT_HASH = 64


def _in(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{value}'" for value in values)


class WatchedCompanyRow(Base):
    __tablename__ = "watched_companies"
    __table_args__ = (
        UniqueConstraint("id", "user_id", name="watched_companies_id_user_id_key"),
        UniqueConstraint("user_id", "name_key", name="watched_companies_user_name_key"),
        Index("watched_companies_user_name_idx", "user_id", "name"),
        CheckConstraint(
            "char_length(name) BETWEEN 1 AND 200",
            name="watched_companies_name_check",
        ),
        CheckConstraint(
            f"source IS NULL OR source IN ({_in(COMPANY_SOURCES)})",
            name="watched_companies_source_check",
        ),
        CheckConstraint(
            "(source IS NULL AND slug IS NULL) OR (source IS NOT NULL AND slug IS NOT NULL)",
            name="watched_companies_slug_pair_check",
        ),
        CheckConstraint(
            "slug IS NULL OR char_length(slug) BETWEEN 1 AND 100",
            name="watched_companies_slug_check",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    user_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    name_key: Mapped[str] = mapped_column(Text, nullable=False)
    source: Mapped[str | None] = mapped_column(String(16))
    slug: Mapped[str | None] = mapped_column(String(MAX_SLUG))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


class AgentSignalRow(Base):
    __tablename__ = "agent_signals"
    __table_args__ = (
        UniqueConstraint("id", "user_id", name="agent_signals_id_user_id_key"),
        UniqueConstraint(
            "user_id", "channel", "source_url", name="agent_signals_user_source_key"
        ),
        Index("agent_signals_user_observed_idx", "user_id", "observed_at", "id"),
        Index("agent_signals_user_channel_idx", "user_id", "channel"),
        Index("agent_signals_user_resolution_idx", "user_id", "resolution"),
        Index("agent_signals_user_company_idx", "user_id", "company_id"),
        CheckConstraint(
            f"channel IN ({_in(SIGNAL_CHANNELS_WITH_SEARCH)})",
            name="agent_signals_channel_check",
        ),
        CheckConstraint(
            f"resolution IN ({_in(SIGNAL_RESOLUTIONS)})",
            name="agent_signals_resolution_check",
        ),
        CheckConstraint(
            f"classification IN ({_in(SIGNAL_CLASSIFICATIONS)})",
            name="agent_signals_classification_check",
        ),
        CheckConstraint(
            "(resolution = 'resolved') = (company_id IS NOT NULL)",
            name="agent_signals_company_grounding_check",
        ),
        CheckConstraint(
            "strength >= 0 AND strength <= 1", name="agent_signals_strength_check"
        ),
        ForeignKeyConstraint(
            ["run_id", "user_id"],
            ["discovery_runs.id", "discovery_runs.user_id"],
            name="agent_signals_run_id_user_id_fkey",
            ondelete="CASCADE",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    user_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    run_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True))
    channel: Mapped[str] = mapped_column(String(20), nullable=False)
    source_url: Mapped[str] = mapped_column(Text, nullable=False)
    source_text: Mapped[str] = mapped_column(Text, nullable=False)
    mentions: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    strength: Mapped[Decimal] = mapped_column(Numeric(5, 4), nullable=False)
    resolution: Mapped[str] = mapped_column(String(16), nullable=False)
    company_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True))
    classification: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default=text("'not_configured'")
    )
    model: Mapped[str | None] = mapped_column(String(120))
    details: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


class AgentSignalConsumptionRow(Base):
    __tablename__ = "agent_signal_consumptions"
    __table_args__ = (
        Index("agent_signal_consumptions_user_idx", "user_id", "consumed_at"),
        ForeignKeyConstraint(
            ["signal_id", "user_id"],
            ["agent_signals.id", "agent_signals.user_id"],
            name="agent_signal_consumptions_signal_id_user_id_fkey",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["run_id", "user_id"],
            ["discovery_runs.id", "discovery_runs.user_id"],
            name="agent_signal_consumptions_run_id_user_id_fkey",
            ondelete="CASCADE",
        ),
    )

    signal_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    user_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    run_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True))
    consumed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class AgentQueryRow(Base):
    __tablename__ = "agent_queries"
    __table_args__ = (
        UniqueConstraint("id", "user_id", name="agent_queries_id_user_id_key"),
        UniqueConstraint(
            "user_id", "text", "intent", "channel", name="agent_queries_user_text_key"
        ),
        Index("agent_queries_user_created_idx", "user_id", "created_at", "id"),
        Index("agent_queries_user_intent_idx", "user_id", "intent"),
        CheckConstraint(
            "char_length(text) BETWEEN 1 AND 500", name="agent_queries_text_check"
        ),
        CheckConstraint(
            f"intent IN ({_in(QUERY_INTENTS)})", name="agent_queries_intent_check"
        ),
        CheckConstraint(
            f"channel IN ({_in(QUERY_CHANNELS)})", name="agent_queries_channel_check"
        ),
        CheckConstraint("yield_count >= 0", name="agent_queries_yield_check"),
        CheckConstraint(
            "cost_decay > 0 AND cost_decay <= 1", name="agent_queries_decay_check"
        ),
        ForeignKeyConstraint(
            ["run_id", "user_id"],
            ["discovery_runs.id", "discovery_runs.user_id"],
            name="agent_queries_run_id_user_id_fkey",
            ondelete="CASCADE",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, server_default=sa_text("gen_random_uuid()")
    )
    user_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    run_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True))
    text: Mapped[str] = mapped_column(Text, nullable=False)
    intent: Mapped[str] = mapped_column(String(20), nullable=False)
    channel: Mapped[str] = mapped_column(String(20), nullable=False)
    filters: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=sa_text("'{}'::jsonb")
    )
    priority: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=sa_text("0")
    )
    fired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    yield_count: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=sa_text("0")
    )
    cost_decay: Mapped[Decimal] = mapped_column(
        Numeric(6, 4), nullable=False, server_default=sa_text("1.0")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=sa_text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=sa_text("now()")
    )


class AgentProbeRow(Base):
    __tablename__ = "agent_probes"
    __table_args__ = (
        UniqueConstraint(
            "user_id", "kind", "input_hash", name="agent_probes_user_input_key"
        ),
        Index("agent_probes_user_created_idx", "user_id", "created_at", "id"),
        Index("agent_probes_user_kind_idx", "user_id", "kind"),
        CheckConstraint(f"kind IN ({_in(PROBE_KINDS)})", name="agent_probes_kind_check"),
        CheckConstraint(
            "char_length(input_hash) = 64", name="agent_probes_input_hash_check"
        ),
        ForeignKeyConstraint(
            ["run_id", "user_id"],
            ["discovery_runs.id", "discovery_runs.user_id"],
            name="agent_probes_run_id_user_id_fkey",
            ondelete="CASCADE",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    user_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    run_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True))
    kind: Mapped[str] = mapped_column(String(24), nullable=False)
    input_hash: Mapped[str] = mapped_column(String(MAX_INPUT_HASH), nullable=False)
    output: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    model: Mapped[str] = mapped_column(String(120), nullable=False)
    tokens: Mapped[int | None] = mapped_column(Integer)
    duration_ms: Mapped[Decimal | None] = mapped_column(Numeric(12, 3))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class HuntResultRow(Base):
    __tablename__ = "hunt_results"
    __table_args__ = (
        UniqueConstraint("user_id", "posting_id", name="hunt_results_user_posting_key"),
        Index("hunt_results_user_created_idx", "user_id", "created_at", "id"),
        Index("hunt_results_user_run_idx", "user_id", "run_id"),
        Index("hunt_results_user_source_idx", "user_id", "source"),
        ForeignKeyConstraint(
            ["run_id", "user_id"],
            ["discovery_runs.id", "discovery_runs.user_id"],
            name="hunt_results_run_id_user_id_fkey",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["query_id", "user_id"],
            ["agent_queries.id", "agent_queries.user_id"],
            name="hunt_results_query_id_user_id_fkey",
            ondelete="SET NULL",
        ),
        ForeignKeyConstraint(
            ["posting_id"],
            ["job_postings.id"],
            name="hunt_results_posting_id_fkey",
            ondelete="CASCADE",
        ),
    )

    id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    user_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    run_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    query_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True))
    company_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True))
    posting_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    source: Mapped[str] = mapped_column(String(64), nullable=False)
    url: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


__all__ = [
    "COMPANY_SOURCES",
    "MAX_COMPANY_NAME",
    "MAX_QUERY_TEXT",
    "PROBE_KINDS",
    "QUERY_CHANNELS",
    "QUERY_INTENTS",
    "SIGNAL_CHANNELS_WITH_SEARCH",
    "SIGNAL_CLASSIFICATIONS",
    "SIGNAL_RESOLUTIONS",
    "AgentProbeRow",
    "AgentQueryRow",
    "AgentSignalConsumptionRow",
    "AgentSignalRow",
    "HuntResultRow",
    "WatchedCompanyRow",
]
