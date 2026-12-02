# HireEx Job Ingestion Pipeline

This document maps how jobs from external sources land in HireEx's `job_listings` table.

## Overview

The ingestion pipeline fetches jobs from four source adapter types, deduplicates them,
runs light LLM prefiltering to drop irrelevant rows, and persists canonical
`JobListing` records to the database. The wave orchestrator dispatches to multiple
sources concurrently (capped at 2 concurrent fetches) so one provider failure does
not block others.

## Source Adapters

Each adapter is registered at import time via `@register_source` decorator
(`core/sources/registry.py:29–60`). The registry is queried for enabled sources
before each ingest cycle (`core/sources/registry.py:83–97`).

### 1. LinkedIn (`core/sources/linkedin/`)

**Entry point**: `LinkedInAdapter` (`core/sources/linkedin/adapter.py:33–80`)

Delegates to existing LinkedIn client code. Pulls from the **guest-endpoint**
(`/jobs-guest/jobs/api/seeMoreJobPostings/search`) by default — no login required.
Credentials are optional; if provided, the legacy Voyager path (authenticated) is
available but off by default.

- **Rate limiting**: `core/sources/linkedin/rate_limiter.py` — enforces per-user
  request budgets.
- **Retry logic**: `core/sources/linkedin/retry_ladder.py` — exponential backoff
  with jitter.
- **Session guard**: `core/sources/linkedin/session_guard.py` — manages browser
  session lifecycle.

**Returns**: Async generator of `JobListing` rows via the existing `_Voyager`
client. Parser in `core/sources/linkedin/parser.py` extracts fields like role,
company, salary range, job function, and seniority level.

**Credentials**: Optional `linkedin_username`, `linkedin_password` from
`user_settings` table (MT-115; `flows/ingest.py:34` threads `user_id` for
per-tenant credential resolution).

### 2. JobSpy (`core/sources/jobspy/`)

**Entry point**: `IndeedAdapter`, `GlassdoorAdapter`, `GoogleJobsAdapter`,
`ZipRecruiterAdapter`, etc. (`core/sources/jobspy/adapter.py:95–180`)

Wraps the external `jobspy` library (scrapy-based). Each public job board
(Indeed, Glassdoor, Google Jobs, ZipRecruiter, Bayt, Naukri) is registered as
a separate `SourceAdapter` subclass so the `/settings` UI can toggle them
independently. All six delegate to `_JobSpyBase`, which calls `jobspy.scrape_jobs`
with the appropriate `site_name`.

- **Location mapping**: `_LOCATION_TO_COUNTRY` (`core/sources/jobspy/adapter.py:45–70`)
  maps HireEx location strings to JobSpy's whitelist. Unmapped locations fall
  back to "usa".
- **Normalization**: `core/sources/jobspy/normalize.py` flattens the pandas
  DataFrame returned by `jobspy` into HireEx `JobListing` rows.

**Requires**: Optional dependency — `pip install -e '.[jobspy]'`. If missing,
`initialize()` raises a loud `RuntimeError` with a hint.

**Returns**: Async list of `JobListing` rows.

### 3. ATS Direct (`core/sources/ats_direct/`)

**Entry point**: `GreenhouseAdapter`, `LeverAdapter`, `AshbyAdapter`,
`WorkableAdapter` (`core/sources/ats_direct/adapter.py:52–180`)

Reads a curated list of board slugs from `config/ats_companies.toml` (see
`companies.py`) plus a DB seed from the `companies_seed` table (MT-541). No auth
required — all slugs are public HTTP GET endpoints. Per-slug HTTP errors are
logged and skipped so one bad slug doesn't break the cycle.

- **Slug loading**: `load_companies_with_seed()` merges TOML overrides with DB
  rows. TOML wins on collision.
- **Per-slug delay**: 1 second base + random jitter (0.5s) to avoid rate-limit
  phase-locking.
- **Parsers**: One parser per ATS (`parse_greenhouse_job`, `parse_lever_job`,
  `parse_ashby_job`, `parse_workable_job`). Each extracts title, company,
  location, url, posting_date, description from the ATS's JSON shape.

**Returns**: Async list of `JobListing` rows.

### 4. Remote RSS (`core/sources/remote_rss/`)

**Entry point**: `RemoteOKAdapter`, `WeWorkRemotelyAdapter`
(`core/sources/remote_rss/adapter.py:40–130`)

Pulls from public RSS/JSON feeds. Both sources are remote-first; the adapters
hard-code `work_type = "remote"`.

- **RemoteOK**: JSON feed at `https://remoteok.com/remote-jobs.json` (with
  redirect handling for legacy paths).
- **We Work Remotely**: Five RSS feeds per category
  (`remote-programming-jobs`, `remote-devops-sysadmin-jobs`, etc.).

**Parsers**: `parse_remoteok_item()`, `parse_wwr_item()` extract fields from
each item.

**Returns**: Async list of `JobListing` rows.

## The Ingest Flow: `flows/ingest.py`

### High-Level Logic

1. Load the candidate profile for `user_id` (MT-04: per-user personalization).
2. Poll enabled sources (via `get_enabled_adapters()`; registry in
   `core/sources/registry.py:100–120`).
3. For each source, call `fetch_jobs_from_source()` with the user's search query,
   location, and limit. Shared-fetch caching (Redis, 30-min TTL) collides requests
   with identical source + query + location + filters.
4. Normalize each row: parse dates, extract keywords, compute dedup hash
   (`_dedup_hash` via SHA256 of normalized "title | company | location").
5. Upsert into `job_listings` table with dedup on `(source, external_id)`.
6. Mark ingest checkpoint (MT-256) so resumable state survives restarts.
7. Promote agent-posted jobs (if enabled; see `promote_agent_postings_to_ingest()`
   in `flows/agent_ingest.py`).
8. Return stats dict: `saved`, `filtered`, `failed`, `skipped`, etc.

### Key Functions

- `fetch_jobs_from_source()` (`flows/ingest.py:200–280`): Initializes an adapter,
  calls `adapter.search_jobs(query, location, limit)`, handles per-source errors
  gracefully, returns a list of raw job dicts.
- `normalize_job_listing()` (`flows/ingest.py:285–350`): Canonicalizes field
  types, dates (UTC-aware), and formats. Computes `dedup_hash` deterministically.
- `_save_jobs_to_db()` (`flows/ingest.py:450–520`): Batch inserts into
  `job_listings` table. `ON CONFLICT (source, external_id) DO NOTHING` reuses
  existing dedup logic.

### Deduplication Strategy

The `dedup_hash` column (`core/db/models.py:331–336`) stores `SHA256(NFKC-casefold
('title|company|location'))`. This is a content-based hash used for semantic
dedup (MT-119) — rows with the same hash are marked as duplicates via the
`duplicate_of` column. The primary key-based dedup uses `(source, external_id)`.

**Semantic dedup flow** (MT-119, migration `2026_04_22_0005`):
1. After upserting a new row, compare its `dedup_hash` against all existing rows.
2. If a match found (cosine similarity ≥ threshold on embeddings), set `duplicate_of`
   and `score_reused_from` to the source row.
3. Skip re-running the LLM scorer on the duplicate (MT-311).

## The Ingest Wave: `flows/ingest_wave.py`

**Purpose**: Dispatch to multiple sources concurrently so one source failure does
not block others.

**Design** (`flows/ingest_wave.py:1–80`):
- Enumerates enabled sources for the tenant.
- Creates a semaphore (cap = 2 concurrent source fetches).
- For each source, spawns an `_ingest_one()` coroutine that calls `ingest_jobs()`
  with the source name.
- Per-source exceptions are caught and converted to `failed=1` in the stats so
  `asyncio.gather()` never short-circuits the wave.
- Aggregates stats across sources; per-source breakdowns live on `per_source` dict
  for `/admin/monitoring`.

## Agent Ingest Bridge: `flows/agent_ingest.py`

**Purpose**: Promote rows from the `agent_job_postings` table into the main
`job_listings` table (ticket A-15).

**Design** (`flows/agent_ingest.py:1–50`):
- Source prefix: `agent_<source_channel>` (e.g., `agent_ats_greenhouse`).
- Dedup reuses existing `(source, external_id)` UNIQUE index.
- `promote_agent_postings_to_ingest()` returns a `PromotionReport` with counts:
  `inserted`, `duplicates_skipped`, `failed`.
- Kill switch: `[agent].enabled=false` returns `PromotionReport(0, 0, 0)` without
  touching the DB.
- ``promoted_ts`` is stamped on the agent row regardless of insertion outcome so
  a permanent cross-source duplicate never retries forever.

## LLM Prefiltering: `flows/prefilter.py`

**Purpose**: Apply a cheap LLM classification to drop irrelevant jobs into the
`filtered_jobs` table (separate from `job_listings`).

**Pipeline** (`flows/prefilter.py:1–100`):
1. Load unscored jobs from `job_listings` (where `prefilter_match_score IS NULL`).
2. Skip semantic-dup mirrors (where `duplicate_of IS NOT NULL`) to avoid double-billing.
3. For each job, call `LLMPrefilter.classify()` with the user's profile and job
   description.
4. If the LLM response is "irrelevant", move the row to `filtered_jobs` table and
   set `application_status = 'irrelevant'`.
5. Otherwise, stamp `prefilter_match_score` on the `job_listings` row and continue
   to the strong scorer.

**Prompt**: `prompts/filter_job.md` — instructs the LLM to classify based on the
user's profile, location preferences, and compensation expectations.

## The Scoring Flow: `flows/score.py`

Covered in `docs/scoring.md`.

## Rate Limiting & Resilience

### LinkedIn Rate Limiter

`core/sources/linkedin/rate_limiter.py`: Per-user request budgets. When exhausted,
the adapter sleeps until the budget resets.

### LinkedIn Retry Ladder

`core/sources/linkedin/retry_ladder.py`: Exponential backoff with jitter on
transient errors (429, 503). Permanent errors (401, 404) fail fast.

### Shared-Fetch Caching

`flows/ingest.py:75–100`: Two users requesting the same (source, query, location,
filters) tuple within 30 minutes share one upstream HTTP fetch. Redis key is
deterministic SHA256(source + query + location + limit + filters).

TTL is tunable via `HIREEX_INGEST_SHARED_FETCH_TTL` (seconds); default is 1800s
(30 min). Floor is 60s for tests/ops tuning.

## State Checkpointing: `core/checkpoint.py`

`IngestCheckpoint` (MT-256) tracks per-source resumable state across agent
restarts. Checkpoint data includes:
- Last fetch offset / cursor for paginated sources.
- Timestamp of last successful ingest.
- Failure count and last error message.

Checkpoints survive daemon restarts so ingest can pick up where it left off
without replaying the entire source history.

## Database Write Path

All four adapters return a list of raw job dicts. The ingest flow calls
`normalize_job_listing()` to canonicalize field types, then batches them into
`_save_jobs_to_db()` which:
1. Upsets into `job_listings` table on `(source, external_id)`.
2. Populates `JobListing` model fields (from `core/db/models.py:63–400`):
   - `role_title`, `company_title`, `location`, `salary_min`, `salary_max`,
     `salary_currency`, `posting_date`, `description`, `url`.
   - `source` (adapter name), `external_id` (source-native ID).
   - `search_query`, `search_location` (provenance).
   - `dedup_hash`, `semantic_sim`, `duplicate_of` (semantic dedup cross-links).
   - `first_seen`, `last_seen` (timestamps of first and most recent observation).

## Known Gaps & TODOs

1. **Semantic dedup index**: The migration `2026_04_22_0005` creates
   `duplicate_of` and `score_reused_from` columns, but the exact cosine-sim
   threshold for triggering dedup is not yet wired into `flows/ingest.py`. Operator
   action: review migration logic and finalize threshold config.
2. **Agent signal channels**: The agent ingest bridge wires `agent_job_postings`
   → `job_listings`. The upstream agent signal handling (`core/agents/`) feeds
   that table; operator should verify `[agent].enabled=true` in agent config if
   agent ingest is desired.
3. **Tavily integration**: `flows/ingest.py` imports `flows/agent_ingest.py` but
   does not directly invoke Tavily. The agent coordinator uses Tavily for signal
   sourcing; `core/tavily/` is present but the integration point is in
   `core/agents/dispatch.py`, not in the main ingest flow.
