# Architecture

HireEx is a multi-tenant SaaS: one codebase, one Postgres database, per-user profiles and job scores, multi-tenant wallet + billing.

## System topology

```
                       ┌─────────────────────────┐
                       │  Ingest Adapters        │
                       │ LinkedIn, JobSpy,       │
                       │ ATS Direct, RemoteOK RSS│
                       └────────────┬────────────┘
                                    │
                                    v
                    ┌───────────────────────────┐
                    │   Prefect (removed)       │
                    │   Tenacity retries        │
                    │   Asyncio concurrency     │
                    └────────────┬──────────────┘
                                 │
                                 v
          ┌──────────────────────────────────────┐
          │   LLM Pipeline (orchestrated)        │
          │ ┌─ Ingest → Prefilter → Score ─┐   │
          │ │  (flows/*.py)                 │   │
          │ │  Dedup, LLM drop, Scoring     │   │
          │ │  Wallet debit, Audit trail    │   │
          │ └──────────────────────────────┘   │
          └──────┬──────────────────────────────┘
                 │
        ┌────────┴────────┐
        │                 │
        v                 v
   ┌─────────┐       ┌─────────┐
   │ FastAPI │       │ Next.js │
   │ api/    │       │ web/    │
   └────┬────┘       └────┬────┘
        │                 │
        └─────────┬───────┘
                  │
         ┌────────────────┐
         │   Postgres +   │
         │   Pgvector +   │
         │   Redis        │
         └────────────────┘
```

## Container deployment (docker-compose)

```
┌─────────────────────────────────────────────────────────────────┐
│ Caddy Reverse Proxy (optional: deploy/vps/Caddyfile.fragment)  │
│ Handles TLS, routes / → web, /api → api                        │
└────────┬────────────────────────────────────────────────────────┘
         │
    ┌────┴──────────────────────────────┐
    │                                    │
    v                                    v
┌──────────────┐              ┌──────────────────┐
│ hireex-web   │              │   hireex-api     │
│ Node 20      │              │   Python 3.12    │
│ Next.js 16   │              │   FastAPI        │
│ Port 3000    │              │   Uvicorn        │
└──────┬───────┘              │   Port 8000      │
       │                      └────────┬─────────┘
       │                               │
       │ (internal docker network)     │
       │                               │
       └───────────────┬───────────────┘
                       │
        ┌──────────────┼──────────────┐
        │              │              │
        v              v              v
┌─────────────┐  ┌──────────┐  ┌──────────┐
│ hireex-db   │  │hireex-   │  │Qdrant    │
│ Postgres 15 │  │redis     │  │(optional)│
│ Port 5432   │  │ Port 6379│  │          │
└─────────────┘  └──────────┘  └──────────┘
```

**Loopback bind** (`127.0.0.1` only on Postgres/Redis, `docker-compose.yml:28–29`) prevents accidental exposure if the dev file ships to a public host.

## Ingestion layer (`core/sources/`)

Four adapters, all registered via `@register_source` decorator:

### LinkedIn (`core/sources/linkedin/`)

- **File**: `core/sources/linkedin/adapter.py` + `core/sources/linkedin/api.py`
- **Auth**: Session-based (cookies + session state).
- **Capabilities**: Search by keyword, location, filters (salary, company, date posted).
- **Checkpoint**: `.hireex/` on-disk state (removed in multi-tenant; now in-memory per session).
- **Rate limiter**: `AsyncTokenBucket` per session to avoid detection.
- **Fallback**: Mock adapter via `HIREEX_USE_MOCK_LINKEDIN=true` for testing.

### JobSpy (`core/sources/jobspy/`)

- **File**: `core/sources/jobspy/adapter.py`
- **Wraps**: JobSpy library (six public boards: Indeed, Glassdoor, ZipRecruiter, LinkedIn, Google Jobs, Bayt).
- **Cheap**: No auth, public feeds.
- **Idempotent**: Dedup via `dedup_hash` (title + company + source + location).

### ATS Direct (`core/sources/ats_direct/`)

- **File**: `core/sources/ats_direct/adapter.py`
- **Covers**: Greenhouse, Lever, Ashby, Workable (company career pages).
- **Auth**: Company-specific API keys stored in user settings (`user_settings.source_credentials`).

### RemoteOK + WeWorkRemotely (`core/sources/remote_rss/`)

- **File**: `core/sources/remote_rss/adapter.py`
- **Feed**: RSS (remote-first job boards).

**Registry** (`core/sources/registry.py`):
- `get_enabled_adapters(user_id)` returns list of active adapters per tenant's `user_settings.source_enabled` flags.
- `all_sources()` returns full registry.
- Default-OFF policy; LinkedIn is default-ON only if `HIREEX_LINKEDIN_GRANDFATHERED=true`.

## Ingestion flow (`flows/ingest.py`, `flows/agent_ingest.py`)

**Entry point**: `flows/ingest.py::ingest_task(user_id, run_mode='auto')`

1. **Fetch**: Fan out over enabled adapters, normalize each posting into a dict matching `JobListing` schema.
2. **Shared-fetch TTL** (MT-235): Two tenants with identical (source, query, location) tuple within 30 min share one upstream HTTP call (Redis cache). TTL tunable via `HIREEX_INGEST_SHARED_FETCH_TTL`.
3. **Dedup**: Compare incoming titles + companies against existing rows using `rapidfuzz.fuzz.token_set_ratio()`. Duplicates marked `is_duplicate=True`.
4. **Semantic check** (optional): If `semantic_enabled=True`, embed title + description and check `semantic_lookup()` for near-duplicates via pgvector.
5. **Stoplists**: Filter against user's blacklisted companies + title regexes (fuzz + exact match, `core/filters/stoplists.py`).
6. **Write**: Upsert into `job_listings` table. Set `status='ingested'`, `user_id`, `is_in_flight=False`.
7. **Post-fetch promote**: `promote_agent_postings_to_ingest()` pulls from agent signal channels and merges with main batch.

**Shared-fetch cache key** (`flows/ingest.py:75–80`): SHA256 hash of `(source, query, location, limit, filters_json)` → 30-min TTL in Redis.

## Pre-filtering (`flows/prefilter.py`, `core/filters/llm_prefilter.py`)

**Entry point**: `flows/prefilter.py::prefilter_task(user_id, limit=500, batch_size=50)`

1. **Load**: Fetch unfiltered jobs from `job_listings` where `status='ingested'`.
2. **LLM call**: Send title + description to cheap LLM (e.g., `claude-opus-4-mini`).
3. **Prompt**: `prompts/filter_job.md` (five-bucket classification: strong-yes / yes / maybe / no / strong-no).
4. **Write**: Update `job_listings.prefilter_score`, `prefilter_confidence`, `prefilter_reasoning`.
5. **Archive**: If score < threshold, move row to `filtered_jobs` table (soft delete).

**LLMPrefilter class** (`core/filters/llm_prefilter.py`): Async wrapper around the cheap backend; handles retries via tenacity.

## Scoring flow (`flows/score.py`)

**Entry point**: `flows/score.py::score_task(user_id)`

1. **Load unscored**: Query `job_scores` where `is_in_flight=False` and `unified_score IS NULL`, lock rows with `SELECT … FOR UPDATE` on per-tenant `job_scores` mutex (MT-550).
2. **Per-job loop**:
   - Fetch candidate profile via `get_candidate_profile_for_user(user_id)`.
   - Render `prompts/score_job.md` with `{{ job }}` + `{{ profile }}`.
   - **Reuse check** (Pro/Plus): Call `core.scoring.reuse.find_donor()` — nearest-neighbour profile embedding lookup + check if donor has scored same job. If match + live mode: copy donor score, skip LLM, write `score_origin='copied_from_user_<UUID>'`.
   - **LLM call**: If no donor or shadow mode: call strong LLM via `core.scoring.engine.JobScorer`, parse JSON response via Pydantic schema.
   - **Wallet gate**: Before calling LLM, quote via `core.billing.wallet.quote_call()`. If unaffordable, raise `InsufficientFunds`.
   - **Persist**: Write via `core.scoring.with_quote.score_and_persist_with_wallet()` (wraps per-user upsert + wallet debit).
3. **Audit trail**: `job_scores` columns: `match_score`, `penalty_score`, `risk_score`, `friction_score`, `unified_score`, `reasoning`, `tailoring_hint`, `score_origin`, `score_origin_similarity`, `model_used`, `cost_cents_actual`, `cost_cents_charged`.
4. **Cleanup**: Unlock rows.

**MT-550 per-user mutex**: Stored in `job_scores.is_in_flight` (one row per (user, job)). Two users scoring the same JD no longer block each other.

**MT-07 reuse policy** (`core/scoring/per_user.py:reuse_policy()`): Returns `ReusePolicy` (live / shadow / off) per `(plan, has_byok, is_admin)`.

## Wallet & billing (`core/billing/wallet.py`, `core/billing/pricing.py`)

**Quote** (`wallet.quote_call(user_id, model, session)`):
- Look up `model` in `CATALOG` (OpenRouter pricing + HireEx markup).
- Fetch `users.balance_cents` + `users.monthly_credit_cents`.
- Check affordability: `balance + monthly_credit >= charged`.
- For Plus users on Pro models: check `plus_pro_taster_remaining` quota (MT-25).
- Return `WalletQuote` (charged_cents, affordable, tier_min, pro_taster_remaining).

**Consume** (`wallet.consume_call(user_id, model, session, actual_cents_or)`):
- Inside atomic transaction (SELECT … FOR UPDATE on `users` row).
- Debit: `balance_cents -= charged`, cap to zero.
- Ledger: Insert row into `wallet_ledger` (user_id, operation, amount, ledger_id).
- Audit: Insert into `model_calls` (user_id, model, prompt_tokens, completion_tokens, cost_cents_actual, cost_cents_charged, status='completed').
- Return `ChargeReceipt`.

**Topup** (Lemonsqueezy webhook → `core.billing.lemonsqueezy.handle_order_created()`):
- User purchases plan → webhook fires → insert `wallet_ledger` row (operation='topup').

**Refund** (`core.scoring.with_quote.refund_call()`):
- LLM call failed → credit back the debit.

## Score reuse (`core/scoring/reuse.py`)

**Profile embedding** (`embed_profile(profile) → Vector(384)`):
- Deterministic flatten: `build_profile_text()` → target role, skills, salary floor, visa, etc.
- BAAI/bge-small-en-v1.5 via `core.semantic.embedder` (shared fastembed, 384 dims).
- Write to `users.profile_embedding` on profile update.

**Donor lookup** (`find_donor(user_id, job_id, session)`):
- Query: `SELECT donor_user_id, similarity FROM users JOIN job_scores ON … WHERE (user_id, job_id) NOT IN (already_scored_by_user) ORDER BY similarity DESC LIMIT 1` (HNSW index).
- Return `DonorMatch` or `None`.

**Audit trail** (`score_reuse_audit` table):
- Shadow mode: record would-have-been delta (LLM score vs. donor copy).
- Live mode: no shadow record; only `job_scores.score_origin='copied_from_user_<UUID>'`.

## API (`api/`)

**Main app** (`api/main.py`):
- FastAPI with lifespan hooks (`lifespan()`).
- CORS: Allow `settings.web.public_origin` (prod) or `localhost:3000` (dev if `settings.web.cors_dev`).
- Auth middleware: `api.deps.auth.get_current_user()` on all routes except `/healthz` + `/auth/*`.
- Structured JSON logging + Sentry wiring.

**Routers**:
- `/jobs` — list, filter, archive, rescore.
- `/settings` — profile, source toggles, billing.
- `/wallet` — balance, ledger history.
- `/rescore` — trigger scoring on subset.
- `/score` — get single job score + reasoning.
- `/agent` — signal channels, task status.
- `/admin` — user management, billing override.
- `/health` — liveness probe.

**Rate limiter** (`api.middleware.rate_limiter.py`): Token-bucket per user, stored in Redis. Configurable per route.

**Auth** (`api.deps.auth.py`): JWT bearer token from GoTrue. Extracts `sub` (user_id) claim.

## Web (`web/src/app/`)

**Layout** (`layout.tsx`): Root layout (metadata, PWA manifest, icons). Per-locale layout under `[locale]/layout.tsx` (MT-170: SSR renders correct `lang` + `dir`).

**Pages**:
- `/jobs` — triage table (TanStack Query + Table 8, filters, score columns, bulk archive).
- `/score/[id]` — detail view + re-score controls.
- `/settings/profile` — candidate profile editor.
- `/settings/sources` — toggle adapters, add ATS API keys.
- `/wallet` — balance, ledger.

**Client state**: TanStack Query for server state, Zustand for UI state.

**Dark mode**: Default dark, `prefers-color-scheme` respects system. Tokens in `web/src/lib/theme.ts`.

## Database schema (`core/db/models.py`)

**Core tables**:
- `users` — tenant record. Columns: `id` (UUID), `email`, `plan`, `balance_cents`, `monthly_credit_cents`, `profile_embedding` (vector, 384).
- `user_settings` — JSON blob for per-tenant config (source_enabled, source_credentials, etc.).
- `job_listings` — normalized postings. Columns: `id` (pk), `user_id` (FK), `source`, `external_id`, `title`, `company`, `description`, `url`, `posted_at`, `dedup_hash`, `is_duplicate`, `is_in_flight`, `status`.
- `filtered_jobs` — soft-deleted jobs. Schema mirrors `job_listings` + `prefilter_score`, `prefilter_reason`.
- `job_scores` — per-(user, job) fit score. Columns: `id`, `user_id`, `job_id`, `match_score`, `penalty_score`, `risk_score`, `friction_score`, `unified_score`, `reasoning`, `tailoring_hint`, `model_used`, `cost_cents_*`, `score_origin`, `score_origin_similarity`, `is_in_flight`.
- `model_calls` — LLM audit trail. Columns: `id`, `user_id`, `model`, `prompt_tokens`, `completion_tokens`, `cost_cents_actual`, `cost_cents_charged`, `status` ('authorising', 'completed', 'rejected_by_or'), `created_at`.
- `wallet_ledger` — billing ledger. Columns: `id`, `user_id`, `operation` (topup, consume, refund), `amount_cents`, `balance_after_cents`, `created_at`.
- `score_reuse_audit` — shadow-mode delta. Columns: `id`, `user_id`, `job_id`, `donor_user_id`, `similarity`, `llm_result`, `donor_result`, `delta_reason`.

**Indexes** (critical):
- `idx_job_listings_user_dedup` on `(user_id, dedup_hash)` — dedup lookups.
- `idx_job_scores_user_job` on `(user_id, job_id)` — per-user upsert.
- `idx_users_profile_embedding_hnsw` on `profile_embedding` (pgvector HNSW) — donor lookup.

## Request → Score → Wallet → Audit flow (1-second lifecycle)

```
GET /api/jobs?unscored=true
    │
    └─→ FastAPI auth middleware
    │   extract JWT → get_current_user() → user_id
    │
    ├─→ Query db: SELECT * FROM job_scores WHERE user_id=? AND unified_score IS NULL
    │
    └─→ For each job:
        │
        ├─→ wallet.quote_call(model='claude-opus-4', user_id, session)
        │   │ Look up OpenRouter pricing + HireEx markup
        │   │ Check balance + monthly_credit >= charged
        │   │ Check Pro-taster quota if Plus user
        │   │
        │   └─→ Return WalletQuote(charged_cents=285, affordable=True, ...)
        │
        ├─→ IF not affordable: return 402 Payment Required
        │
        ├─→ scoring.reuse.find_donor(user_id, job_id)
        │   │ Query: SELECT * FROM users JOIN job_scores … WHERE profile_embedding <-> user.profile_embedding ORDER BY distance
        │   │
        │   └─→ Return DonorMatch(donor_user_id, similarity=0.87) OR None
        │
        ├─→ IF donor found AND live mode:
        │   │ Copy donor's job_scores row
        │   │ Write score_origin='copied_from_user_<UUID>'
        │   │
        │   └─→ Skip LLM, persist, return
        │
        ├─→ ELSE (no donor or shadow mode):
        │   │ engine.JobScorer.score(job, profile, model)
        │   │ │ Render prompts/score_job.md
        │   │ │ Call OpenRouter (or local backend)
        │   │ │ Parse JSON, validate vs Pydantic schema
        │   │ │
        │   │ └─→ Return ScorePayload(match=85, penalty=10, risk=5, ...)
        │   │
        │   └─→ wallet.consume_call(model, user_id, session)
        │       │ Atomic txn: SELECT … FOR UPDATE users
        │       │ Debit: balance_cents -= 285
        │       │ Insert wallet_ledger row
        │       │ Insert model_calls row (status='completed')
        │       │
        │       └─→ Return ChargeReceipt(charged_cents=285, ...)
        │
        └─→ scoring.per_user.upsert_job_score(user_id, job_id, payload)
            │ INSERT INTO job_scores (user_id, job_id, match_score, ...)
            │ ON CONFLICT (user_id, job_id) DO UPDATE SET ...
            │
            └─→ job_scores row persisted
```

## Agent surface (`core/agents/`)

**Coordinator** (`core.agents.coordinator.Coordinator`):
- Boots with `BootDecompositionProbe` (MT-14 diagram generation).
- Main loop: reseed channels (if `HIREEX_AGENT__RESEED_FROM_DB=true`), dispatch tasks, update metrics.
- Scheduling via `PriorityScheduler`; per-task budgets (Tavily calls, LLM tokens).
- Tick metrics: `agent_ticks_total`, `agent_current_tick_wall_seconds`, `agent_priority_queue_length`.

**Probes** (`core.agents.probes/`):
- `RelevanceGateProbe` — short-circuit irrelevant tasks.
- `ClassifySignalProbe` — categorize inbound signal (HTML + URL → domain + intent).
- `BootDecompositionProbe` — multi-agent orchestration.
- `ExtractCustomHtmlProbe` — pull structured data from target page.

**Dispatch** (`core.agents.dispatch.dispatch_task()`): Route task to appropriate handler.

**Quarantine & verify** (`core.agents.quarantine`, `core.agents.self_verify`): Log successes/failures, check output against invariants.

## Admin pipeline (`api/supervisor.py`)

**Auto-cycle** (if `HIREEX_AUTO_PIPELINE=1`):
1. Check proc status (idle / running / exited).
2. If idle/exited: start with default args.
3. Wait until exit.
4. Sleep for `interval` (30 min ingest, 5 min score).
5. Loop.

**MT-231 replica safety**: Leader election via `pg_try_advisory_lock(hashtext('supervisor:'+name))`. One replica per tick acquires lock, others skip.

**Admin-only scope** (MT-250): Runs as default user. Full per-user fan-out deferred to MT-251.

## Observability

**JSON logging** (`core.observability.json_logging.py`): Structured logs, one JSON object per line.

**Sentry** (`core.observability.sentry.py`): Error tracking. Workload-tagged (api / worker / agent).

**Metrics** (`core.cache.proc_metrics`): Prometheus-style gauges + counters.

**Request tracing** (`api.middleware.trace_id.py`): X-Trace-ID header propagated across services.

## Configuration & secrets

**Environment variables**:
- `HIREEX_INGEST_SHARED_FETCH_TTL` — Ingest cache TTL (default: 1800 s).
- `HIREEX_USE_MOCK_LINKEDIN` — Use mock adapter instead of real (testing).
- `HIREEX_LINKEDIN_GRANDFATHERED` — LinkedIn default-on (default: false).
- `HIREEX_AUTO_PIPELINE` — Enable admin auto-cycle (default: false).
- `HIREEX_AGENT__RESEED_FROM_DB` — Coordinator DB re-seed (default: true).
- `OPENROUTER_API_KEY` — OpenRouter credentials.
- `RESEND_API_KEY` — Transactional email key (separate from auth GoTrue key).
- `POSTGRES_PASSWORD`, `POSTGRES_DB` — Postgres.
- `REDIS_MAXMEMORY` — Redis memory cap (default: 512 MB).

**Per-tenant settings** (`user_settings` table, JSON):
- `source_enabled` — dict[source_name, bool].
- `source_credentials` — ATS API keys.
- `billing.plus_pro_taster_quota` — Plus → Pro taster cap (MT-25).

## Performance notes

**Concurrency**: Asyncio semaphores per adapter (LinkedIn rate-limit bucket, scoring batch concurrency).

**Dedup**: Rapidfuzz token-set ratio on in-memory batch (O(n²) for n < 500).

**Scoring**: One score per 2–5 sec (OpenRouter latency) + wallet debit (1 ms atomic txn).

**Pgvector HNSW**: ~1 ms for 10k donors (similarity search).

**Redis**: Rate-limit checks + semantic cache (ingest) + RQ queue.

**Lock contention**: Per-user job_scores mutex (is_in_flight). Two users scoring same job no block.
