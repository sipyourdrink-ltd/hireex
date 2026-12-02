"""Baseline schema: one revision for an empty database.

Revision ID: baseline_0001
Revises:
Create Date: 2026-12-02

Replaces the previous migration history. Some revisions of that history
were removed from the repository, so the remaining chain no longer
produced the schema the code expects (for example ``job_scores`` had no
``score_origin`` column, ``webhook_inbox`` had no ``(provider, event_id)``
unique key for the billing upserts, and the runtime role had no
privileges on tables created after its role revision).

What this revision creates
--------------------------
* Extensions: ``citext``, ``pgcrypto`` (``gen_random_uuid``, ``digest``)
  and ``vector`` (pgvector).
* Roles, when absent: ``app_user`` (NOLOGIN group role), ``app_admin``
  (LOGIN, BYPASSRLS; maintenance DSN) and ``app_user_login`` (LOGIN,
  member of ``app_user``; runtime DSN). ``app_user_login`` keeps the
  BYPASSRLS attribute the previous history gave it for the score worker.
  No passwords are set; the operator sets them.
* 37 tables: every table ``SQLModel.metadata`` (``core/db/models.py``)
  declared when the history was replaced (later revisions add their own
  tables and columns, starting with the local-model columns of
  ``2026_12_02_0001``) plus the tables the kept code reads and writes
  through raw SQL
  (admin audit, invitations, settings, pricing config, payment
  processors, e-mail outbox and suppressions, job embeddings,
  maintenance run tables, notification log). Column types, defaults,
  CHECK constraints, partial / HNSW / GIN indexes, the four trigger
  functions and their triggers, column comments and the row-level
  security policies are those the kept migrations defined; the table and
  column set follows the ORM plus the raw-SQL consumers.
* Seed rows the code reads on first start: the three ``pricing_config``
  plans, ``app_settings.mode = 'preflight'`` and an inactive, unconfigured
  ``payment_processors`` row for the Lemon Squeezy adapter.
* Privileges for the runtime role (below).

Runtime role privileges
-----------------------
The API connects as ``app_user_login`` (``docker-compose.yml``,
``deploy/vps/compose.yaml``, ``compose.pgbouncer.yml``); maintenance jobs
and migrations use a separate BYPASSRLS DSN, and ``core/db/engine.py``
refuses ``app_user_login`` as the maintenance role. Every table here is
reached from request handlers or in-process workers on the runtime DSN
(including the admin routes, which use ``get_db`` with an admin-stamped
session), so the runtime role gets:

* ``USAGE`` on schema ``public``;
* ``SELECT, INSERT, UPDATE, DELETE`` on each application table, except
  the append-only tables, which get only what their writers need:
  ``admin_audit``, ``agent_audit_entries``, ``pricing_config_audit`` and
  ``maintenance_run_log`` (``SELECT, INSERT``) and ``email_outbox``
  (``SELECT, INSERT, UPDATE``; delivery state is updated, rows are only
  removed by the maintenance retention job);
* ``USAGE, SELECT`` on every sequence;
* no privilege on ``alembic_version``;
* default privileges, for objects later created in ``public`` by the
  role that runs the migrations: ``SELECT, INSERT, UPDATE, DELETE`` on
  tables and ``USAGE, SELECT`` on sequences. Later migrations that add an
  append-only table narrow its grant explicitly.

Row-level security stays enabled with the kept policies; the policies
read ``app.current_user_id`` / ``app.current_user_is_admin`` set by
``core/db/rls.py``.

Downgrade
---------
Drops every table and function this revision created (CASCADE) and the
default privileges. Extensions and roles are cluster-level objects that
other databases may use; they are left in place.

Existing databases
------------------
A database built by the previous history is not migrated by this
revision. Bring it to this schema by hand, then record it with
``alembic stamp --purge baseline_0001``.
"""

from __future__ import annotations

from collections.abc import Iterable
import textwrap

from alembic import op

revision: str = "baseline_0001"
down_revision: str | None = None
branch_labels = None
depends_on = None

RUNTIME_ROLE = "app_user_login"

_ROLES = (
    """
    DO $$
    BEGIN
        IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'app_user') THEN
            CREATE ROLE app_user NOLOGIN;
        END IF;
        IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'app_admin') THEN
            CREATE ROLE app_admin LOGIN BYPASSRLS;
        END IF;
        IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'app_user_login') THEN
            CREATE ROLE app_user_login LOGIN INHERIT IN ROLE app_user;
        END IF;
        IF NOT (SELECT rolbypassrls FROM pg_roles WHERE rolname = 'app_user_login') THEN
            ALTER ROLE app_user_login BYPASSRLS;
        END IF;
    END
    $$;
    """,
)

_EXTENSIONS: tuple[str, ...] = (
    """
        CREATE EXTENSION IF NOT EXISTS citext WITH SCHEMA public;
    """,
    """
        CREATE EXTENSION IF NOT EXISTS pgcrypto WITH SCHEMA public;
    """,
    """
        CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public;
    """,
)

_FUNCTIONS: tuple[str, ...] = (
    """
        CREATE FUNCTION public.agent_audit_entries_chain_guard() RETURNS trigger
            LANGUAGE plpgsql
            AS $$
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
                $$;
    """,
    """
        CREATE FUNCTION public.agent_audit_entries_no_update_guard() RETURNS trigger
            LANGUAGE plpgsql
            AS $$
                BEGIN
                    RAISE EXCEPTION 'agent_audit_entries is append-only';
                    RETURN OLD;
                END;
                $$;
    """,
    """
        CREATE FUNCTION public.agent_signals_append_only_guard() RETURNS trigger
            LANGUAGE plpgsql
            AS $$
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
                $$;
    """,
    """
        CREATE FUNCTION public.hireex_clear_semantic_sim_on_null_dup() RETURNS trigger
            LANGUAGE plpgsql
            AS $$
                BEGIN
                  IF NEW.duplicate_of IS NULL THEN
                    NEW.semantic_sim := NULL;
                    NEW.score_reused_from := NULL;
                  END IF;
                  RETURN NEW;
                END;
                $$;
    """,
)

_FUNCTION_NAMES: tuple[str, ...] = (
    "agent_audit_entries_chain_guard",
    "agent_audit_entries_no_update_guard",
    "agent_signals_append_only_guard",
    "hireex_clear_semantic_sim_on_null_dup",
)

_TABLES: dict[str, tuple[str, ...]] = {
    "admin_audit": (
        """
            CREATE TABLE public.admin_audit (
                id bigserial NOT NULL,
                actor_user_id uuid,
                action text NOT NULL,
                target text,
                payload jsonb DEFAULT '{}'::jsonb NOT NULL,
                created_at timestamp with time zone DEFAULT now() NOT NULL,
                actor_email text NOT NULL
            );
        """,
        """
            ALTER TABLE ONLY public.admin_audit
                ADD CONSTRAINT admin_audit_pkey PRIMARY KEY (id);
        """,
        """
            CREATE INDEX idx_admin_audit_actor_created ON public.admin_audit USING btree (actor_user_id, created_at DESC);
        """,
        """
            CREATE INDEX idx_admin_audit_created ON public.admin_audit USING btree (created_at DESC);
        """,
        """
            ALTER TABLE public.admin_audit ENABLE ROW LEVEL SECURITY;
        """,
        """
            CREATE POLICY admin_audit_admin_modify ON public.admin_audit USING ((COALESCE(current_setting('app.current_user_is_admin'::text, true), 'false'::text) = 'true'::text)) WITH CHECK ((COALESCE(current_setting('app.current_user_is_admin'::text, true), 'false'::text) = 'true'::text));
        """,
        """
            CREATE POLICY admin_audit_admin_select ON public.admin_audit FOR SELECT USING ((COALESCE(current_setting('app.current_user_is_admin'::text, true), 'false'::text) = 'true'::text));
        """,
    ),
    "agent_audit_entries": (
        """
            CREATE TABLE public.agent_audit_entries (
                id bigserial NOT NULL,
                uuid uuid NOT NULL,
                ts timestamp with time zone DEFAULT now() NOT NULL,
                event character varying(64) NOT NULL,
                inputs_hash character varying(64) NOT NULL,
                outputs_hash character varying(64),
                prev_hash character varying(64),
                entry_hash character varying(64) NOT NULL,
                ref_ids jsonb DEFAULT '{}'::jsonb NOT NULL,
                notes text,
                session_id uuid
            );
        """,
        """
            ALTER TABLE ONLY public.agent_audit_entries
                ADD CONSTRAINT agent_audit_entries_entry_hash_key UNIQUE (entry_hash);
        """,
        """
            ALTER TABLE ONLY public.agent_audit_entries
                ADD CONSTRAINT agent_audit_entries_pkey PRIMARY KEY (id);
        """,
        """
            ALTER TABLE ONLY public.agent_audit_entries
                ADD CONSTRAINT agent_audit_entries_uuid_key UNIQUE (uuid);
        """,
        """
            CREATE INDEX idx_agent_audit_entries_event ON public.agent_audit_entries USING btree (event);
        """,
        """
            CREATE INDEX idx_agent_audit_entries_ts ON public.agent_audit_entries USING btree (ts);
        """,
        """
            CREATE TRIGGER trg_agent_audit_entries_chain BEFORE INSERT ON public.agent_audit_entries FOR EACH ROW EXECUTE FUNCTION public.agent_audit_entries_chain_guard();
        """,
        """
            CREATE TRIGGER trg_agent_audit_entries_no_update BEFORE DELETE OR UPDATE ON public.agent_audit_entries FOR EACH ROW EXECUTE FUNCTION public.agent_audit_entries_no_update_guard();
        """,
    ),
    "agent_companies": (
        """
            CREATE TABLE public.agent_companies (
                id bigserial NOT NULL,
                uuid uuid NOT NULL,
                name_canonical character varying(300) NOT NULL,
                domain character varying(255) NOT NULL,
                aliases jsonb DEFAULT '[]'::jsonb NOT NULL,
                ats jsonb DEFAULT '{}'::jsonb NOT NULL,
                careers_url character varying(2000),
                discovered_via character varying(100),
                hiring_probability double precision DEFAULT 0.0 NOT NULL,
                status character varying(16) DEFAULT 'tracked'::character varying NOT NULL,
                first_seen_ts timestamp with time zone DEFAULT now() NOT NULL,
                last_probed_ts timestamp with time zone,
                metadata jsonb DEFAULT '{}'::jsonb NOT NULL,
                created_at timestamp with time zone DEFAULT now() NOT NULL,
                updated_at timestamp with time zone DEFAULT now() NOT NULL,
                CONSTRAINT ck_agent_companies_hiring_prob CHECK (((hiring_probability >= (0.0)::double precision) AND (hiring_probability <= (1.0)::double precision))),
                CONSTRAINT ck_agent_companies_status CHECK ((status IN ('tracked', 'dormant', 'dead')))
            );
        """,
        """
            ALTER TABLE ONLY public.agent_companies
                ADD CONSTRAINT agent_companies_pkey PRIMARY KEY (id);
        """,
        """
            ALTER TABLE ONLY public.agent_companies
                ADD CONSTRAINT agent_companies_uuid_key UNIQUE (uuid);
        """,
        """
            CREATE UNIQUE INDEX idx_agent_companies_domain ON public.agent_companies USING btree (domain);
        """,
        """
            CREATE INDEX idx_agent_companies_last_probed ON public.agent_companies USING btree (last_probed_ts NULLS FIRST);
        """,
        """
            CREATE INDEX idx_agent_companies_status ON public.agent_companies USING btree (status);
        """,
    ),
    "agent_dead_letter": (
        """
            CREATE TABLE public.agent_dead_letter (
                id bigserial NOT NULL,
                run_id uuid NOT NULL,
                user_id uuid NOT NULL,
                registry_name character varying(128) NOT NULL,
                exc_repr character varying(512) NOT NULL,
                traceback text NOT NULL,
                payload jsonb DEFAULT '{}'::jsonb NOT NULL,
                inserted_at timestamp with time zone DEFAULT now() NOT NULL
            );
        """,
        """
            ALTER TABLE ONLY public.agent_dead_letter
                ADD CONSTRAINT agent_dead_letter_pkey PRIMARY KEY (id);
        """,
        """
            CREATE INDEX ix_agent_dead_letter_run_id ON public.agent_dead_letter USING btree (run_id);
        """,
        """
            CREATE INDEX ix_agent_dead_letter_user_inserted ON public.agent_dead_letter USING btree (user_id, inserted_at);
        """,
    ),
    "agent_health_snapshots": (
        """
            CREATE TABLE public.agent_health_snapshots (
                id bigserial NOT NULL,
                user_id uuid,
                captured_at timestamp with time zone NOT NULL,
                payload jsonb NOT NULL,
                queue_depth integer NOT NULL,
                current_task_id text
            );
        """,
        """
            COMMENT ON COLUMN public.agent_health_snapshots.user_id IS 'Nullable for v1 single-user. MT-02 introduces a users.id column; once that is wired, the API layer fills this on capture and the column tightens to NOT NULL via a follow-up migration.';
        """,
        """
            ALTER TABLE ONLY public.agent_health_snapshots
                ADD CONSTRAINT agent_health_snapshots_pkey PRIMARY KEY (id);
        """,
        """
            CREATE INDEX ix_agent_health_snapshots_user_captured ON public.agent_health_snapshots USING btree (user_id, captured_at);
        """,
        """
            ALTER TABLE public.agent_health_snapshots ENABLE ROW LEVEL SECURITY;
        """,
        """
            CREATE POLICY agent_health_snapshots_tenant_modify ON public.agent_health_snapshots USING (((COALESCE(current_setting('app.current_user_is_admin'::text, true), 'false'::text) = 'true'::text) OR ((current_setting('app.current_user_id'::text, true) IS NOT NULL) AND (current_setting('app.current_user_id'::text, true) <> ''::text) AND ((user_id)::text = current_setting('app.current_user_id'::text, true))))) WITH CHECK (((COALESCE(current_setting('app.current_user_is_admin'::text, true), 'false'::text) = 'true'::text) OR ((current_setting('app.current_user_id'::text, true) IS NOT NULL) AND (current_setting('app.current_user_id'::text, true) <> ''::text) AND ((user_id)::text = current_setting('app.current_user_id'::text, true)))));
        """,
        """
            CREATE POLICY agent_health_snapshots_tenant_select ON public.agent_health_snapshots FOR SELECT USING (((COALESCE(current_setting('app.current_user_is_admin'::text, true), 'false'::text) = 'true'::text) OR ((current_setting('app.current_user_id'::text, true) IS NOT NULL) AND (current_setting('app.current_user_id'::text, true) <> ''::text) AND ((user_id)::text = current_setting('app.current_user_id'::text, true)))));
        """,
    ),
    "agent_job_postings": (
        """
            CREATE TABLE public.agent_job_postings (
                id bigserial NOT NULL,
                uuid uuid NOT NULL,
                company_id bigint NOT NULL,
                external_id character varying(200) NOT NULL,
                source_channel character varying(64) NOT NULL,
                role_title character varying(500) NOT NULL,
                role_location character varying(300),
                work_type character varying(16) DEFAULT 'unknown'::character varying NOT NULL,
                description_text text,
                apply_url character varying(2000) NOT NULL,
                posted_date timestamp with time zone,
                first_seen_ts timestamp with time zone DEFAULT now() NOT NULL,
                last_verified_ts timestamp with time zone,
                promoted_ts timestamp with time zone,
                status character varying(16) DEFAULT 'live'::character varying NOT NULL,
                duplicate_of bigint,
                embedding public.vector(384),
                session_id uuid,
                provenance jsonb DEFAULT '{}'::jsonb NOT NULL,
                metadata jsonb DEFAULT '{}'::jsonb NOT NULL,
                created_at timestamp with time zone DEFAULT now() NOT NULL,
                CONSTRAINT ck_agent_job_postings_status CHECK ((status IN ('live', 'stale', 'closed', '404'))),
                CONSTRAINT ck_agent_job_postings_work_type CHECK ((work_type IN ('remote', 'hybrid', 'onsite', 'unknown')))
            );
        """,
        """
            ALTER TABLE ONLY public.agent_job_postings
                ADD CONSTRAINT agent_job_postings_pkey PRIMARY KEY (id);
        """,
        """
            ALTER TABLE ONLY public.agent_job_postings
                ADD CONSTRAINT agent_job_postings_uuid_key UNIQUE (uuid);
        """,
        """
            CREATE INDEX idx_agent_job_postings_company ON public.agent_job_postings USING btree (company_id);
        """,
        """
            CREATE INDEX idx_agent_job_postings_duplicate_of ON public.agent_job_postings USING btree (duplicate_of);
        """,
        """
            CREATE INDEX idx_agent_job_postings_first_seen ON public.agent_job_postings USING btree (first_seen_ts);
        """,
        """
            CREATE UNIQUE INDEX idx_agent_job_postings_src_ext ON public.agent_job_postings USING btree (source_channel, external_id);
        """,
        """
            CREATE INDEX idx_agent_job_postings_status ON public.agent_job_postings USING btree (status);
        """,
        """
            ALTER TABLE public.agent_job_postings ENABLE ROW LEVEL SECURITY;
        """,
        """
            CREATE POLICY agent_job_postings_admin_modify ON public.agent_job_postings USING ((COALESCE(current_setting('app.current_user_is_admin'::text, true), 'false'::text) = 'true'::text)) WITH CHECK ((COALESCE(current_setting('app.current_user_is_admin'::text, true), 'false'::text) = 'true'::text));
        """,
        """
            CREATE POLICY agent_job_postings_admin_select ON public.agent_job_postings FOR SELECT USING ((COALESCE(current_setting('app.current_user_is_admin'::text, true), 'false'::text) = 'true'::text));
        """,
    ),
    "agent_probes": (
        """
            CREATE TABLE public.agent_probes (
                id bigserial NOT NULL,
                uuid uuid NOT NULL,
                kind character varying(32) NOT NULL,
                input_hash character varying(64) NOT NULL,
                output jsonb NOT NULL,
                token_cost integer DEFAULT 0 NOT NULL,
                duration_ms integer DEFAULT 0 NOT NULL,
                model_used character varying(100),
                session_id uuid,
                ts timestamp with time zone DEFAULT now() NOT NULL,
                CONSTRAINT ck_agent_probes_duration CHECK ((duration_ms >= 0)),
                CONSTRAINT ck_agent_probes_kind CHECK ((kind IN ('classify_signal', 'relevance_gate', 'boot_decomposition'))),
                CONSTRAINT ck_agent_probes_token_cost CHECK ((token_cost >= 0))
            );
        """,
        """
            ALTER TABLE ONLY public.agent_probes
                ADD CONSTRAINT agent_probes_pkey PRIMARY KEY (id);
        """,
        """
            ALTER TABLE ONLY public.agent_probes
                ADD CONSTRAINT agent_probes_uuid_key UNIQUE (uuid);
        """,
        """
            CREATE UNIQUE INDEX idx_agent_probes_kind_hash ON public.agent_probes USING btree (kind, input_hash);
        """,
        """
            CREATE INDEX idx_agent_probes_ts ON public.agent_probes USING btree (ts);
        """,
    ),
    "agent_queries": (
        """
            CREATE TABLE public.agent_queries (
                id bigserial NOT NULL,
                uuid uuid NOT NULL,
                text character varying(500) NOT NULL,
                intent character varying(32) NOT NULL,
                channel character varying(32) NOT NULL,
                fired_ts timestamp with time zone,
                yield_count integer DEFAULT 0 NOT NULL,
                cost_decay double precision DEFAULT 1.0 NOT NULL,
                session_id uuid,
                metadata jsonb DEFAULT '{}'::jsonb NOT NULL,
                created_at timestamp with time zone DEFAULT now() NOT NULL,
                updated_at timestamp with time zone DEFAULT now() NOT NULL,
                CONSTRAINT ck_agent_queries_channel CHECK ((channel IN ('google', 'linkedin', 'duckduckgo', 'hn', 'twitter', 'greenhouse', 'lever'))),
                CONSTRAINT ck_agent_queries_cost_decay CHECK (((cost_decay >= (0.0)::double precision) AND (cost_decay <= (1.0)::double precision))),
                CONSTRAINT ck_agent_queries_intent CHECK ((intent IN ('seed', 'expansion_probe', 'recovery'))),
                CONSTRAINT ck_agent_queries_yield_positive CHECK ((yield_count >= 0))
            );
        """,
        """
            ALTER TABLE ONLY public.agent_queries
                ADD CONSTRAINT agent_queries_pkey PRIMARY KEY (id);
        """,
        """
            ALTER TABLE ONLY public.agent_queries
                ADD CONSTRAINT agent_queries_uuid_key UNIQUE (uuid);
        """,
        """
            CREATE INDEX idx_agent_queries_channel ON public.agent_queries USING btree (channel);
        """,
        """
            CREATE INDEX idx_agent_queries_cost_decay ON public.agent_queries USING btree (cost_decay DESC);
        """,
    ),
    "agent_signal_channels": (
        """
            CREATE TABLE public.agent_signal_channels (
                id bigserial NOT NULL,
                uuid uuid NOT NULL,
                kind character varying(64) NOT NULL,
                poll_freq_seconds integer NOT NULL,
                last_fired_ts timestamp with time zone,
                last_observed_count integer DEFAULT 0 NOT NULL,
                enabled boolean DEFAULT true NOT NULL,
                config jsonb DEFAULT '{}'::jsonb NOT NULL,
                created_at timestamp with time zone DEFAULT now() NOT NULL,
                updated_at timestamp with time zone DEFAULT now() NOT NULL,
                next_fire_at timestamp with time zone,
                last_status text,
                last_error text,
                consecutive_failures integer DEFAULT 0 NOT NULL,
                quarantined_until timestamp with time zone,
                status text DEFAULT 'active'::text NOT NULL,
                user_id uuid,
                CONSTRAINT ck_agent_signal_channels_count CHECK ((last_observed_count >= 0)),
                CONSTRAINT ck_agent_signal_channels_poll CHECK ((poll_freq_seconds >= 60))
            );
        """,
        """
            ALTER TABLE ONLY public.agent_signal_channels
                ADD CONSTRAINT agent_signal_channels_pkey PRIMARY KEY (id);
        """,
        """
            ALTER TABLE ONLY public.agent_signal_channels
                ADD CONSTRAINT agent_signal_channels_uuid_key UNIQUE (uuid);
        """,
        """
            CREATE INDEX idx_agent_signal_channels_enabled ON public.agent_signal_channels USING btree (enabled);
        """,
        """
            CREATE INDEX ix_agent_signal_channels_user_next_fire_at_status ON public.agent_signal_channels USING btree (user_id, next_fire_at, status) WHERE (status <> 'quarantined'::text);
        """,
        """
            CREATE UNIQUE INDEX ux_agent_signal_channels_kind_legacy ON public.agent_signal_channels USING btree (kind) WHERE (user_id IS NULL);
        """,
        """
            CREATE UNIQUE INDEX ux_agent_signal_channels_user_kind ON public.agent_signal_channels USING btree (user_id, kind) WHERE (user_id IS NOT NULL);
        """,
        """
            ALTER TABLE public.agent_signal_channels ENABLE ROW LEVEL SECURITY;
        """,
        """
            CREATE POLICY agent_signal_channels_tenant_modify ON public.agent_signal_channels USING (((COALESCE(current_setting('app.current_user_is_admin'::text, true), 'false'::text) = 'true'::text) OR ((current_setting('app.current_user_id'::text, true) IS NOT NULL) AND (current_setting('app.current_user_id'::text, true) <> ''::text) AND ((user_id)::text = current_setting('app.current_user_id'::text, true))))) WITH CHECK (((COALESCE(current_setting('app.current_user_is_admin'::text, true), 'false'::text) = 'true'::text) OR ((current_setting('app.current_user_id'::text, true) IS NOT NULL) AND (current_setting('app.current_user_id'::text, true) <> ''::text) AND ((user_id)::text = current_setting('app.current_user_id'::text, true)))));
        """,
        """
            CREATE POLICY agent_signal_channels_tenant_select ON public.agent_signal_channels FOR SELECT USING (((COALESCE(current_setting('app.current_user_is_admin'::text, true), 'false'::text) = 'true'::text) OR ((current_setting('app.current_user_id'::text, true) IS NOT NULL) AND (current_setting('app.current_user_id'::text, true) <> ''::text) AND ((user_id)::text = current_setting('app.current_user_id'::text, true)))));
        """,
    ),
    "agent_signals": (
        """
            CREATE TABLE public.agent_signals (
                id bigserial NOT NULL,
                uuid uuid NOT NULL,
                source_channel character varying(64) NOT NULL,
                raw_text text NOT NULL,
                url character varying(2000),
                entity_mentions jsonb DEFAULT '[]'::jsonb NOT NULL,
                signal_strength double precision DEFAULT 0.0 NOT NULL,
                observed_ts timestamp with time zone DEFAULT now() NOT NULL,
                consumed_ts timestamp with time zone,
                session_id uuid,
                metadata jsonb DEFAULT '{}'::jsonb NOT NULL,
                created_at timestamp with time zone DEFAULT now() NOT NULL,
                CONSTRAINT ck_agent_signals_strength CHECK (((signal_strength >= (0.0)::double precision) AND (signal_strength <= (1.0)::double precision)))
            );
        """,
        """
            ALTER TABLE ONLY public.agent_signals
                ADD CONSTRAINT agent_signals_pkey PRIMARY KEY (id);
        """,
        """
            ALTER TABLE ONLY public.agent_signals
                ADD CONSTRAINT agent_signals_uuid_key UNIQUE (uuid);
        """,
        """
            CREATE INDEX idx_agent_signals_consumed_null ON public.agent_signals USING btree (id) WHERE (consumed_ts IS NULL);
        """,
        """
            CREATE INDEX idx_agent_signals_observed_ts ON public.agent_signals USING btree (observed_ts);
        """,
        """
            CREATE INDEX idx_agent_signals_source_channel ON public.agent_signals USING btree (source_channel);
        """,
        """
            CREATE TRIGGER trg_agent_signals_append_only BEFORE UPDATE ON public.agent_signals FOR EACH ROW EXECUTE FUNCTION public.agent_signals_append_only_guard();
        """,
    ),
    "app_settings": (
        """
            CREATE TABLE public.app_settings (
                key text NOT NULL,
                value jsonb NOT NULL,
                updated_at timestamp with time zone DEFAULT now() NOT NULL,
                updated_by uuid
            );
        """,
        """
            ALTER TABLE ONLY public.app_settings
                ADD CONSTRAINT app_settings_pkey PRIMARY KEY (key);
        """,
        """
            ALTER TABLE public.app_settings ENABLE ROW LEVEL SECURITY;
        """,
        """
            CREATE POLICY app_settings_admin_modify ON public.app_settings USING ((COALESCE(current_setting('app.current_user_is_admin'::text, true), 'false'::text) = 'true'::text)) WITH CHECK ((COALESCE(current_setting('app.current_user_is_admin'::text, true), 'false'::text) = 'true'::text));
        """,
        """
            CREATE POLICY app_settings_admin_select ON public.app_settings FOR SELECT USING ((COALESCE(current_setting('app.current_user_is_admin'::text, true), 'false'::text) = 'true'::text));
        """,
    ),
    "approved_invitations": (
        """
            CREATE TABLE public.approved_invitations (
                email public.citext NOT NULL,
                approved_at timestamp with time zone DEFAULT now() NOT NULL,
                approved_by uuid
            );
        """,
        """
            ALTER TABLE ONLY public.approved_invitations
                ADD CONSTRAINT approved_invitations_pkey PRIMARY KEY (email);
        """,
        """
            CREATE POLICY approved_invitations_admin_modify ON public.approved_invitations USING ((COALESCE(current_setting('app.current_user_is_admin'::text, true), 'false'::text) = 'true'::text)) WITH CHECK ((COALESCE(current_setting('app.current_user_is_admin'::text, true), 'false'::text) = 'true'::text));
        """,
        """
            CREATE POLICY approved_invitations_admin_select ON public.approved_invitations FOR SELECT USING ((COALESCE(current_setting('app.current_user_is_admin'::text, true), 'false'::text) = 'true'::text));
        """,
    ),
    "billing_accounts": (
        """
            CREATE TABLE public.billing_accounts (
                id uuid DEFAULT gen_random_uuid() NOT NULL,
                user_id uuid NOT NULL,
                provider text DEFAULT 'lemonsqueezy'::text NOT NULL,
                external_customer_id text,
                status text DEFAULT 'active'::text NOT NULL,
                presentment_currency text DEFAULT 'USD'::text NOT NULL,
                metadata_json jsonb DEFAULT '{}'::jsonb NOT NULL,
                created_at timestamp with time zone DEFAULT now() NOT NULL,
                updated_at timestamp with time zone DEFAULT now() NOT NULL,
                CONSTRAINT ck_billing_accounts_status CHECK ((status = ANY (ARRAY['active'::text, 'on_trial'::text, 'past_due'::text, 'unpaid'::text, 'paused'::text, 'cancelled'::text, 'expired'::text])))
            );
        """,
        """
            ALTER TABLE ONLY public.billing_accounts
                ADD CONSTRAINT billing_accounts_pkey PRIMARY KEY (id);
        """,
        """
            ALTER TABLE ONLY public.billing_accounts
                ADD CONSTRAINT billing_accounts_user_id_key UNIQUE (user_id);
        """,
        """
            CREATE INDEX idx_billing_accounts_provider_cust ON public.billing_accounts USING btree (provider, external_customer_id);
        """,
        """
            ALTER TABLE public.billing_accounts ENABLE ROW LEVEL SECURITY;
        """,
        """
            CREATE POLICY billing_accounts_tenant_modify ON public.billing_accounts USING (((( SELECT current_setting('app.current_user_is_admin'::text, true) AS current_setting) = 'true'::text) OR (user_id = (NULLIF(( SELECT current_setting('app.current_user_id'::text, true) AS current_setting), ''::text))::uuid))) WITH CHECK (((( SELECT current_setting('app.current_user_is_admin'::text, true) AS current_setting) = 'true'::text) OR (user_id = (NULLIF(( SELECT current_setting('app.current_user_id'::text, true) AS current_setting), ''::text))::uuid)));
        """,
        """
            CREATE POLICY billing_accounts_tenant_select ON public.billing_accounts FOR SELECT USING (((( SELECT current_setting('app.current_user_is_admin'::text, true) AS current_setting) = 'true'::text) OR (user_id = (NULLIF(( SELECT current_setting('app.current_user_id'::text, true) AS current_setting), ''::text))::uuid)));
        """,
    ),
    "companies_seed": (
        """
            CREATE TABLE public.companies_seed (
                cp_number character varying(16) NOT NULL,
                name text NOT NULL,
                description text,
                category_id integer,
                size_band character varying(4),
                website_url text,
                careers_url text,
                linkedin_id text,
                linkedin_num text,
                crunchbase_id text,
                ivc_id text,
                finder_id text,
                x_id text,
                facebook_id text,
                breezy_id text,
                comeet_id text,
                greenhouse_id text,
                lever_id text,
                addresses jsonb,
                is_multinational boolean DEFAULT false NOT NULL,
                is_active boolean DEFAULT true NOT NULL,
                created_at timestamp with time zone DEFAULT now() NOT NULL,
                updated_at timestamp with time zone DEFAULT now() NOT NULL
            );
        """,
        """
            ALTER TABLE ONLY public.companies_seed
                ADD CONSTRAINT companies_seed_pkey PRIMARY KEY (cp_number);
        """,
        """
            CREATE INDEX gin_companies_seed_addresses ON public.companies_seed USING gin (addresses jsonb_path_ops);
        """,
        """
            CREATE INDEX idx_companies_seed_active ON public.companies_seed USING btree (is_active) WHERE (is_active = true);
        """,
        """
            CREATE INDEX idx_companies_seed_breezy ON public.companies_seed USING btree (breezy_id) WHERE (breezy_id IS NOT NULL);
        """,
        """
            CREATE INDEX idx_companies_seed_comeet ON public.companies_seed USING btree (comeet_id) WHERE (comeet_id IS NOT NULL);
        """,
        """
            CREATE INDEX idx_companies_seed_greenhouse ON public.companies_seed USING btree (greenhouse_id) WHERE (greenhouse_id IS NOT NULL);
        """,
        """
            CREATE INDEX idx_companies_seed_lever ON public.companies_seed USING btree (lever_id) WHERE (lever_id IS NOT NULL);
        """,
    ),
    "email_outbox": (
        """
            CREATE TABLE public.email_outbox (
                id uuid DEFAULT gen_random_uuid() NOT NULL,
                to_email text NOT NULL,
                subject text NOT NULL,
                body_text text NOT NULL,
                body_html text NOT NULL,
                reply_to text,
                attempts integer DEFAULT 0 NOT NULL,
                last_error text,
                next_retry timestamp with time zone DEFAULT now() NOT NULL,
                sent_at timestamp with time zone,
                dead_lettered_at timestamp with time zone,
                created_at timestamp with time zone DEFAULT now() NOT NULL,
                body_hash character varying(64) GENERATED ALWAYS AS (encode(public.digest((COALESCE(body_text, ''::text) || COALESCE(body_html, ''::text)), 'sha256'::text), 'hex'::text)) STORED NOT NULL,
                delivered_at timestamp with time zone,
                suppressed_at timestamp with time zone
            );
        """,
        """
            ALTER TABLE ONLY public.email_outbox
                ADD CONSTRAINT email_outbox_pkey PRIMARY KEY (id);
        """,
        """
            CREATE INDEX idx_email_outbox_pending ON public.email_outbox USING btree (next_retry) WHERE ((sent_at IS NULL) AND (dead_lettered_at IS NULL) AND (suppressed_at IS NULL));
        """,
        """
            CREATE UNIQUE INDEX uq_email_outbox_idem ON public.email_outbox USING btree (to_email, subject, body_hash) WHERE ((sent_at IS NULL) AND (suppressed_at IS NULL));
        """,
        """
            ALTER TABLE public.email_outbox ENABLE ROW LEVEL SECURITY;
        """,
        """
            CREATE POLICY email_outbox_admin_modify ON public.email_outbox USING ((COALESCE(current_setting('app.current_user_is_admin'::text, true), 'false'::text) = 'true'::text)) WITH CHECK ((COALESCE(current_setting('app.current_user_is_admin'::text, true), 'false'::text) = 'true'::text));
        """,
        """
            CREATE POLICY email_outbox_admin_select ON public.email_outbox FOR SELECT USING ((COALESCE(current_setting('app.current_user_is_admin'::text, true), 'false'::text) = 'true'::text));
        """,
    ),
    "email_suppressions": (
        """
            CREATE TABLE public.email_suppressions (
                email text NOT NULL,
                reason text DEFAULT 'unsubscribe'::text NOT NULL,
                created_at timestamp with time zone DEFAULT now() NOT NULL,
                source_token text
            );
        """,
        """
            ALTER TABLE ONLY public.email_suppressions
                ADD CONSTRAINT email_suppressions_pkey PRIMARY KEY (email);
        """,
    ),
    "entitlement_snapshots": (
        """
            CREATE TABLE public.entitlement_snapshots (
                id uuid DEFAULT gen_random_uuid() NOT NULL,
                user_id uuid NOT NULL,
                plan text NOT NULL,
                features_json jsonb DEFAULT '{}'::jsonb NOT NULL,
                captured_at timestamp with time zone DEFAULT now() NOT NULL,
                CONSTRAINT ck_entitlement_snapshots_plan CHECK ((plan = ANY (ARRAY['free'::text, 'plus'::text, 'pro'::text])))
            );
        """,
        """
            ALTER TABLE ONLY public.entitlement_snapshots
                ADD CONSTRAINT entitlement_snapshots_pkey PRIMARY KEY (id);
        """,
        """
            CREATE INDEX idx_ent_snapshots_user_captured ON public.entitlement_snapshots USING btree (user_id, captured_at DESC);
        """,
        """
            ALTER TABLE public.entitlement_snapshots ENABLE ROW LEVEL SECURITY;
        """,
        """
            CREATE POLICY entitlement_snapshots_tenant_modify ON public.entitlement_snapshots USING (((( SELECT current_setting('app.current_user_is_admin'::text, true) AS current_setting) = 'true'::text) OR (user_id = (NULLIF(( SELECT current_setting('app.current_user_id'::text, true) AS current_setting), ''::text))::uuid))) WITH CHECK (((( SELECT current_setting('app.current_user_is_admin'::text, true) AS current_setting) = 'true'::text) OR (user_id = (NULLIF(( SELECT current_setting('app.current_user_id'::text, true) AS current_setting), ''::text))::uuid)));
        """,
        """
            CREATE POLICY entitlement_snapshots_tenant_select ON public.entitlement_snapshots FOR SELECT USING (((( SELECT current_setting('app.current_user_is_admin'::text, true) AS current_setting) = 'true'::text) OR (user_id = (NULLIF(( SELECT current_setting('app.current_user_id'::text, true) AS current_setting), ''::text))::uuid)));
        """,
    ),
    "filtered_jobs": (
        """
            CREATE TABLE public.filtered_jobs (
                id bigserial NOT NULL,
                uuid uuid NOT NULL,
                source character varying(50) NOT NULL,
                external_id character varying(100) NOT NULL,
                role_title character varying(500) NOT NULL,
                company_title character varying(200) NOT NULL,
                role_location character varying(200) NOT NULL,
                role_description text NOT NULL,
                work_type character varying(20) DEFAULT 'unknown'::character varying NOT NULL,
                job_posting_url character varying(2000) NOT NULL,
                posting_date timestamp with time zone,
                collection_date timestamp with time zone DEFAULT now() NOT NULL,
                expiry_date timestamp with time zone,
                application_status character varying(40) DEFAULT 'not_applied'::character varying NOT NULL,
                applied_date timestamp with time zone,
                rejection_date timestamp with time zone,
                tags jsonb DEFAULT '[]'::jsonb NOT NULL,
                applicants_count integer,
                easyapply boolean DEFAULT false NOT NULL,
                salary_min numeric,
                salary_max numeric,
                salary_currency character varying(3),
                is_being_scored boolean DEFAULT false NOT NULL,
                prefilter_match_score double precision,
                ai_model_version character varying(50),
                scoring_date timestamp with time zone,
                compressed_summary text,
                keywords_extracted jsonb DEFAULT '[]'::jsonb NOT NULL,
                raw_payload jsonb DEFAULT '{}'::jsonb NOT NULL,
                created_at timestamp with time zone DEFAULT now() NOT NULL,
                updated_at timestamp with time zone DEFAULT now() NOT NULL,
                version integer DEFAULT 1 NOT NULL,
                match_score double precision,
                penalty_score double precision,
                risk_score double precision,
                friction_score double precision,
                unified_score double precision,
                ai_model_reasoning text,
                CONSTRAINT ck_filtered_applicants_count_positive CHECK (((applicants_count IS NULL) OR (applicants_count >= 0))),
                CONSTRAINT ck_filtered_company_title_length CHECK ((char_length((company_title)::text) <= 200)),
                CONSTRAINT ck_filtered_external_id_length CHECK ((char_length((external_id)::text) <= 100)),
                CONSTRAINT ck_filtered_role_title_length CHECK ((char_length((role_title)::text) <= 500))
            );
        """,
        """
            ALTER TABLE ONLY public.filtered_jobs
                ADD CONSTRAINT filtered_jobs_pkey PRIMARY KEY (id);
        """,
        """
            ALTER TABLE ONLY public.filtered_jobs
                ADD CONSTRAINT filtered_jobs_uuid_key UNIQUE (uuid);
        """,
        """
            CREATE INDEX idx_filtered_jobs_application_status ON public.filtered_jobs USING btree (application_status);
        """,
        """
            CREATE INDEX idx_filtered_jobs_collection_date ON public.filtered_jobs USING btree (collection_date);
        """,
        """
            CREATE INDEX idx_filtered_jobs_is_being_scored ON public.filtered_jobs USING btree (is_being_scored);
        """,
        """
            CREATE INDEX idx_filtered_jobs_posting_date ON public.filtered_jobs USING btree (posting_date);
        """,
        """
            CREATE UNIQUE INDEX idx_filtered_jobs_source_external_id ON public.filtered_jobs USING btree (source, external_id);
        """,
    ),
    "invoice_snapshots": (
        """
            CREATE TABLE public.invoice_snapshots (
                id uuid DEFAULT gen_random_uuid() NOT NULL,
                user_id uuid NOT NULL,
                external_invoice_id text,
                amount_due_cents integer DEFAULT 0 NOT NULL,
                amount_paid_cents integer DEFAULT 0 NOT NULL,
                currency text DEFAULT 'USD'::text NOT NULL,
                status text NOT NULL,
                hosted_invoice_url text,
                metadata_json jsonb DEFAULT '{}'::jsonb NOT NULL,
                captured_at timestamp with time zone DEFAULT now() NOT NULL,
                tax_cents integer,
                gross_cents integer,
                processor_slug text DEFAULT 'lemonsqueezy'::text,
                CONSTRAINT ck_invoice_amounts_consistent CHECK (((gross_cents IS NULL) OR (tax_cents IS NULL) OR ((amount_paid_cents + tax_cents) = gross_cents))),
                CONSTRAINT ck_invoice_snapshots_status CHECK ((status = ANY (ARRAY['paid'::text, 'unpaid'::text, 'pending'::text, 'refunded'::text, 'partial_refund'::text, 'void'::text])))
            );
        """,
        """
            ALTER TABLE ONLY public.invoice_snapshots
                ADD CONSTRAINT invoice_snapshots_pkey PRIMARY KEY (id);
        """,
        """
            CREATE INDEX idx_invoice_snapshots_user_captured ON public.invoice_snapshots USING btree (user_id, captured_at DESC);
        """,
        """
            ALTER TABLE public.invoice_snapshots ENABLE ROW LEVEL SECURITY;
        """,
        """
            CREATE POLICY invoice_snapshots_tenant_modify ON public.invoice_snapshots USING (((( SELECT current_setting('app.current_user_is_admin'::text, true) AS current_setting) = 'true'::text) OR (user_id = (NULLIF(( SELECT current_setting('app.current_user_id'::text, true) AS current_setting), ''::text))::uuid))) WITH CHECK (((( SELECT current_setting('app.current_user_is_admin'::text, true) AS current_setting) = 'true'::text) OR (user_id = (NULLIF(( SELECT current_setting('app.current_user_id'::text, true) AS current_setting), ''::text))::uuid)));
        """,
        """
            CREATE POLICY invoice_snapshots_tenant_select ON public.invoice_snapshots FOR SELECT USING (((( SELECT current_setting('app.current_user_is_admin'::text, true) AS current_setting) = 'true'::text) OR (user_id = (NULLIF(( SELECT current_setting('app.current_user_id'::text, true) AS current_setting), ''::text))::uuid)));
        """,
    ),
    "job_embeddings": (
        """
            CREATE TABLE public.job_embeddings (
                job_id bigint NOT NULL,
                model text NOT NULL,
                dim integer NOT NULL,
                embedding public.vector(384) NOT NULL,
                content_sha text NOT NULL,
                created_at timestamp with time zone DEFAULT now() NOT NULL
            );
        """,
        """
            ALTER TABLE ONLY public.job_embeddings
                ADD CONSTRAINT job_embeddings_pkey PRIMARY KEY (job_id);
        """,
        """
            CREATE INDEX idx_job_embeddings_hnsw_cosine ON public.job_embeddings USING hnsw (embedding public.vector_cosine_ops) WITH (m='16', ef_construction='64');
        """,
        """
            CREATE INDEX idx_job_embeddings_model ON public.job_embeddings USING btree (model);
        """,
    ),
    "job_listings": (
        """
            CREATE TABLE public.job_listings (
                id bigserial NOT NULL,
                uuid uuid NOT NULL,
                source character varying(50) NOT NULL,
                external_id character varying(100) NOT NULL,
                role_title character varying(500) NOT NULL,
                company_title character varying(200) NOT NULL,
                role_location character varying(200) NOT NULL,
                role_description text NOT NULL,
                work_type character varying(20) DEFAULT 'unknown'::character varying NOT NULL,
                job_posting_url character varying(2000) NOT NULL,
                posting_date timestamp with time zone,
                collection_date timestamp with time zone DEFAULT now() NOT NULL,
                expiry_date timestamp with time zone,
                application_status character varying(40) DEFAULT 'not_applied'::character varying NOT NULL,
                applied_date timestamp with time zone,
                rejection_date timestamp with time zone,
                tags jsonb DEFAULT '[]'::jsonb NOT NULL,
                applicants_count integer,
                easyapply boolean DEFAULT false NOT NULL,
                salary_min numeric,
                salary_max numeric,
                salary_currency character varying(3),
                is_being_scored boolean DEFAULT false NOT NULL,
                prefilter_match_score double precision,
                ai_model_version character varying(50),
                scoring_date timestamp with time zone,
                compressed_summary text,
                keywords_extracted jsonb DEFAULT '[]'::jsonb NOT NULL,
                raw_payload jsonb DEFAULT '{}'::jsonb NOT NULL,
                created_at timestamp with time zone DEFAULT now() NOT NULL,
                updated_at timestamp with time zone DEFAULT now() NOT NULL,
                version integer DEFAULT 1 NOT NULL,
                job_type text,
                seniority_level text,
                industries jsonb,
                job_functions jsonb,
                first_seen timestamp with time zone,
                last_seen timestamp with time zone,
                search_query text,
                search_location text,
                dedup_hash text,
                low_competition boolean,
                is_archived boolean DEFAULT false NOT NULL,
                duplicate_of bigint,
                semantic_sim real,
                score_reused_from bigint,
                last_verified_ts timestamp with time zone,
                CONSTRAINT ck_applicants_count_positive CHECK (((applicants_count IS NULL) OR (applicants_count >= 0))),
                CONSTRAINT ck_company_title_length CHECK ((char_length((company_title)::text) <= 200)),
                CONSTRAINT ck_external_id_length CHECK ((char_length((external_id)::text) <= 100)),
                CONSTRAINT ck_role_title_length CHECK ((char_length((role_title)::text) <= 500))
            );
        """,
        """
            ALTER TABLE ONLY public.job_listings
                ADD CONSTRAINT job_listings_pkey PRIMARY KEY (id);
        """,
        """
            ALTER TABLE ONLY public.job_listings
                ADD CONSTRAINT job_listings_uuid_key UNIQUE (uuid);
        """,
        """
            CREATE INDEX gin_job_listings_industries ON public.job_listings USING gin (industries jsonb_path_ops);
        """,
        """
            CREATE INDEX gin_job_listings_keywords ON public.job_listings USING gin (keywords_extracted jsonb_path_ops);
        """,
        """
            CREATE INDEX gin_job_listings_tags ON public.job_listings USING gin (tags jsonb_path_ops);
        """,
        """
            CREATE INDEX idx_job_listings_active_last_verified_ts ON public.job_listings USING btree (last_verified_ts NULLS FIRST) WHERE (is_archived = false);
        """,
        """
            CREATE INDEX idx_job_listings_application_status ON public.job_listings USING btree (application_status);
        """,
        """
            CREATE INDEX idx_job_listings_archived_posted ON public.job_listings USING btree (is_archived, posting_date DESC);
        """,
        """
            CREATE INDEX idx_job_listings_collection_date ON public.job_listings USING btree (collection_date);
        """,
        """
            CREATE INDEX idx_job_listings_dedup_hash ON public.job_listings USING btree (dedup_hash);
        """,
        """
            CREATE INDEX idx_job_listings_duplicate_of ON public.job_listings USING btree (duplicate_of) WHERE (duplicate_of IS NOT NULL);
        """,
        """
            CREATE INDEX idx_job_listings_is_being_scored ON public.job_listings USING btree (is_being_scored);
        """,
        """
            CREATE INDEX idx_job_listings_last_verified_ts ON public.job_listings USING btree (last_verified_ts NULLS FIRST);
        """,
        """
            CREATE INDEX idx_job_listings_posting_date ON public.job_listings USING btree (posting_date);
        """,
        """
            CREATE INDEX idx_job_listings_score_reused_from ON public.job_listings USING btree (score_reused_from) WHERE (score_reused_from IS NOT NULL);
        """,
        """
            CREATE UNIQUE INDEX idx_job_listings_source_external_id ON public.job_listings USING btree (source, external_id);
        """,
        """
            CREATE TRIGGER trg_hireex_clear_semantic_sim BEFORE UPDATE OF duplicate_of ON public.job_listings FOR EACH ROW EXECUTE FUNCTION public.hireex_clear_semantic_sim_on_null_dup();
        """,
    ),
    "job_scores": (
        """
            CREATE TABLE public.job_scores (
                id serial NOT NULL,
                user_id uuid NOT NULL,
                job_id integer NOT NULL,
                match_score double precision,
                penalty_score double precision,
                risk_score double precision,
                friction_score double precision,
                unified_score double precision,
                ai_model_reasoning text,
                created_at timestamp with time zone DEFAULT now() NOT NULL,
                updated_at timestamp with time zone DEFAULT now() NOT NULL,
                role_fit double precision,
                stack_match double precision,
                ai_depth double precision,
                salary_potential double precision,
                growth double precision,
                tailoring_hint text,
                user_action text,
                user_action_ts timestamp with time zone,
                user_action_reason text,
                score_origin_similarity real,
                model_used text,
                prompt_tokens integer,
                completion_tokens integer,
                profile_revision integer DEFAULT 1 NOT NULL,
                reasoning_summary text,
                match_evidence jsonb,
                dealbreaker_reason character varying(32),
                is_archived boolean DEFAULT false NOT NULL,
                is_in_flight boolean DEFAULT false NOT NULL,
                in_flight_started_at timestamp with time zone,
                posting_age_days_at_score double precision,
                ai_model_version character varying(50),
                score_origin character varying(64) DEFAULT 'native'::character varying,
                CONSTRAINT ck_job_scores_dealbreaker_reason CHECK (((dealbreaker_reason IS NULL) OR (dealbreaker_reason IN ('visa', 'location', 'comp_floor', 'il_only', 'other')))),
                CONSTRAINT ck_job_scores_friction_range CHECK (((friction_score IS NULL) OR ((friction_score >= (0)::double precision) AND (friction_score <= (100)::double precision)))),
                CONSTRAINT ck_job_scores_match_range CHECK (((match_score IS NULL) OR ((match_score >= (0)::double precision) AND (match_score <= (100)::double precision)))),
                CONSTRAINT ck_job_scores_penalty_range CHECK (((penalty_score IS NULL) OR ((penalty_score >= (0)::double precision) AND (penalty_score <= (100)::double precision)))),
                CONSTRAINT ck_job_scores_risk_range CHECK (((risk_score IS NULL) OR ((risk_score >= (0)::double precision) AND (risk_score <= (100)::double precision)))),
                CONSTRAINT ck_job_scores_unified_range CHECK (((unified_score IS NULL) OR ((unified_score >= (0)::double precision) AND (unified_score <= (100)::double precision))))
            );
        """,
        """
            ALTER TABLE ONLY public.job_scores
                ADD CONSTRAINT job_scores_pkey PRIMARY KEY (id);
        """,
        """
            ALTER TABLE ONLY public.job_scores
                ADD CONSTRAINT uq_job_scores_user_job UNIQUE (user_id, job_id);
        """,
        """
            CREATE INDEX idx_job_scores_in_flight ON public.job_scores USING btree (user_id, in_flight_started_at) WHERE (is_in_flight = true);
        """,
        """
            CREATE INDEX idx_job_scores_job_id ON public.job_scores USING btree (job_id);
        """,
        """
            CREATE INDEX idx_job_scores_unified_score ON public.job_scores USING btree (unified_score);
        """,
        """
            CREATE INDEX idx_job_scores_user_archived ON public.job_scores USING btree (user_id, is_archived) WHERE (is_archived = false);
        """,
        """
            CREATE INDEX idx_job_scores_user_profile_rev ON public.job_scores USING btree (user_id, profile_revision);
        """,
        """
            CREATE INDEX ix_job_scores_user_id ON public.job_scores USING btree (user_id);
        """,
        """
            ALTER TABLE public.job_scores ENABLE ROW LEVEL SECURITY;
        """,
        """
            CREATE POLICY job_scores_tenant_modify ON public.job_scores USING (((( SELECT current_setting('app.current_user_is_admin'::text, true) AS current_setting) = 'true'::text) OR (user_id = (NULLIF(( SELECT current_setting('app.current_user_id'::text, true) AS current_setting), ''::text))::uuid))) WITH CHECK (((( SELECT current_setting('app.current_user_is_admin'::text, true) AS current_setting) = 'true'::text) OR (user_id = (NULLIF(( SELECT current_setting('app.current_user_id'::text, true) AS current_setting), ''::text))::uuid)));
        """,
        """
            CREATE POLICY job_scores_tenant_select ON public.job_scores FOR SELECT USING (((( SELECT current_setting('app.current_user_is_admin'::text, true) AS current_setting) = 'true'::text) OR (user_id = (NULLIF(( SELECT current_setting('app.current_user_id'::text, true) AS current_setting), ''::text))::uuid)));
        """,
    ),
    "maintenance_run_log": (
        """
            CREATE TABLE public.maintenance_run_log (
                id bigserial NOT NULL,
                run_id bigint NOT NULL,
                ts timestamp with time zone DEFAULT now() NOT NULL,
                level text NOT NULL,
                message text NOT NULL
            );
        """,
        """
            ALTER TABLE ONLY public.maintenance_run_log
                ADD CONSTRAINT maintenance_run_log_pkey PRIMARY KEY (id);
        """,
        """
            CREATE INDEX idx_maintenance_run_log_run_ts ON public.maintenance_run_log USING btree (run_id, id);
        """,
    ),
    "maintenance_runs": (
        """
            CREATE TABLE public.maintenance_runs (
                id bigserial NOT NULL,
                name text NOT NULL,
                started_at timestamp with time zone DEFAULT now() NOT NULL,
                finished_at timestamp with time zone,
                ok boolean,
                rows_touched integer DEFAULT 0 NOT NULL,
                error text
            );
        """,
        """
            ALTER TABLE ONLY public.maintenance_runs
                ADD CONSTRAINT maintenance_runs_pkey PRIMARY KEY (id);
        """,
        """
            CREATE INDEX idx_maintenance_runs_name_started ON public.maintenance_runs USING btree (name, started_at DESC);
        """,
    ),
    "payment_processor_products": (
        """
            CREATE TABLE public.payment_processor_products (
                id uuid DEFAULT gen_random_uuid() NOT NULL,
                processor_id uuid NOT NULL,
                hireex_slug text NOT NULL,
                hireex_kind text NOT NULL,
                external_id text NOT NULL,
                created_at timestamp with time zone DEFAULT now() NOT NULL
            );
        """,
        """
            ALTER TABLE ONLY public.payment_processor_products
                ADD CONSTRAINT payment_processor_products_pkey PRIMARY KEY (id);
        """,
        """
            ALTER TABLE ONLY public.payment_processor_products
                ADD CONSTRAINT uq_processor_product_pair UNIQUE (processor_id, hireex_slug);
        """,
    ),
    "payment_processors": (
        """
            CREATE TABLE public.payment_processors (
                id uuid DEFAULT gen_random_uuid() NOT NULL,
                slug text NOT NULL,
                display_name text NOT NULL,
                is_active boolean DEFAULT false NOT NULL,
                config_jsonb jsonb DEFAULT '{}'::jsonb NOT NULL,
                enabled boolean DEFAULT true NOT NULL,
                created_at timestamp with time zone DEFAULT now() NOT NULL,
                updated_at timestamp with time zone DEFAULT now() NOT NULL
            );
        """,
        """
            ALTER TABLE ONLY public.payment_processors
                ADD CONSTRAINT payment_processors_pkey PRIMARY KEY (id);
        """,
        """
            ALTER TABLE ONLY public.payment_processors
                ADD CONSTRAINT payment_processors_slug_key UNIQUE (slug);
        """,
        """
            CREATE UNIQUE INDEX uq_payment_processor_active ON public.payment_processors USING btree (is_active) WHERE (is_active IS TRUE);
        """,
    ),
    "pending_invitations": (
        """
            CREATE TABLE public.pending_invitations (
                id uuid DEFAULT gen_random_uuid() NOT NULL,
                email public.citext NOT NULL,
                status text DEFAULT 'pending'::text NOT NULL,
                requested_at timestamp with time zone DEFAULT now() NOT NULL,
                referer text,
                ip inet,
                user_agent text,
                note text,
                approved_at timestamp with time zone,
                approved_by uuid,
                rejected_at timestamp with time zone,
                rejected_reason text,
                preferred_locale text DEFAULT 'en'::text NOT NULL,
                CONSTRAINT pending_invitations_status_check CHECK ((status = ANY (ARRAY['pending'::text, 'approved'::text, 'rejected'::text, 'spam'::text, 'revoked'::text])))
            );
        """,
        """
            ALTER TABLE ONLY public.pending_invitations
                ADD CONSTRAINT pending_invitations_pkey PRIMARY KEY (id);
        """,
        """
            CREATE INDEX idx_pending_invitations_status_requested ON public.pending_invitations USING btree (status, requested_at DESC);
        """,
        """
            CREATE UNIQUE INDEX uq_pending_invitations_email_open ON public.pending_invitations USING btree (email) WHERE (status = 'pending'::text);
        """,
        """
            CREATE POLICY pending_invitations_admin_modify ON public.pending_invitations USING ((COALESCE(current_setting('app.current_user_is_admin'::text, true), 'false'::text) = 'true'::text)) WITH CHECK ((COALESCE(current_setting('app.current_user_is_admin'::text, true), 'false'::text) = 'true'::text));
        """,
        """
            CREATE POLICY pending_invitations_admin_select ON public.pending_invitations FOR SELECT USING ((COALESCE(current_setting('app.current_user_is_admin'::text, true), 'false'::text) = 'true'::text));
        """,
    ),
    "plan_prices": (
        """
            CREATE TABLE public.plan_prices (
                id uuid DEFAULT gen_random_uuid() NOT NULL,
                plan text NOT NULL,
                provider text DEFAULT 'lemonsqueezy'::text NOT NULL,
                external_product_id text,
                external_price_id text NOT NULL,
                currency text DEFAULT 'USD'::text NOT NULL,
                amount_cents integer NOT NULL,
                "interval" text DEFAULT 'month'::text NOT NULL,
                active boolean DEFAULT true NOT NULL,
                created_at timestamp with time zone DEFAULT now() NOT NULL,
                updated_at timestamp with time zone DEFAULT now() NOT NULL,
                CONSTRAINT ck_plan_prices_currency_iso4217 CHECK ((currency ~ '^[A-Z]{3}$'::text)),
                CONSTRAINT ck_plan_prices_interval CHECK (("interval" = ANY (ARRAY['month'::text, 'year'::text]))),
                CONSTRAINT ck_plan_prices_plan CHECK ((plan = ANY (ARRAY['free'::text, 'plus'::text, 'pro'::text])))
            );
        """,
        """
            ALTER TABLE ONLY public.plan_prices
                ADD CONSTRAINT plan_prices_pkey PRIMARY KEY (id);
        """,
        """
            CREATE UNIQUE INDEX uq_plan_prices_active ON public.plan_prices USING btree (plan, currency, "interval", provider) WHERE (active = true);
        """,
    ),
    "pricing_config": (
        """
            CREATE TABLE public.pricing_config (
                slug text NOT NULL,
                price_cents integer NOT NULL,
                queries_max integer,
                runs_per_day integer NOT NULL,
                ranked_jobs_per_day integer,
                agents boolean DEFAULT false NOT NULL,
                advanced_edit text DEFAULT 'false'::text NOT NULL,
                retention_days integer NOT NULL,
                updated_at timestamp with time zone DEFAULT now() NOT NULL,
                updated_by uuid,
                CONSTRAINT pricing_config_advanced_edit_check CHECK ((advanced_edit = ANY (ARRAY['true'::text, 'false'::text, 'partial'::text]))),
                CONSTRAINT pricing_config_price_cents_check CHECK ((price_cents >= 0)),
                CONSTRAINT pricing_config_retention_days_check CHECK ((retention_days >= 1)),
                CONSTRAINT pricing_config_runs_per_day_check CHECK ((runs_per_day >= 1))
            );
        """,
        """
            ALTER TABLE ONLY public.pricing_config
                ADD CONSTRAINT pricing_config_pkey PRIMARY KEY (slug);
        """,
        """
            ALTER TABLE public.pricing_config ENABLE ROW LEVEL SECURITY;
        """,
        """
            CREATE POLICY pricing_config_admin_modify ON public.pricing_config USING ((COALESCE(current_setting('app.current_user_is_admin'::text, true), 'false'::text) = 'true'::text)) WITH CHECK ((COALESCE(current_setting('app.current_user_is_admin'::text, true), 'false'::text) = 'true'::text));
        """,
        """
            CREATE POLICY pricing_config_admin_select ON public.pricing_config FOR SELECT USING ((COALESCE(current_setting('app.current_user_is_admin'::text, true), 'false'::text) = 'true'::text));
        """,
    ),
    "pricing_config_audit": (
        """
            CREATE TABLE public.pricing_config_audit (
                id bigserial NOT NULL,
                changed_by uuid,
                changed_at timestamp with time zone DEFAULT now() NOT NULL,
                plan_name text NOT NULL,
                before_json jsonb DEFAULT '{}'::jsonb NOT NULL,
                after_json jsonb DEFAULT '{}'::jsonb NOT NULL,
                actor_email text NOT NULL
            );
        """,
        """
            ALTER TABLE ONLY public.pricing_config_audit
                ADD CONSTRAINT pricing_config_audit_pkey PRIMARY KEY (id);
        """,
        """
            CREATE INDEX ix_pricing_config_audit_plan_name ON public.pricing_config_audit USING btree (plan_name, changed_at DESC);
        """,
        """
            ALTER TABLE public.pricing_config_audit ENABLE ROW LEVEL SECURITY;
        """,
        """
            CREATE POLICY pricing_config_audit_admin_modify ON public.pricing_config_audit USING ((COALESCE(current_setting('app.current_user_is_admin'::text, true), 'false'::text) = 'true'::text)) WITH CHECK ((COALESCE(current_setting('app.current_user_is_admin'::text, true), 'false'::text) = 'true'::text));
        """,
        """
            CREATE POLICY pricing_config_audit_admin_select ON public.pricing_config_audit FOR SELECT USING ((COALESCE(current_setting('app.current_user_is_admin'::text, true), 'false'::text) = 'true'::text));
        """,
    ),
    "score_reuse_audit": (
        """
            CREATE TABLE public.score_reuse_audit (
                id bigserial NOT NULL,
                user_id uuid NOT NULL,
                job_id bigint NOT NULL,
                donor_user_id uuid,
                similarity real NOT NULL,
                llm_score_unified real,
                copied_score_unified real NOT NULL,
                agreement_delta real,
                created_at timestamp with time zone DEFAULT now() NOT NULL
            );
        """,
        """
            ALTER TABLE ONLY public.score_reuse_audit
                ADD CONSTRAINT score_reuse_audit_pkey PRIMARY KEY (id);
        """,
        """
            CREATE INDEX idx_score_reuse_audit_donor ON public.score_reuse_audit USING btree (donor_user_id) WHERE (donor_user_id IS NOT NULL);
        """,
        """
            CREATE INDEX idx_score_reuse_audit_job_id ON public.score_reuse_audit USING btree (job_id);
        """,
        """
            CREATE INDEX idx_score_reuse_audit_user_created ON public.score_reuse_audit USING btree (user_id, created_at DESC);
        """,
        """
            ALTER TABLE public.score_reuse_audit ENABLE ROW LEVEL SECURITY;
        """,
        """
            CREATE POLICY score_reuse_audit_tenant_modify ON public.score_reuse_audit USING (((( SELECT current_setting('app.current_user_is_admin'::text, true) AS current_setting) = 'true'::text) OR (user_id = (NULLIF(( SELECT current_setting('app.current_user_id'::text, true) AS current_setting), ''::text))::uuid))) WITH CHECK (((( SELECT current_setting('app.current_user_is_admin'::text, true) AS current_setting) = 'true'::text) OR (user_id = (NULLIF(( SELECT current_setting('app.current_user_id'::text, true) AS current_setting), ''::text))::uuid)));
        """,
        """
            CREATE POLICY score_reuse_audit_tenant_select ON public.score_reuse_audit FOR SELECT USING (((( SELECT current_setting('app.current_user_is_admin'::text, true) AS current_setting) = 'true'::text) OR (user_id = (NULLIF(( SELECT current_setting('app.current_user_id'::text, true) AS current_setting), ''::text))::uuid)));
        """,
    ),
    "subscription_snapshots": (
        """
            CREATE TABLE public.subscription_snapshots (
                id uuid DEFAULT gen_random_uuid() NOT NULL,
                user_id uuid NOT NULL,
                external_subscription_id text,
                plan text NOT NULL,
                status text NOT NULL,
                current_period_start timestamp with time zone,
                current_period_end timestamp with time zone,
                cancel_at_period_end boolean DEFAULT false NOT NULL,
                raw_event_id text,
                metadata_json jsonb DEFAULT '{}'::jsonb NOT NULL,
                captured_at timestamp with time zone DEFAULT now() NOT NULL,
                processor_slug text DEFAULT 'lemonsqueezy'::text,
                CONSTRAINT ck_subscription_snapshots_plan CHECK ((plan = ANY (ARRAY['free'::text, 'plus'::text, 'pro'::text]))),
                CONSTRAINT ck_subscription_snapshots_status CHECK ((status = ANY (ARRAY['active'::text, 'on_trial'::text, 'past_due'::text, 'unpaid'::text, 'paused'::text, 'cancelled'::text, 'expired'::text])))
            );
        """,
        """
            ALTER TABLE ONLY public.subscription_snapshots
                ADD CONSTRAINT subscription_snapshots_pkey PRIMARY KEY (id);
        """,
        """
            CREATE INDEX idx_sub_snapshots_user_captured ON public.subscription_snapshots USING btree (user_id, captured_at DESC);
        """,
        """
            ALTER TABLE public.subscription_snapshots ENABLE ROW LEVEL SECURITY;
        """,
        """
            CREATE POLICY subscription_snapshots_tenant_modify ON public.subscription_snapshots USING (((( SELECT current_setting('app.current_user_is_admin'::text, true) AS current_setting) = 'true'::text) OR (user_id = (NULLIF(( SELECT current_setting('app.current_user_id'::text, true) AS current_setting), ''::text))::uuid))) WITH CHECK (((( SELECT current_setting('app.current_user_is_admin'::text, true) AS current_setting) = 'true'::text) OR (user_id = (NULLIF(( SELECT current_setting('app.current_user_id'::text, true) AS current_setting), ''::text))::uuid)));
        """,
        """
            CREATE POLICY subscription_snapshots_tenant_select ON public.subscription_snapshots FOR SELECT USING (((( SELECT current_setting('app.current_user_is_admin'::text, true) AS current_setting) = 'true'::text) OR (user_id = (NULLIF(( SELECT current_setting('app.current_user_id'::text, true) AS current_setting), ''::text))::uuid)));
        """,
    ),
    "user_notification_log": (
        """
            CREATE TABLE public.user_notification_log (
                id bigserial NOT NULL,
                user_id uuid NOT NULL,
                channel character varying(16) NOT NULL,
                kind character varying(64) NOT NULL,
                sent_at timestamp with time zone DEFAULT now() NOT NULL,
                source character varying(32) DEFAULT 'unknown'::character varying NOT NULL
            );
        """,
        """
            COMMENT ON COLUMN public.user_notification_log.channel IS 'email | push | sms (only ''email'' for v1)';
        """,
        """
            COMMENT ON COLUMN public.user_notification_log.kind IS 'logical message type: daily_shortlist | weekly_digest | preflight | …';
        """,
        """
            COMMENT ON COLUMN public.user_notification_log.source IS 'score_flow | catch_up_cron | manual_admin | …';
        """,
        """
            ALTER TABLE ONLY public.user_notification_log
                ADD CONSTRAINT user_notification_log_pkey PRIMARY KEY (id);
        """,
        """
            CREATE INDEX idx_user_notification_log_user_kind_sent_at ON public.user_notification_log USING btree (user_id, kind, sent_at DESC);
        """,
    ),
    "user_sessions": (
        """
            CREATE TABLE public.user_sessions (
                id uuid DEFAULT gen_random_uuid() NOT NULL,
                user_id uuid NOT NULL,
                jwt_id text NOT NULL,
                refresh_token_hash text,
                last_active_at timestamp with time zone DEFAULT now() NOT NULL,
                expires_at timestamp with time zone NOT NULL,
                ip inet,
                user_agent text,
                revoked_at timestamp with time zone
            );
        """,
        """
            ALTER TABLE ONLY public.user_sessions
                ADD CONSTRAINT uq_user_sessions_jti UNIQUE (jwt_id);
        """,
        """
            ALTER TABLE ONLY public.user_sessions
                ADD CONSTRAINT user_sessions_pkey PRIMARY KEY (id);
        """,
        """
            CREATE INDEX ix_user_sessions_user_id ON public.user_sessions USING btree (user_id);
        """,
        """
            ALTER TABLE public.user_sessions ENABLE ROW LEVEL SECURITY;
        """,
        """
            CREATE POLICY user_sessions_tenant_modify ON public.user_sessions USING (((( SELECT current_setting('app.current_user_is_admin'::text, true) AS current_setting) = 'true'::text) OR (user_id = (NULLIF(( SELECT current_setting('app.current_user_id'::text, true) AS current_setting), ''::text))::uuid))) WITH CHECK (((( SELECT current_setting('app.current_user_is_admin'::text, true) AS current_setting) = 'true'::text) OR (user_id = (NULLIF(( SELECT current_setting('app.current_user_id'::text, true) AS current_setting), ''::text))::uuid)));
        """,
        """
            CREATE POLICY user_sessions_tenant_select ON public.user_sessions FOR SELECT USING (((( SELECT current_setting('app.current_user_is_admin'::text, true) AS current_setting) = 'true'::text) OR (user_id = (NULLIF(( SELECT current_setting('app.current_user_id'::text, true) AS current_setting), ''::text))::uuid)));
        """,
    ),
    "user_settings": (
        """
            CREATE TABLE public.user_settings (
                user_id uuid NOT NULL,
                archetype text,
                skipped_onboarding boolean DEFAULT false NOT NULL,
                backend text,
                model_default text,
                model_fallback text,
                base_url text,
                prefilter_model text,
                source_enabled jsonb,
                dedup_cosine_threshold real,
                dedup_similar_threshold real,
                openrouter_api_key text,
                tavily_api_key text,
                updated_at timestamp with time zone DEFAULT now() NOT NULL
            );
        """,
        """
            ALTER TABLE ONLY public.user_settings
                ADD CONSTRAINT user_settings_pkey PRIMARY KEY (user_id);
        """,
        """
            ALTER TABLE public.user_settings ENABLE ROW LEVEL SECURITY;
        """,
        """
            CREATE POLICY user_settings_self ON public.user_settings USING (((( SELECT current_setting('app.current_user_is_admin'::text, true) AS current_setting) = 'true'::text) OR (user_id = (NULLIF(( SELECT current_setting('app.current_user_id'::text, true) AS current_setting), ''::text))::uuid))) WITH CHECK (((( SELECT current_setting('app.current_user_is_admin'::text, true) AS current_setting) = 'true'::text) OR (user_id = (NULLIF(( SELECT current_setting('app.current_user_id'::text, true) AS current_setting), ''::text))::uuid)));
        """,
    ),
    "users": (
        """
            CREATE TABLE public.users (
                id uuid DEFAULT gen_random_uuid() NOT NULL,
                email public.citext NOT NULL,
                display_name text,
                is_admin boolean DEFAULT false NOT NULL,
                plan text DEFAULT 'free'::text NOT NULL,
                org_id uuid,
                billing_customer_id text,
                billing_subscription_id text,
                created_at timestamp with time zone DEFAULT now() NOT NULL,
                last_active_at timestamp with time zone,
                plan_started_at timestamp with time zone,
                plan_renews_at timestamp with time zone,
                profile_embedding public.vector(384),
                is_ultra_admin boolean DEFAULT false NOT NULL,
                deleted_at timestamp with time zone,
                is_synthetic boolean DEFAULT false NOT NULL,
                has_nerd_pack boolean DEFAULT false NOT NULL,
                nerd_pack_until timestamp with time zone,
                profile_revision integer DEFAULT 1 NOT NULL,
                email_digest_enabled boolean DEFAULT true NOT NULL,
                payment_grace_until timestamp with time zone,
                min_unified_score integer,
                role_preferences jsonb,
                geo_preferences jsonb,
                CONSTRAINT ck_users_min_unified_score_range CHECK (((min_unified_score IS NULL) OR ((min_unified_score >= 0) AND (min_unified_score <= 100)))),
                CONSTRAINT ck_users_plan_slug CHECK ((plan = ANY (ARRAY['free'::text, 'plus'::text, 'pro'::text])))
            );
        """,
        """
            COMMENT ON COLUMN public.users.email_digest_enabled IS 'MT-637 — opt-out of the daily shortlist digest. Suppression is too coarse: a user who unsubscribes from the digest still wants magic-links.';
        """,
        """
            ALTER TABLE ONLY public.users
                ADD CONSTRAINT uq_users_email UNIQUE (email);
        """,
        """
            ALTER TABLE ONLY public.users
                ADD CONSTRAINT users_pkey PRIMARY KEY (id);
        """,
        """
            CREATE INDEX idx_users_active_created_at ON public.users USING btree (created_at DESC) WHERE (deleted_at IS NULL);
        """,
        """
            CREATE INDEX idx_users_created_at ON public.users USING btree (created_at DESC);
        """,
        """
            CREATE INDEX idx_users_is_synthetic ON public.users USING btree (is_synthetic) WHERE (is_synthetic = true);
        """,
        """
            CREATE INDEX idx_users_payment_grace_until ON public.users USING btree (payment_grace_until) WHERE (payment_grace_until IS NOT NULL);
        """,
        """
            CREATE INDEX idx_users_plan_created_at ON public.users USING btree (plan, created_at DESC);
        """,
        """
            CREATE INDEX idx_users_profile_embedding_hnsw ON public.users USING hnsw (profile_embedding public.vector_cosine_ops) WITH (m='16', ef_construction='64') WHERE (profile_embedding IS NOT NULL);
        """,
        """
            CREATE UNIQUE INDEX ix_users_email ON public.users USING btree (email);
        """,
        """
            CREATE INDEX ix_users_has_nerd_pack ON public.users USING btree (id) WHERE (has_nerd_pack = true);
        """,
        """
            CREATE INDEX ix_users_org_id ON public.users USING btree (org_id);
        """,
        """
            ALTER TABLE public.users ENABLE ROW LEVEL SECURITY;
        """,
        """
            CREATE POLICY users_self_modify ON public.users USING (((COALESCE(current_setting('app.current_user_is_admin'::text, true), 'false'::text) = 'true'::text) OR ((current_setting('app.current_user_id'::text, true) IS NOT NULL) AND (current_setting('app.current_user_id'::text, true) <> ''::text) AND ((id)::text = current_setting('app.current_user_id'::text, true))))) WITH CHECK (((COALESCE(current_setting('app.current_user_is_admin'::text, true), 'false'::text) = 'true'::text) OR ((current_setting('app.current_user_id'::text, true) IS NOT NULL) AND (current_setting('app.current_user_id'::text, true) <> ''::text) AND ((id)::text = current_setting('app.current_user_id'::text, true)))));
        """,
        """
            CREATE POLICY users_self_select ON public.users FOR SELECT USING (((COALESCE(current_setting('app.current_user_is_admin'::text, true), 'false'::text) = 'true'::text) OR ((current_setting('app.current_user_id'::text, true) IS NOT NULL) AND (current_setting('app.current_user_id'::text, true) <> ''::text) AND ((id)::text = current_setting('app.current_user_id'::text, true)))));
        """,
    ),
    "webhook_inbox": (
        """
            CREATE TABLE public.webhook_inbox (
                id uuid DEFAULT gen_random_uuid() NOT NULL,
                provider text NOT NULL,
                event_id text NOT NULL,
                kind text,
                payload jsonb DEFAULT '{}'::jsonb NOT NULL,
                received_at timestamp with time zone DEFAULT now() NOT NULL,
                processed_at timestamp with time zone,
                error text,
                attempts integer DEFAULT 0 NOT NULL,
                processor_slug text DEFAULT 'lemonsqueezy'::text NOT NULL
            );
        """,
        """
            ALTER TABLE ONLY public.webhook_inbox
                ADD CONSTRAINT uq_webhook_inbox_provider_event UNIQUE (provider, event_id);
        """,
        """
            ALTER TABLE ONLY public.webhook_inbox
                ADD CONSTRAINT webhook_inbox_pkey PRIMARY KEY (id);
        """,
        """
            CREATE INDEX gin_webhook_inbox_payload ON public.webhook_inbox USING gin (payload jsonb_path_ops);
        """,
        """
            CREATE INDEX idx_webhook_inbox_received ON public.webhook_inbox USING btree (received_at DESC);
        """,
        """
            CREATE UNIQUE INDEX uq_webhook_inbox_processor_event ON public.webhook_inbox USING btree (processor_slug, event_id);
        """,
    ),
}

_FOREIGN_KEYS: tuple[str, ...] = (
    """
        ALTER TABLE ONLY public.agent_job_postings
            ADD CONSTRAINT agent_job_postings_company_id_fkey FOREIGN KEY (company_id) REFERENCES public.agent_companies(id) ON DELETE RESTRICT;
    """,
    """
        ALTER TABLE ONLY public.agent_job_postings
            ADD CONSTRAINT agent_job_postings_duplicate_of_fkey FOREIGN KEY (duplicate_of) REFERENCES public.agent_job_postings(id) ON DELETE SET NULL;
    """,
    """
        ALTER TABLE ONLY public.app_settings
            ADD CONSTRAINT app_settings_updated_by_fkey FOREIGN KEY (updated_by) REFERENCES public.users(id) ON DELETE SET NULL;
    """,
    """
        ALTER TABLE ONLY public.approved_invitations
            ADD CONSTRAINT approved_invitations_approved_by_fkey FOREIGN KEY (approved_by) REFERENCES public.users(id) ON DELETE SET NULL;
    """,
    """
        ALTER TABLE ONLY public.billing_accounts
            ADD CONSTRAINT billing_accounts_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;
    """,
    """
        ALTER TABLE ONLY public.entitlement_snapshots
            ADD CONSTRAINT entitlement_snapshots_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;
    """,
    """
        ALTER TABLE ONLY public.agent_health_snapshots
            ADD CONSTRAINT fk_agent_health_user FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;
    """,
    """
        ALTER TABLE ONLY public.job_scores
            ADD CONSTRAINT fk_job_scores_user FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;
    """,
    """
        ALTER TABLE ONLY public.invoice_snapshots
            ADD CONSTRAINT invoice_snapshots_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;
    """,
    """
        ALTER TABLE ONLY public.job_embeddings
            ADD CONSTRAINT job_embeddings_job_id_fkey FOREIGN KEY (job_id) REFERENCES public.job_listings(id) ON DELETE CASCADE;
    """,
    """
        ALTER TABLE ONLY public.job_listings
            ADD CONSTRAINT job_listings_duplicate_of_fkey FOREIGN KEY (duplicate_of) REFERENCES public.job_listings(id) ON DELETE SET NULL;
    """,
    """
        ALTER TABLE ONLY public.job_listings
            ADD CONSTRAINT job_listings_score_reused_from_fkey FOREIGN KEY (score_reused_from) REFERENCES public.job_listings(id) ON DELETE SET NULL;
    """,
    """
        ALTER TABLE ONLY public.job_scores
            ADD CONSTRAINT job_scores_job_id_fkey FOREIGN KEY (job_id) REFERENCES public.job_listings(id) ON DELETE CASCADE;
    """,
    """
        ALTER TABLE ONLY public.maintenance_run_log
            ADD CONSTRAINT maintenance_run_log_run_id_fkey FOREIGN KEY (run_id) REFERENCES public.maintenance_runs(id) ON DELETE CASCADE;
    """,
    """
        ALTER TABLE ONLY public.payment_processor_products
            ADD CONSTRAINT payment_processor_products_processor_id_fkey FOREIGN KEY (processor_id) REFERENCES public.payment_processors(id) ON DELETE CASCADE;
    """,
    """
        ALTER TABLE ONLY public.pending_invitations
            ADD CONSTRAINT pending_invitations_approved_by_fkey FOREIGN KEY (approved_by) REFERENCES public.users(id) ON DELETE SET NULL;
    """,
    """
        ALTER TABLE ONLY public.pricing_config
            ADD CONSTRAINT pricing_config_updated_by_fkey FOREIGN KEY (updated_by) REFERENCES public.users(id) ON DELETE SET NULL;
    """,
    """
        ALTER TABLE ONLY public.score_reuse_audit
            ADD CONSTRAINT score_reuse_audit_donor_user_id_fkey FOREIGN KEY (donor_user_id) REFERENCES public.users(id) ON DELETE SET NULL;
    """,
    """
        ALTER TABLE ONLY public.score_reuse_audit
            ADD CONSTRAINT score_reuse_audit_job_id_fkey FOREIGN KEY (job_id) REFERENCES public.job_listings(id) ON DELETE CASCADE;
    """,
    """
        ALTER TABLE ONLY public.score_reuse_audit
            ADD CONSTRAINT score_reuse_audit_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;
    """,
    """
        ALTER TABLE ONLY public.subscription_snapshots
            ADD CONSTRAINT subscription_snapshots_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;
    """,
    """
        ALTER TABLE ONLY public.user_notification_log
            ADD CONSTRAINT user_notification_log_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;
    """,
    """
        ALTER TABLE ONLY public.user_sessions
            ADD CONSTRAINT user_sessions_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;
    """,
    """
        ALTER TABLE ONLY public.user_settings
            ADD CONSTRAINT user_settings_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;
    """,
)

_SEED_ROWS: tuple[str, ...] = (
    """
    INSERT INTO public.pricing_config
        (slug, price_cents, queries_max, runs_per_day, ranked_jobs_per_day,
         agents, advanced_edit, retention_days)
    VALUES
        ('free', 0, 1, 1, 3, false, 'false', 7),
        ('plus', 0, 3, 2, 30, false, 'partial', 30),
        ('pro', 0, NULL, 4, NULL, true, 'true', 180);
    """,
    """
    INSERT INTO public.app_settings (key, value) VALUES ('mode', '"preflight"'::jsonb);
    """,
    """
    INSERT INTO public.payment_processors
        (slug, display_name, is_active, enabled, config_jsonb)
    VALUES (
        'lemonsqueezy', 'Lemon Squeezy', false, false,
        '{"api_key": "", "catalog": {}, "api_base": "https://api.lemonsqueezy.com/v1", "store_id": "", "webhook_secret": "", "portal_return_url": "", "checkout_success_url": ""}'::jsonb
    );
    """,
)

# Append-only tables: the runtime role gets only what their writers need.
_NARROW_GRANTS: dict[str, str] = {
    "admin_audit": "SELECT, INSERT",
    "agent_audit_entries": "SELECT, INSERT",
    "email_outbox": "SELECT, INSERT, UPDATE",
    "maintenance_run_log": "SELECT, INSERT",
    "pricing_config_audit": "SELECT, INSERT",
}
_TABLE_DML = "SELECT, INSERT, UPDATE, DELETE"


def _grant_statements() -> list[str]:
    stmts = [f"GRANT USAGE ON SCHEMA public TO {RUNTIME_ROLE}"]
    for table in _TABLES:
        privileges = _NARROW_GRANTS.get(table, _TABLE_DML)
        stmts.append(f"GRANT {privileges} ON TABLE public.{table} TO {RUNTIME_ROLE}")
    stmts.append(
        f"GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO {RUNTIME_ROLE}",
    )
    stmts.append(
        "ALTER DEFAULT PRIVILEGES IN SCHEMA public "
        f"GRANT {_TABLE_DML} ON TABLES TO {RUNTIME_ROLE}",
    )
    stmts.append(
        "ALTER DEFAULT PRIVILEGES IN SCHEMA public "
        f"GRANT USAGE, SELECT ON SEQUENCES TO {RUNTIME_ROLE}",
    )
    return stmts


def _run(statements: Iterable[str]) -> None:
    # Dedent so function bodies and comments are stored without the
    # indentation of this file.
    for stmt in statements:
        op.execute(textwrap.dedent(stmt).strip())


def upgrade() -> None:
    """Create the whole schema on an empty database."""
    _run((*_EXTENSIONS, *_ROLES, *_FUNCTIONS))
    for statements in _TABLES.values():
        _run(statements)
    _run((*_FOREIGN_KEYS, *_SEED_ROWS))
    _run(_grant_statements())


def downgrade() -> None:
    """Drop every table and function created above; keep extensions and roles."""
    op.execute(
        "ALTER DEFAULT PRIVILEGES IN SCHEMA public "
        f"REVOKE {_TABLE_DML} ON TABLES FROM {RUNTIME_ROLE}",
    )
    op.execute(
        "ALTER DEFAULT PRIVILEGES IN SCHEMA public "
        f"REVOKE USAGE, SELECT ON SEQUENCES FROM {RUNTIME_ROLE}",
    )
    op.execute(f"REVOKE USAGE ON SCHEMA public FROM {RUNTIME_ROLE}")
    op.execute(
        "DROP TABLE IF EXISTS "
        + ", ".join(f"public.{table}" for table in _TABLES)
        + " CASCADE",
    )
    for function in _FUNCTION_NAMES:
        op.execute(f"DROP FUNCTION IF EXISTS public.{function}() CASCADE")
