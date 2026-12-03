# HireEx Job Ingestion Pipeline

This document maps how jobs from external sources land in HireEx's `job_listings` table.

## Overview

The ingestion pipeline fetches jobs from two families of source adapters (ATS
board APIs and remote-job feeds), deduplicates them,
runs light LLM prefiltering to drop irrelevant rows, and persists canonical
`JobListing` records to the database. The wave orchestrator dispatches to multiple
sources concurrently (capped at 2 concurrent fetches) so one provider failure does
not block others.

## Source Adapters

Each adapter is registered at import time via `@register_source` decorator
(`core/sources/registry.py:29–60`). The registry is queried for enabled sources
before each ingest cycle (`core/sources/registry.py:83–97`).

### Sources in this build

Job sources:

- Greenhouse (public board API)
- Lever (public postings API)
- Ashby (public posting API)
- Remote OK (public JSON API)

Agent signals:

- Hacker News "Who is hiring" through the Algolia API
- TechCrunch RSS

Tavily web search runs only with the user's own Tavily key, entered in
settings; there is no installation-wide key.

Only official, unauthenticated endpoints are used: the board APIs and the
published JSON / RSS feeds listed above. No adapter scrapes pages, logs in to
a third-party account, drives a browser, or works around bot protection.
Every request carries the honest User-Agent `HireEx/<version>`; set
`HIREEX_HTTP__CONTACT` (a URL or an email address, empty by default) to append
`(+<contact>)` so upstream operators can reach whoever runs the instance
(`core/utils/user_agent.py`).

### Refusals

A 403 or 429 answer marks the source unavailable for the rest of the run
(`core.sources.base.SourceUnavailable`). The adapter stops, the ingest retry
layer does not retry it, the remaining queries for that source are skipped,
and the log says so (`ingest.source_unavailable`). Nothing is retried through
another address, User-Agent or key.

A robots.txt refusal counts the same (`core.sources.robots`). Before each
request a source reads the host's `robots.txt` with the honest
`HireEx/<version>` User-Agent (cached per origin). A rule that disallows the
endpoint path for `HireEx` makes the source unavailable for the run. When
robots.txt cannot be read, the choice is conservative:

| robots.txt answer | Result | Cached for |
|---|---|---|
| 2xx | rules applied | 24 h |
| 404, 410, other 4xx | no rules, allowed | 24 h |
| 401, 403, 429 | unavailable | 1 h |
| 5xx, timeout, network or parse error | unavailable | 10 min |

The agent's signal fetchers (HN Algolia, TechCrunch RSS) apply the same
check and skip the tick.

### Company slugs

ATS slugs come only from the user's own `config/ats_companies.toml` and the
shipped seed list (`companies_seed`). No code enumerates a provider's boards.
`POST /settings/generate/ats_companies` can draft a slug list with the user's
model; the draft is only shown and is not fetched until the user saves it
with `POST /settings/commit/ats_companies`.

### Attribution

Every job the API returns carries `source_name` (the provider name as text),
`original_url` (the posting at its source) and, for Remote OK, an
`attribution` hint `{"name": "Remote OK", "url": <posting URL>, "nofollow":
false}` so a UI links back with a followed link. If Remote OK's robots rules
ever bar AI input, the field-filling feature must skip Remote OK postings.

### 1. ATS Direct (`core/sources/ats_direct/`)

**Entry point**: `GreenhouseAdapter`, `LeverAdapter`, `AshbyAdapter`
(`core/sources/ats_direct/adapter.py`)

Reads a curated list of board slugs from `config/ats_companies.toml` (see
`companies.py`) plus a DB seed from the `companies_seed` table (MT-541). No auth
required — all slugs are public HTTP GET endpoints. Per-slug HTTP errors are
logged and skipped so one bad slug doesn't break the cycle; a 403 or 429 stops
the source for the run (see Refusals).

- **Slug loading**: `load_companies_with_seed()` merges TOML overrides with DB
  rows. TOML wins on collision.
- **Per-slug delay**: 1 second base + random jitter (0.5s) to avoid rate-limit
  phase-locking.
- **Parsers**: One parser per ATS (`parse_greenhouse_job`, `parse_lever_job`,
  `parse_ashby_job`). Each extracts title, company,
  location, url, posting_date, description from the ATS's JSON shape.

**Returns**: Async list of `JobListing` rows.

### 2. Remote feeds (`core/sources/remote_rss/`)

**Entry point**: `RemoteOKAdapter` (`core/sources/remote_rss/adapter.py`)

Pulls from the public Remote OK JSON feed. The source is remote-first; the
adapter hard-codes `work_type = "remote"`.

- **Remote OK**: public JSON API at `https://remoteok.com/remote-jobs.json` (with
  redirect handling for legacy paths). Remote OK's API terms require crediting
  Remote OK as the source and linking back to it. The adapter labels the source
  "Remote OK" in the source catalog and stores each job's own remoteok.com page
  (the API's `url` field) as `job_posting_url`, so every listing links back to
  Remote OK. Keep both if you change how jobs are displayed.
**Parser**: `parse_remoteok_item()` extracts fields from each item.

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

### Per-host politeness

ATS-direct adapters sleep 1 s (±0.5 s jitter) between board slugs, and every
source fetch goes through the shared-fetch cache below, so identical slices are
fetched once per TTL window across tenants.

### Shared-Fetch Caching

`flows/ingest.py:75–100`: Two users requesting the same (source, query, location,
filters) tuple within 30 minutes share one upstream HTTP fetch. Redis key is
deterministic SHA256(source + query + location + limit + filters).

TTL is tunable via `HIREEX_INGEST_SHARED_FETCH_TTL` (seconds); default is 1800s
(30 min). Floor is 60s for tests/ops tuning.

## State Checkpointing: `core/checkpoint.py`

`IngestCheckpoint` (MT-256) tracks per-source resumable state across agent
restarts. Checkpoint data includes:
- The (query, location, filters) combinations already completed this cycle.
- Timestamp of last successful ingest.
- Failure count and last error message.

Checkpoints survive daemon restarts so ingest can pick up where it left off
without replaying the entire source history.

## Database Write Path

Every adapter returns a list of raw job dicts. The ingest flow calls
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
