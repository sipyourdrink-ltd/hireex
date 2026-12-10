"""Signals, queries, probes, watched companies, and grounded hunt results.

Revision ID: 0011_agent_data
Revises: 0010_scoring_hash
Create Date: 2026-12-08

Signals and their consumptions are append-only: the application role may select
and insert, and triggers refuse update or delete even for the table owner. A
signal is either grounded to exactly one watched company in the same tenant or
it is unresolved; there is no free-form "resolved" flag without a company row.
A watched company carries a board slug only when a source and slug were supplied
together, so no name is ever translated into a board guess.

``agent_queries`` stores an intended search before it fires, with an enum intent
and a bounded text. ``agent_probes`` caches one model answer per kind and input
hash for thirty days. ``hunt_results`` references an existing posting and copies
that posting's own source and URL.

Every table enables and forces row-level security and compares ``user_id`` with
the transaction-local ``app.current_user_id`` setting.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0011_agent_data"
down_revision: str | None = "0010_scoring_hash"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "hireex_app"
CURRENT_USER = "NULLIF(current_setting('app.current_user_id', true), '')::uuid"
COMPANY_SOURCES = "'greenhouse', 'lever', 'ashby'"
SIGNAL_CHANNELS = "'hn', 'funding_rss', 'web_search'"
SIGNAL_RESOLUTIONS = "'resolved', 'ambiguous', 'unresolved'"
SIGNAL_CLASSIFICATIONS = "'not_configured', 'deterministic', 'model', 'error'"
QUERY_INTENTS = "'seed', 'expansion_probe', 'recovery'"
QUERY_CHANNELS = "'web_search', 'board', 'hn', 'funding_rss'"
PROBE_KINDS = "'classify_signal', 'relevance_gate', 'boot_decomposition'"


def upgrade() -> None:
    op.create_table(
        "watched_companies",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("name_key", sa.Text(), nullable=False),
        sa.Column("source", sa.String(length=16), nullable=True),
        sa.Column("slug", sa.String(length=100), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "char_length(name) BETWEEN 1 AND 200", name="watched_companies_name_check"
        ),
        sa.CheckConstraint(
            f"source IS NULL OR source IN ({COMPANY_SOURCES})",
            name="watched_companies_source_check",
        ),
        sa.CheckConstraint(
            "(source IS NULL AND slug IS NULL) OR (source IS NOT NULL AND slug IS NOT NULL)",
            name="watched_companies_slug_pair_check",
        ),
        sa.CheckConstraint(
            "slug IS NULL OR char_length(slug) BETWEEN 1 AND 100",
            name="watched_companies_slug_check",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="watched_companies_user_id_fkey",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="watched_companies_pkey"),
        sa.UniqueConstraint("id", "user_id", name="watched_companies_id_user_id_key"),
        sa.UniqueConstraint("user_id", "name_key", name="watched_companies_user_name_key"),
    )
    op.create_index("watched_companies_user_name_idx", "watched_companies", ["user_id", "name"])

    op.create_table(
        "agent_signals",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("run_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("channel", sa.String(length=20), nullable=False),
        sa.Column("source_url", sa.Text(), nullable=False),
        sa.Column("source_text", sa.Text(), nullable=False),
        sa.Column(
            "mentions",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("strength", sa.Numeric(precision=5, scale=4), nullable=False),
        sa.Column("resolution", sa.String(length=16), nullable=False),
        sa.Column("company_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "classification",
            sa.String(length=16),
            server_default=sa.text("'not_configured'"),
            nullable=False,
        ),
        sa.Column("model", sa.String(length=120), nullable=True),
        sa.Column(
            "details",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            f"channel IN ({SIGNAL_CHANNELS})", name="agent_signals_channel_check"
        ),
        sa.CheckConstraint(
            f"resolution IN ({SIGNAL_RESOLUTIONS})",
            name="agent_signals_resolution_check",
        ),
        sa.CheckConstraint(
            f"classification IN ({SIGNAL_CLASSIFICATIONS})",
            name="agent_signals_classification_check",
        ),
        sa.CheckConstraint(
            "(resolution = 'resolved') = (company_id IS NOT NULL)",
            name="agent_signals_company_grounding_check",
        ),
        sa.CheckConstraint(
            "strength >= 0 AND strength <= 1", name="agent_signals_strength_check"
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="agent_signals_user_id_fkey",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["run_id", "user_id"],
            ["discovery_runs.id", "discovery_runs.user_id"],
            name="agent_signals_run_id_user_id_fkey",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="agent_signals_pkey"),
        sa.UniqueConstraint("id", "user_id", name="agent_signals_id_user_id_key"),
        sa.UniqueConstraint(
            "user_id", "channel", "source_url", name="agent_signals_user_source_key"
        ),
    )
    op.create_index(
        "agent_signals_user_observed_idx", "agent_signals", ["user_id", "observed_at", "id"]
    )
    op.create_index(
        "agent_signals_user_channel_idx", "agent_signals", ["user_id", "channel"]
    )
    op.create_index(
        "agent_signals_user_resolution_idx", "agent_signals", ["user_id", "resolution"]
    )
    op.create_index(
        "agent_signals_user_company_idx", "agent_signals", ["user_id", "company_id"]
    )

    op.create_table(
        "agent_signal_consumptions",
        sa.Column("signal_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("run_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="agent_signal_consumptions_user_id_fkey",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["signal_id", "user_id"],
            ["agent_signals.id", "agent_signals.user_id"],
            name="agent_signal_consumptions_signal_id_user_id_fkey",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["run_id", "user_id"],
            ["discovery_runs.id", "discovery_runs.user_id"],
            name="agent_signal_consumptions_run_id_user_id_fkey",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("signal_id", name="agent_signal_consumptions_pkey"),
    )
    op.create_index(
        "agent_signal_consumptions_user_idx",
        "agent_signal_consumptions",
        ["user_id", "consumed_at"],
    )

    op.create_table(
        "agent_queries",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("run_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("intent", sa.String(length=20), nullable=False),
        sa.Column("channel", sa.String(length=20), nullable=False),
        sa.Column(
            "filters",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("priority", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("fired_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "yield_count", sa.Integer(), server_default=sa.text("0"), nullable=False
        ),
        sa.Column(
            "cost_decay",
            sa.Numeric(precision=6, scale=4),
            server_default=sa.text("1.0"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "char_length(text) BETWEEN 1 AND 500", name="agent_queries_text_check"
        ),
        sa.CheckConstraint(f"intent IN ({QUERY_INTENTS})", name="agent_queries_intent_check"),
        sa.CheckConstraint(
            f"channel IN ({QUERY_CHANNELS})", name="agent_queries_channel_check"
        ),
        sa.CheckConstraint("yield_count >= 0", name="agent_queries_yield_check"),
        sa.CheckConstraint(
            "cost_decay > 0 AND cost_decay <= 1", name="agent_queries_decay_check"
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="agent_queries_user_id_fkey",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["run_id", "user_id"],
            ["discovery_runs.id", "discovery_runs.user_id"],
            name="agent_queries_run_id_user_id_fkey",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="agent_queries_pkey"),
        sa.UniqueConstraint("id", "user_id", name="agent_queries_id_user_id_key"),
        sa.UniqueConstraint(
            "user_id", "text", "intent", "channel", name="agent_queries_user_text_key"
        ),
    )
    op.create_index(
        "agent_queries_user_created_idx", "agent_queries", ["user_id", "created_at", "id"]
    )
    op.create_index("agent_queries_user_intent_idx", "agent_queries", ["user_id", "intent"])

    op.create_table(
        "agent_probes",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("run_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("kind", sa.String(length=24), nullable=False),
        sa.Column("input_hash", sa.String(length=64), nullable=False),
        sa.Column(
            "output", postgresql.JSONB(astext_type=sa.Text()), nullable=False
        ),
        sa.Column("model", sa.String(length=120), nullable=False),
        sa.Column("tokens", sa.Integer(), nullable=True),
        sa.Column("duration_ms", sa.Numeric(precision=12, scale=3), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(f"kind IN ({PROBE_KINDS})", name="agent_probes_kind_check"),
        sa.CheckConstraint(
            "char_length(input_hash) = 64", name="agent_probes_input_hash_check"
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="agent_probes_user_id_fkey",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["run_id", "user_id"],
            ["discovery_runs.id", "discovery_runs.user_id"],
            name="agent_probes_run_id_user_id_fkey",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="agent_probes_pkey"),
        sa.UniqueConstraint(
            "user_id", "kind", "input_hash", name="agent_probes_user_input_key"
        ),
    )
    op.create_index(
        "agent_probes_user_created_idx", "agent_probes", ["user_id", "created_at", "id"]
    )
    op.create_index("agent_probes_user_kind_idx", "agent_probes", ["user_id", "kind"])

    op.create_table(
        "hunt_results",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("run_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("query_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("company_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("posting_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("source", sa.String(length=64), nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="hunt_results_user_id_fkey",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["run_id", "user_id"],
            ["discovery_runs.id", "discovery_runs.user_id"],
            name="hunt_results_run_id_user_id_fkey",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["query_id", "user_id"],
            ["agent_queries.id", "agent_queries.user_id"],
            name="hunt_results_query_id_user_id_fkey",
            ondelete="SET NULL (query_id)",
        ),
        sa.ForeignKeyConstraint(
            ["posting_id"],
            ["job_postings.id"],
            name="hunt_results_posting_id_fkey",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="hunt_results_pkey"),
        sa.UniqueConstraint("user_id", "posting_id", name="hunt_results_user_posting_key"),
    )
    op.create_index(
        "hunt_results_user_created_idx", "hunt_results", ["user_id", "created_at", "id"]
    )
    op.create_index("hunt_results_user_run_idx", "hunt_results", ["user_id", "run_id"])
    op.create_index("hunt_results_user_source_idx", "hunt_results", ["user_id", "source"])

    op.execute(
        """
        CREATE FUNCTION public.touch_agent_updated_at() RETURNS trigger
        LANGUAGE plpgsql
        AS $function$
        BEGIN
            NEW.updated_at = now();
            RETURN NEW;
        END;
        $function$
        """
    )
    for table in ("watched_companies", "agent_queries"):
        op.execute(
            f"""
            CREATE TRIGGER {table}_touch_updated_at
            BEFORE UPDATE ON {table}
            FOR EACH ROW EXECUTE FUNCTION public.touch_agent_updated_at()
            """
        )

    op.execute(
        """
        CREATE FUNCTION public.agent_observations_append_only() RETURNS trigger
        LANGUAGE plpgsql
        AS $function$
        BEGIN
            RAISE EXCEPTION '% is append-only', TG_TABLE_NAME USING ERRCODE = '42501';
        END;
        $function$
        """
    )
    for table in ("agent_signals", "agent_signal_consumptions"):
        op.execute(
            f"""
            CREATE TRIGGER {table}_append_only
            BEFORE UPDATE OR DELETE ON {table}
            FOR EACH ROW EXECUTE FUNCTION public.agent_observations_append_only()
            """
        )

    for table in (
        "watched_companies",
        "agent_signals",
        "agent_signal_consumptions",
        "agent_queries",
        "agent_probes",
        "hunt_results",
    ):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"""
            CREATE POLICY {table}_self ON {table}
            FOR ALL
            USING (user_id = {CURRENT_USER})
            WITH CHECK (user_id = {CURRENT_USER})
            """
        )

    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON watched_companies TO {APP_ROLE}")
    op.execute(f"GRANT SELECT, INSERT ON agent_signals TO {APP_ROLE}")
    op.execute(f"GRANT SELECT, INSERT ON agent_signal_consumptions TO {APP_ROLE}")
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON agent_queries TO {APP_ROLE}")
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON agent_probes TO {APP_ROLE}")
    op.execute(f"GRANT SELECT, INSERT, DELETE ON hunt_results TO {APP_ROLE}")


def downgrade() -> None:
    for table in (
        "watched_companies",
        "agent_signals",
        "agent_signal_consumptions",
        "agent_queries",
        "agent_probes",
        "hunt_results",
    ):
        op.execute(f"DROP POLICY IF EXISTS {table}_self ON {table}")
    for table in ("agent_signals", "agent_signal_consumptions"):
        op.execute(f"DROP TRIGGER IF EXISTS {table}_append_only ON {table}")
    op.execute("DROP FUNCTION IF EXISTS public.agent_observations_append_only()")
    for table in ("watched_companies", "agent_queries"):
        op.execute(f"DROP TRIGGER IF EXISTS {table}_touch_updated_at ON {table}")
    op.execute("DROP FUNCTION IF EXISTS public.touch_agent_updated_at()")

    op.drop_index("hunt_results_user_source_idx", table_name="hunt_results")
    op.drop_index("hunt_results_user_run_idx", table_name="hunt_results")
    op.drop_index("hunt_results_user_created_idx", table_name="hunt_results")
    op.drop_table("hunt_results")
    op.drop_index("agent_probes_user_kind_idx", table_name="agent_probes")
    op.drop_index("agent_probes_user_created_idx", table_name="agent_probes")
    op.drop_table("agent_probes")
    op.drop_index("agent_queries_user_intent_idx", table_name="agent_queries")
    op.drop_index("agent_queries_user_created_idx", table_name="agent_queries")
    op.drop_table("agent_queries")
    op.drop_index(
        "agent_signal_consumptions_user_idx", table_name="agent_signal_consumptions"
    )
    op.drop_table("agent_signal_consumptions")
    op.drop_index("agent_signals_user_company_idx", table_name="agent_signals")
    op.drop_index("agent_signals_user_resolution_idx", table_name="agent_signals")
    op.drop_index("agent_signals_user_channel_idx", table_name="agent_signals")
    op.drop_index("agent_signals_user_observed_idx", table_name="agent_signals")
    op.drop_table("agent_signals")
    op.drop_index("watched_companies_user_name_idx", table_name="watched_companies")
    op.drop_table("watched_companies")
