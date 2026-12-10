# Multi-Tenancy

HireEx is a single-database multi-tenant SaaS. There is one Postgres, one Redis, one
ingestion pipeline, one set of caches, and a per-user `(profile, scores, settings)`
slice on top. This doc covers what is shared, what is isolated, and where the
isolation guarantees come from.

## Shared vs isolated

Shared (one row, no `user_id`):

- `job_listings` — the canonical job posting; ingested once, used by everyone
- `companies_seed` — ATS slug catalog
- `app_settings` — global settings
- `maintenance_runs` — scheduler audit log

Isolated (every row carries `user_id`):

- `users` — the tenant identity row
- `user_settings` — per-user knobs (source toggles, model preference, BYOK keys)
- `profiles` and `profile_embeddings` — the candidate profile and its pgvector
  embedding
- `job_scores` — per-(user, job) score row, including `score_reused_from`
- `agent_signal_channels`, `agent_job_postings` — per-user agent state
- `score_reuse_audit` — per-user shadow-mode delta records
- `email_outbox` — per-user transactional email queue rows

The line between the two is the source-of-truth question: is this fact the same for
every user (job description, company slug), or does it vary per-user
(profile fit, model key, score)?

## Identity

`users.id` is a UUID primary key. Every isolated table foreign-keys against it.
JWT-bearer auth via GoTrue carries the `sub` claim that maps to `users.id`. Routes
read `current_user_id` via `api.deps.auth.require_current_user_id` and inject it
into every query.

## Cross-user query hygiene

Every isolated query must filter by `user_id`. The team's working rule:

- Always pass `user_id` into the helper, never query "for everyone" by accident.
- SQLAlchemy text bind parameters with UUID-typed columns must use a `UUID`-typed
  Python value (or an explicit `::uuid` cast) — `text("WHERE user_id = :uid")` with
  a string bind silently casts on Postgres but breaks under pgbouncer's prepared-
  statement mode (recurring P0 source — see commit `1df7b9d` for the sweep).

`api.deps.scope` carries helpers that take `user_id` and return per-user query
predicates so the call sites do not duplicate the filter.

## Limits

Limits are the same for every user. They are constants in `core/limits.py`:

| Limit | Value | Constant |
|---|---|---|
| Scoring jobs queued per user per day | 200 | `DAILY_SCORING_JOBS` |
| Manual triage refreshes per user per day | 24 | `DAILY_TRIAGE_REFRESHES` |
| `job_scores` retention | 180 days | `SCORE_RETENTION_DAYS` |

The score routes enforce the scoring limit with the FastAPI dependency
`api.deps.limits.consume_cap("score.rescore")`. It increments the user's daily
counter in Redis and, once the count passes the limit, answers 429 (Too Many
Requests) with a `Retry-After` header and `{"metric", "cap", "used"}` in the
body. The agent ingest fan-out reads the same counter and trims its batch to what
is left for the day. The triage refresh route keeps its own daily counter. If
Redis is unreachable, the counters fail open.

## Per-user model keys

BYOK (bring-your-own-key) is required for language-model calls made for a user:
the runtime client uses the user's own OpenRouter key (`user_settings`) and never
falls back to the operator's key. The user pays OpenRouter directly; HireEx does
not mint per-user sub-keys, hold a wallet or charge for model calls. See
`docs/model-keys.md`.

## Per-user signal channels

Agents (`docs/agent.md`) read `agent_signal_channels` rows scoped to one user. The
re-seed query is `WHERE user_id = :uid AND next_fire_at <= now() AND status !=
'quarantined'`. There is no global "agent runs for everyone" path — every tick
operates on exactly one user's channels.

## Caches

Redis keys are namespaced to avoid cross-user pollution:

- Rate-limit buckets: `rl:{user_id}:{route}`
- Daily counters: `hireex:cap:{user_id}:{yyyy-mm-dd}:{metric}` and
  `triage:refresh:{user_id}:{yyyy-mm-dd}`
- Tavily budget: `tav:{user_id}:{period}`
- Shared-fetch ingest: `ingest:fetch:{sha256(source|query|location|filters)}` — this
  is intentionally cross-user, so two users searching "remote staff engineer NYC"
  in the same 30-minute window share the upstream HTTP call

The shared-fetch cache is the only deliberate cross-user cache. It returns the same
raw `JobListing` rows (which are not user-scoped) and never returns scored or
filtered output — those derivations happen per-user, post-cache.

## Retention

`retention_sweep` (daily 03:00) deletes `job_scores` rows older than 180 days
(`core.limits.SCORE_RETENTION_DAYS`). The window is the same for every user. The
delete runs in batches ordered by `created_at`.

The shared `job_listings` table is not subject to per-user retention; it has its own
sweep based on `last_seen` to drop postings nobody has fetched in 30+ days.

## Impersonation

Admins can impersonate any user (MT-503 / MT-935). The impersonation cookie swaps
identity for the request chain, but the `admin_audit` row records the real actor
under `actor_user_id` so post-hoc accountability survives. `require_ultra_admin`
honours the real actor — an impersonated session does not get ultra-admin even when
the impersonated user has it.

Admin actions under impersonation write `admin_audit` entries with the real
actor identity, so a change made by an admin is visible as such in audit.

## Tenant deletion

`DELETE` on `users.id` cascades to every isolated table via FK constraints,
including the user's stored model key in `user_settings`. Shared rows (job listings, company slugs) survive — they were never owned by the
tenant.

## What stays out of multi-tenancy

The cron scheduler does not loop over users — every cron is global by design. Per-
user work happens inside the body, scoped to one user at a time. The
`retention_sweep` job, for example, runs once a day and applies the same windows
to every tenant's rows.

The agent coordinator runs one process per user (see `docs/agent.md`), but the
process boundary is in-memory only — there is no per-user database, container, or
Redis instance.

## Privacy and data scope

What leaves the tenant boundary:

- LLM payload (job description + profile snippet) goes to OpenRouter on the
  user's own key.
- Tavily search/crawl payload goes to Tavily.
- Transactional email goes to Resend.

What never leaves:

- The full profile JSON (only the snippet relevant to a given scoring call goes
  out; the rest stays in Postgres).
- The full job listing corpus — only the row being scored goes out.

See `docs/privacy-and-data.md` for the full payload-scope table.
