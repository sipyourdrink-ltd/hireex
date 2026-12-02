# Multi-Tenancy

HireEx is a single-database multi-tenant SaaS. There is one Postgres, one Redis, one
ingestion pipeline, one set of caches, and a per-user `(profile, scores, wallet)`
slice on top. This doc covers what is shared, what is isolated, and where the
isolation guarantees come from.

## Shared vs isolated

Shared (one row, no `user_id`):

- `job_listings` — the canonical job posting; ingested once, used by everyone
- `companies_seed` — ATS slug catalog
- `pricing_config`, `payment_processors`, `payment_processor_products` — config
- `app_settings` — global settings
- `maintenance_runs` — scheduler audit log

Isolated (every row carries `user_id`):

- `users` — the tenant identity row
- `user_settings` — per-user knobs (source toggles, model preference, BYOK keys)
- `profiles` and `profile_embeddings` — the candidate profile and its pgvector
  embedding
- `job_scores` — per-(user, job) score row, including `score_reused_from`
- `model_calls` — per-call audit (one row per LLM call this user issued)
- `wallet_ledger` — per-user wallet mutations
- `agent_signal_channels`, `agent_job_postings` — per-user agent state
- `score_reuse_audit` — per-user shadow-mode delta records
- `email_outbox` — per-user transactional email queue rows

The line between the two is the source-of-truth question: is this fact the same for
every user (job description, company slug, plan price), or does it vary per-user
(profile fit, wallet balance, score)?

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

## Plan tier checks

`core.billing.plans.at_least(actual, required)` is the rank comparator. Routes that
gate on plan tier use `api.deps.plans.require_plan(Plan.PLUS)` as a FastAPI
dependency. The dependency reads `users.plan` and raises 402 (Payment Required) on
mismatch.

Plan tier and wallet balance are checked independently. A Pro user with an empty
wallet still has Pro tier access on free models; only paid models trip the wallet
check.

## Per-user OpenRouter sub-keys

`core/billing/openrouter_keys.py` provisions one OpenRouter sub-key per user
(label `hireex-u-{uid_hex}`). The user's calls go through that sub-key so OpenRouter
itself enforces per-user spend limits as a defence-in-depth on top of the wallet
debit. Sub-keys are revoked on user deletion.

BYOK (bring-your-own-key) is required for language-model calls made for a user:
the runtime client uses the user's own OpenRouter key and never falls back to the
operator's key. Wallet debit is zero on BYOK calls — the user is paying OpenRouter
directly.

## Per-user signal channels

Agents (`docs/agent.md`) read `agent_signal_channels` rows scoped to one user. The
re-seed query is `WHERE user_id = :uid AND next_fire_at <= now() AND status !=
'quarantined'`. There is no global "agent runs for everyone" path — every tick
operates on exactly one user's channels.

## Caches

Redis keys are namespaced to avoid cross-user pollution:

- Rate-limit buckets: `rl:{user_id}:{route}`
- Wallet caps: `cap:{user_id}:{cap_name}`
- Tavily budget: `tav:{user_id}:{period}`
- Shared-fetch ingest: `ingest:fetch:{sha256(source|query|location|filters)}` — this
  is intentionally cross-user, so two users searching "remote staff engineer NYC"
  in the same 30-minute window share the upstream HTTP call

The shared-fetch cache is the only deliberate cross-user cache. It returns the same
raw `JobListing` rows (which are not user-scoped) and never returns scored or
filtered output — those derivations happen per-user, post-cache.

## Retention

`retention_sweep` (daily 03:00) deletes rows older than the user's plan
`retention_days` (Free 7, Plus 30, Pro 180). The sweep is per-user — a single
DELETE per tenant scoped by `user_id` and `created_at`.

The shared `job_listings` table is not subject to per-user retention; it has its own
sweep based on `last_seen` to drop postings nobody has fetched in 30+ days.

## Impersonation

Admins can impersonate any user (MT-503 / MT-935). The impersonation cookie swaps
identity for the request chain, but the `admin_audit` row records the real actor
under `actor_user_id` so post-hoc accountability survives. `require_ultra_admin`
honours the real actor — an impersonated session does not get ultra-admin even when
the impersonated user has it.

Wallet ops under impersonation use the impersonated user's wallet but write
`admin_audit` entries with the real actor identity, so a refund issued by an
admin is visible as such in audit.

## Tenant deletion

`DELETE` on `users.id` cascades to every isolated table via FK constraints. The
OpenRouter sub-key for that user is revoked separately by the deletion handler.
Shared rows (job listings, company slugs) survive — they were never owned by the
tenant.

## What stays out of multi-tenancy

The cron scheduler does not loop over users — every cron is global by design. Per-
user work happens inside the body, scoped to one user at a time. The
`monthly_credit_refill` job, for example, runs hourly but iterates the set of users
whose billing-cycle anniversary fell in the last hour.

The agent coordinator runs one process per user (see `docs/agent.md`), but the
process boundary is in-memory only — there is no per-user database, container, or
Redis instance.

## Privacy and data scope

What leaves the tenant boundary:

- LLM payload (job description + profile snippet) goes to OpenRouter.
- Tavily search/crawl payload goes to Tavily.
- Transactional email goes to Resend.
- Payment metadata goes to the active payment processor (Lemon Squeezy or its
  successor under MT-947).

What never leaves:

- The full profile JSON (only the snippet relevant to a given scoring call goes
  out; the rest stays in Postgres).
- The wallet ledger.
- The `model_calls` audit table.
- The full job listing corpus — only the row being scored goes out.

See `docs/privacy-and-data.md` for the full payload-scope table.
