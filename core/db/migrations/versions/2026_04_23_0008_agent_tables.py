"""Agent tables — seven ``agent_*`` tables for the discovery agent (A-01).

Revision ID: 2026_04_23_0008
Revises: 2026_04_23_0007
Create Date: 2026-04-23

Ticket 2026-04-23-agent-schema-and-migrations (A-01).

Lands the persistent substrate for the autonomous discovery agent. One
reversible migration creates seven tables — ``agent_companies``,
``agent_signals``, ``agent_job_postings``, ``agent_queries``,
``agent_probes``, ``agent_audit_entries``, ``agent_signal_channels`` —
plus invariant-enforcing triggers:

1. ``agent_signals`` — ``BEFORE UPDATE`` trigger rejects any change to
   a field other than ``consumed_ts`` (blueprint §1.3.3 append-only).
2. ``agent_audit_entries`` — ``BEFORE INSERT`` trigger enforces the
   HMAC chain (``prev_hash`` of each row equals the previous row's
   ``entry_hash``). A second trigger blocks UPDATE/DELETE.

All DDL is guarded with ``IF NOT EXISTS`` / ``IF EXISTS`` so partial
replays are free. ``downgrade`` drops tables in FK-safe reverse order
(postings → companies, audit last) and then removes the trigger
functions. The pgvector extension is left in place — it's installed by
migration 0005 and owned by other tables.

File > 400 LOC: one reversible migration owning seven tables plus
three trigger functions; splitting would produce unreadable partial
revisions.
"""

from __future__ import annotations

from alembic import op

revision = "2026_04_23_0008"
down_revision = "2026_04_23_0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create seven agent_* tables, their indexes, and three triggers."""
    # 1. agent_signal_channels — no FKs, create first.
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS agent_signal_channels (
            id                   BIGSERIAL PRIMARY KEY,
            uuid                 UUID NOT NULL UNIQUE,
            kind                 VARCHAR(64) NOT NULL UNIQUE,
            poll_freq_seconds    INTEGER NOT NULL,
            last_fired_ts        TIMESTAMP WITH TIME ZONE,
            last_observed_count  INTEGER NOT NULL DEFAULT 0,
            enabled              BOOLEAN NOT NULL DEFAULT TRUE,
            config               JSONB NOT NULL DEFAULT '{}'::jsonb,
            created_at           TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
            updated_at           TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
            CONSTRAINT ck_agent_signal_channels_poll
                CHECK (poll_freq_seconds >= 60),
            CONSTRAINT ck_agent_signal_channels_count
                CHECK (last_observed_count >= 0)
        )
        """,
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_agent_signal_channels_enabled "
        "ON agent_signal_channels (enabled)",
    )

    # 2. agent_queries — no FKs.
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS agent_queries (
            id           BIGSERIAL PRIMARY KEY,
            uuid         UUID NOT NULL UNIQUE,
            text         VARCHAR(500) NOT NULL,
            intent       VARCHAR(32)  NOT NULL,
            channel      VARCHAR(32)  NOT NULL,
            fired_ts     TIMESTAMP WITH TIME ZONE,
            yield_count  INTEGER NOT NULL DEFAULT 0,
            cost_decay   DOUBLE PRECISION NOT NULL DEFAULT 1.0,
            session_id   UUID,
            metadata     JSONB NOT NULL DEFAULT '{}'::jsonb,
            created_at   TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
            updated_at   TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
            CONSTRAINT ck_agent_queries_yield_positive CHECK (yield_count >= 0),
            CONSTRAINT ck_agent_queries_cost_decay
                CHECK (cost_decay >= 0.0 AND cost_decay <= 1.0),
            CONSTRAINT ck_agent_queries_intent
                CHECK (intent IN ('seed', 'expansion_probe', 'recovery')),
            CONSTRAINT ck_agent_queries_channel
                CHECK (channel IN ('google', 'linkedin', 'duckduckgo', 'hn',
                                   'twitter', 'greenhouse', 'lever'))
        )
        """,
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_agent_queries_channel "
        "ON agent_queries (channel)",
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_agent_queries_cost_decay "
        "ON agent_queries (cost_decay DESC)",
    )

    # 3. agent_companies — no FKs but referenced by agent_job_postings.
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS agent_companies (
            id                  BIGSERIAL PRIMARY KEY,
            uuid                UUID NOT NULL UNIQUE,
            name_canonical      VARCHAR(300) NOT NULL,
            domain              VARCHAR(255) NOT NULL,
            aliases             JSONB NOT NULL DEFAULT '[]'::jsonb,
            ats                 JSONB NOT NULL DEFAULT '{}'::jsonb,
            careers_url         VARCHAR(2000),
            discovered_via      VARCHAR(100),
            hiring_probability  DOUBLE PRECISION NOT NULL DEFAULT 0.0,
            status              VARCHAR(16) NOT NULL DEFAULT 'tracked',
            first_seen_ts       TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
            last_probed_ts      TIMESTAMP WITH TIME ZONE,
            metadata            JSONB NOT NULL DEFAULT '{}'::jsonb,
            created_at          TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
            updated_at          TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
            CONSTRAINT ck_agent_companies_hiring_prob
                CHECK (hiring_probability >= 0.0 AND hiring_probability <= 1.0),
            CONSTRAINT ck_agent_companies_status
                CHECK (status IN ('tracked', 'dormant', 'dead'))
        )
        """,
    )
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_agent_companies_domain "
        "ON agent_companies (domain)",
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_agent_companies_status "
        "ON agent_companies (status)",
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_agent_companies_last_probed "
        "ON agent_companies (last_probed_ts ASC NULLS FIRST)",
    )

    # 4. agent_probes — cache, no FKs.
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS agent_probes (
            id           BIGSERIAL PRIMARY KEY,
            uuid         UUID NOT NULL UNIQUE,
            kind         VARCHAR(32) NOT NULL,
            input_hash   VARCHAR(64) NOT NULL,
            output       JSONB NOT NULL,
            token_cost   INTEGER NOT NULL DEFAULT 0,
            duration_ms  INTEGER NOT NULL DEFAULT 0,
            model_used   VARCHAR(100),
            session_id   UUID,
            ts           TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
            CONSTRAINT ck_agent_probes_kind
                CHECK (kind IN ('extract_custom_html', 'classify_signal',
                                'relevance_gate', 'boot_decomposition')),
            CONSTRAINT ck_agent_probes_token_cost CHECK (token_cost >= 0),
            CONSTRAINT ck_agent_probes_duration   CHECK (duration_ms >= 0)
        )
        """,
    )
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_agent_probes_kind_hash "
        "ON agent_probes (kind, input_hash)",
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_agent_probes_ts ON agent_probes (ts)",
    )

    # 5. agent_signals — append-only (trigger below).
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS agent_signals (
            id               BIGSERIAL PRIMARY KEY,
            uuid             UUID NOT NULL UNIQUE,
            source_channel   VARCHAR(64) NOT NULL,
            raw_text         TEXT NOT NULL,
            url              VARCHAR(2000),
            entity_mentions  JSONB NOT NULL DEFAULT '[]'::jsonb,
            signal_strength  DOUBLE PRECISION NOT NULL DEFAULT 0.0,
            observed_ts      TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
            consumed_ts      TIMESTAMP WITH TIME ZONE,
            session_id       UUID,
            metadata         JSONB NOT NULL DEFAULT '{}'::jsonb,
            created_at       TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
            CONSTRAINT ck_agent_signals_strength
                CHECK (signal_strength >= 0.0 AND signal_strength <= 1.0)
        )
        """,
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_agent_signals_source_channel "
        "ON agent_signals (source_channel)",
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_agent_signals_observed_ts "
        "ON agent_signals (observed_ts)",
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_agent_signals_consumed_null "
        "ON agent_signals (id) WHERE consumed_ts IS NULL",
    )

    # 6. agent_job_postings — FK → agent_companies + self-FK on duplicate_of.
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS agent_job_postings (
            id                BIGSERIAL PRIMARY KEY,
            uuid              UUID NOT NULL UNIQUE,
            company_id        BIGINT NOT NULL
                REFERENCES agent_companies(id) ON DELETE RESTRICT,
            external_id       VARCHAR(200) NOT NULL,
            source_channel    VARCHAR(64)  NOT NULL,
            role_title        VARCHAR(500) NOT NULL,
            role_location     VARCHAR(300),
            work_type         VARCHAR(16) NOT NULL DEFAULT 'unknown',
            description_text  TEXT,
            apply_url         VARCHAR(2000) NOT NULL,
            posted_date       TIMESTAMP WITH TIME ZONE,
            first_seen_ts     TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
            last_verified_ts  TIMESTAMP WITH TIME ZONE,
            promoted_ts       TIMESTAMP WITH TIME ZONE,
            status            VARCHAR(16) NOT NULL DEFAULT 'live',
            duplicate_of      BIGINT
                REFERENCES agent_job_postings(id) ON DELETE SET NULL,
            embedding         vector(384),
            session_id        UUID,
            provenance        JSONB NOT NULL DEFAULT '{}'::jsonb,
            metadata          JSONB NOT NULL DEFAULT '{}'::jsonb,
            created_at        TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
            CONSTRAINT ck_agent_job_postings_work_type
                CHECK (work_type IN ('remote', 'hybrid', 'onsite', 'unknown')),
            CONSTRAINT ck_agent_job_postings_status
                CHECK (status IN ('live', 'stale', 'closed', '404'))
        )
        """,
    )
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_agent_job_postings_src_ext "
        "ON agent_job_postings (source_channel, external_id)",
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_agent_job_postings_company "
        "ON agent_job_postings (company_id)",
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_agent_job_postings_status "
        "ON agent_job_postings (status)",
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_agent_job_postings_first_seen "
        "ON agent_job_postings (first_seen_ts)",
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_agent_job_postings_duplicate_of "
        "ON agent_job_postings (duplicate_of)",
    )

    # 7. agent_audit_entries — HMAC chain.
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS agent_audit_entries (
            id            BIGSERIAL PRIMARY KEY,
            uuid          UUID NOT NULL UNIQUE,
            ts            TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),
            event         VARCHAR(64) NOT NULL,
            inputs_hash   VARCHAR(64) NOT NULL,
            outputs_hash  VARCHAR(64),
            prev_hash     VARCHAR(64),
            entry_hash    VARCHAR(64) NOT NULL UNIQUE,
            ref_ids       JSONB NOT NULL DEFAULT '{}'::jsonb,
            notes         TEXT,
            session_id    UUID
        )
        """,
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_agent_audit_entries_ts "
        "ON agent_audit_entries (ts)",
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_agent_audit_entries_event "
        "ON agent_audit_entries (event)",
    )

    # Triggers — append-only guard on agent_signals.
    op.execute(
        """
        CREATE OR REPLACE FUNCTION agent_signals_append_only_guard()
        RETURNS TRIGGER AS $$
        BEGIN
            IF (NEW.id, NEW.uuid, NEW.source_channel, NEW.raw_text, NEW.url,
                NEW.entity_mentions::text, NEW.signal_strength, NEW.observed_ts,
                NEW.session_id, NEW.metadata::text, NEW.created_at)
               IS DISTINCT FROM
               (OLD.id, OLD.uuid, OLD.source_channel, OLD.raw_text, OLD.url,
                OLD.entity_mentions::text, OLD.signal_strength, OLD.observed_ts,
                OLD.session_id, OLD.metadata::text, OLD.created_at)
            THEN
                RAISE EXCEPTION
                    'agent_signals is append-only; only consumed_ts may change';
            END IF;
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql
        """,
    )
    op.execute("DROP TRIGGER IF EXISTS trg_agent_signals_append_only ON agent_signals")
    op.execute(
        """
        CREATE TRIGGER trg_agent_signals_append_only
        BEFORE UPDATE ON agent_signals
        FOR EACH ROW EXECUTE FUNCTION agent_signals_append_only_guard()
        """,
    )

    # Triggers — HMAC chain + no-update guard on agent_audit_entries.
    op.execute(
        """
        CREATE OR REPLACE FUNCTION agent_audit_entries_chain_guard()
        RETURNS TRIGGER AS $$
        DECLARE
            prev_entry RECORD;
        BEGIN
            SELECT id, entry_hash INTO prev_entry
              FROM agent_audit_entries
             ORDER BY id DESC
             LIMIT 1;

            IF prev_entry.id IS NULL THEN
                IF NEW.prev_hash IS NOT NULL THEN
                    RAISE EXCEPTION
                        'first audit entry must have NULL prev_hash';
                END IF;
            ELSE
                IF NEW.prev_hash IS DISTINCT FROM prev_entry.entry_hash THEN
                    RAISE EXCEPTION
                        'audit chain broken: prev_hash % != previous entry_hash %',
                        NEW.prev_hash, prev_entry.entry_hash;
                END IF;
            END IF;
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql
        """,
    )
    op.execute(
        "DROP TRIGGER IF EXISTS trg_agent_audit_entries_chain ON agent_audit_entries",
    )
    op.execute(
        """
        CREATE TRIGGER trg_agent_audit_entries_chain
        BEFORE INSERT ON agent_audit_entries
        FOR EACH ROW EXECUTE FUNCTION agent_audit_entries_chain_guard()
        """,
    )

    op.execute(
        """
        CREATE OR REPLACE FUNCTION agent_audit_entries_no_update_guard()
        RETURNS TRIGGER AS $$
        BEGIN
            RAISE EXCEPTION 'agent_audit_entries is append-only';
            RETURN OLD;
        END;
        $$ LANGUAGE plpgsql
        """,
    )
    op.execute(
        "DROP TRIGGER IF EXISTS trg_agent_audit_entries_no_update "
        "ON agent_audit_entries",
    )
    op.execute(
        """
        CREATE TRIGGER trg_agent_audit_entries_no_update
        BEFORE UPDATE OR DELETE ON agent_audit_entries
        FOR EACH ROW EXECUTE FUNCTION agent_audit_entries_no_update_guard()
        """,
    )


def downgrade() -> None:
    """Drop triggers/functions then tables in FK-safe reverse order."""
    # Triggers first (drop before functions).
    op.execute(
        "DROP TRIGGER IF EXISTS trg_agent_audit_entries_no_update "
        "ON agent_audit_entries",
    )
    op.execute(
        "DROP TRIGGER IF EXISTS trg_agent_audit_entries_chain ON agent_audit_entries",
    )
    op.execute(
        "DROP TRIGGER IF EXISTS trg_agent_signals_append_only ON agent_signals",
    )

    # Tables — reverse FK order (audit → postings → signals → probes →
    # companies → queries → channels). Companies is referenced by
    # postings, so postings must go first.
    op.execute("DROP TABLE IF EXISTS agent_audit_entries")
    op.execute("DROP TABLE IF EXISTS agent_job_postings")
    op.execute("DROP TABLE IF EXISTS agent_signals")
    op.execute("DROP TABLE IF EXISTS agent_probes")
    op.execute("DROP TABLE IF EXISTS agent_companies")
    op.execute("DROP TABLE IF EXISTS agent_queries")
    op.execute("DROP TABLE IF EXISTS agent_signal_channels")

    # Functions last — their triggers are gone with their tables.
    op.execute("DROP FUNCTION IF EXISTS agent_audit_entries_no_update_guard()")
    op.execute("DROP FUNCTION IF EXISTS agent_audit_entries_chain_guard()")
    op.execute("DROP FUNCTION IF EXISTS agent_signals_append_only_guard()")
