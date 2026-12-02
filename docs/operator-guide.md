# Operator Guide

Plain-English entry point for HireEx operators. If you have not opened the admin
console for a week and need to decide what to look at first — start here. The
system has three moving parts that matter: optional paid plans (revenue), email
and web research (operator costs), and a set of background jobs that keep the
data fresh (operations). Language-model calls are not an operator cost: every
call made for a user runs on that user's own model-provider key. Everything else
is implementation detail.

## What brings money

Paid plans are optional. With the default `HIREEX_BILLING__PROVIDER=none`
billing is off and every user is on the plan the operator assigns. HireEx never
resells model access: there is no prepaid wallet, no top-up and no per-call
charge.

### Subscriptions: Plus and Pro

Plans are defined in `core/billing/plans.py` (`DEFAULT_PLANS`). Numbers below
are the in-code defaults; live values for each plan come from the
`pricing_config` table when admin overrides exist (see "Where things are
configured" → /admin/plans).

| Plan | Price (USD/mo) | Daily ranked jobs | Retention (days) |
| ---- | -------------- | ----------------- | ---------------- |
| Free | 0              | 3                 | 7                |
| Plus | operator-set   | 30                | 30               |
| Pro  | operator-set   | unlimited         | 180              |

Plans differ in daily caps, retention and features (the Pro agent). They do not
include model credit: users pay their model provider directly through their own
key.

### Nerd Pack (add-on)

Optional add-on for the technical-leaning audience. Unlocks read-only
engineering surfaces (raw scoring breakdown, ingest debug, scoring audit)
without exposing operator controls. Pricing lives in `pricing_config`; it is a
sub-flag, not a fourth plan tier.

## What costs money

HireEx pays up to three upstream providers. Watch them in this order.

### Model provider — paid by each user

Every language-model call made for a user runs on the OpenRouter key that user
stored in Settings, and OpenRouter bills that user. There is no operator-key
fallback: without a key the feature answers 400 with
`{"detail": {"kind": "llm_key_missing", ...}}` and asks the user to add one.
Only operator-run commands without a user (CLI, evaluation tooling) use
`OPENROUTER_API_KEY`, and that key may stay empty in a multi-user deployment.

### Resend — transactional email

Magic-link login emails go through GoTrue's own SMTP setup; product emails
(daily shortlist, billing receipts, alerts) go through Resend via
`core/admin/email_client.py` and the `email_outbox` table drained every minute
by the `email_outbox` cron. Resend free tier is 100 sends/day — that is the
per-minute drain's reason for existing.

Two pipelines, separate keys: GoTrue magic-link uses one Resend key; the
transactional outbox uses another. If logins arrive but transactional mail does
not, check that `RESEND_API_KEY` matches `RESEND_SMTP_PASS_HIREEX`.

### Tavily — web research add-on

Used by the agent for web search and crawling. Runs only on the Tavily key
each user stores in their own settings; there is no installation-wide key, and
without a user key the feature is off. Per-user and global daily call caps are
held in Redis. See `docs/tavily.md` for detail.

### Payment-processor fees

Lemon Squeezy was the original processor. Per MT-947 the billing layer is
provider-agnostic — adapter contract at `core/billing/processors/base.py`,
registry at `core/billing/processors/registry.py:58` (`REGISTRY`). LemonSqueezy
fees are roughly 5% + 50¢ per transaction. Switch processors via
/admin/webhooks. The migration at
`core/db/migrations/versions/2026_05_01_0002_payment_processors.py` seeded a
LemonSqueezy row from existing env vars so prod never had a zero-processor
moment.

## What runs when

Maintenance jobs are defined in `core/maintenance/scheduler.py`
(`_job_specs()`). All run inside the `api-worker` container under a Postgres
advisory lock so multiple worker replicas never double-fire. Full schedule:

| Job                   | Cadence              | What it does                                |
| --------------------- | -------------------- | ------------------------------------------- |
| email_outbox          | every 1 min          | Drain `email_outbox` to Resend              |
| scheduler_heartbeat   | every 1 min          | Liveness ping into `maintenance_runs`       |
| health_snapshot       | every 5 min          | Snapshot probes into the dashboard table    |
| alert_dispatcher      | every 5 min          | Push admin alerts surfaced in the last tick |
| score_lock_sweep      | every 5 min          | Release stale `job_scores.is_in_flight`     |
| cap_recycler          | hourly :15           | Reset Redis daily caps after midnight       |
| verify_jobs_sweep     | every 6 h at :05     | HEAD/GET probe job URLs for liveness        |
| billing_reconcile     | daily 02:00 UTC      | Reconcile processor active-subs vs DB       |
| retention_sweep       | daily 03:00 UTC      | Delete data older than the user's plan      |
| techmap_resync        | weekly Sun 03:00 UTC | Re-pull the `companies_seed` source         |

The cron table is the single source of truth — if a job is not in
`_job_specs()`, it does not run. Confirm a job actually fired in the
/admin/maintenance panel, which reads from the `maintenance_runs` table.

## Where things are configured

Four admin tabs cover almost everything you need to touch.

### /admin/plans and /admin/pricing — Plan limits

Read/write the `pricing_config` table: price and daily limits per plan slug,
overriding the defaults in `DEFAULT_PLANS`. The routes invalidate the
in-process plan cache (`invalidate_plan_cache()` in `core/billing/plans.py`)
on a successful write so changes are visible on the next request — no redeploy
needed.

### /admin/webhooks — Payment processors

Reads/writes `payment_processors` and `payment_processor_products`. CRUD lives
in the admin billing API (MT-947 phase 3). Flip the active processor via
`POST /admin/billing/processors/{slug}/activate`, which runs an atomic UPDATE so
exactly one row carries `is_active = TRUE`. Use the parallel health probe to
confirm before flipping.

### /admin/settings — App settings

Reads/writes `app_settings`. One row per key; no migration needed for new
flags. Sensitive keys (API tokens, processor secrets) are stored encrypted at
rest. Most env-driven config has an `app_settings` override; the override wins.

### /admin/users — Users

Search, change plans, revoke sessions, soft-delete and impersonate.
Impersonation swaps identity for the request chain (MT-503/MT-935) — the real
actor is preserved in `admin_audit`.

## When something breaks

Three alert shapes cover most real production noise.

### Users report "add your API key"

Symptom: scoring, résumé import or the wizard answers 400 with
`llm_key_missing`. This is expected for a user who has not stored an OpenRouter
key: the user adds one in Settings. A key that OpenRouter rejects shows up as a
failed call in the user's own runs, not as an operator alert.

### Deploy stuck on alembic 2-heads

Symptom: deploy fails at the migration step with "multiple heads detected".
Fix: create a `revision --merge head1 head2` file with no operations and ship
it as the merge node. Recent example: `core/db/migrations/versions/2026_05_01_*`
for the outbox / model-version split.

### Scoring stalls for one user

Symptom: a user's queue stops moving. Check the user still has a model key on
file (a removed key raises `llm_key_missing` within 30 s) and that
`score_lock_sweep` is releasing stale `job_scores.is_in_flight` claims.

## Architecture overview

End-to-end path for a single scoring request: request → key check → score →
persist. Reading order matches code execution.

```
HTTP POST /score/run
   |  require_user_llm_key: 400 llm_key_missing without a user key
   v
flows/score.py  score_jobs(user_id=...)
   |  per-user gating, profile resolve
   v
core/llm/backends/openrouter.py  OpenRouter HTTP call on the user's key
   v
core/scoring/per_user.py  score_and_persist(...)
   |  donor-reuse short-circuit, INSERT/UPDATE job_scores
   |  (model_used + token counts recorded; nothing is charged)
   v
core/admin/audit.py  admin_audit row for admin actions (impersonation actor)
```

Key invariants:

- A backend built for a user only ever uses that user's key; the operator
  key is reserved for runs without a user (`core/llm/backends/openrouter.py`).
- The score flow short-circuits for admin personas in `flows/score.py`
  (admins are control personas, not tenants).
- Per-user agents (Pro tier) tick via `core/agents/coordinator.py:432`
  (`run_one_tick`). Each tick respects a `TickBudget` (wall-time, tokens, HTTP
  calls) and emits a `TickReport` for the /admin/agent-monitor surface.
- Ingest is fan-out across the adapters registered via
  `core/sources/registry.py`: `ats_direct/` (Greenhouse, Lever, Ashby,
  Workable) and `remote_rss/` (Remote OK, We Work Remotely). The pipeline runs
  through `flows/ingest.py` (`ingest_jobs`)
  which hands off to `flows/prefilter.py` for the LLM-drop stage before scoring.

## Where to find keys

Every secret has a precedence chain: env var → `app_settings` row → in-code
default. For sensitive credentials the `app_settings` override wins.

| Concern              | Env var                                  | UI override                |
| -------------------- | ---------------------------------------- | -------------------------- |
| OpenRouter (CLI only)| `OPENROUTER_API_KEY`                     | env-only; users bring keys |
| Resend transactional | `RESEND_API_KEY`                         | /admin/settings            |
| Resend SMTP          | `RESEND_SMTP_PASS_HIREEX`                | env-only                   |
| Tavily               | none (no installation-wide key)          | each user's /settings      |
| LemonSqueezy API     | `HIREEX_BILLING__API_KEY`                | /admin/webhooks → adapter  |
| LS webhook secret    | `HIREEX_BILLING__WEBHOOK_SECRET`         | /admin/webhooks → adapter  |
| Agent loop kill      | `HIREEX_AGENT__RESEED_FROM_DB`           | env-only (rollback flag)   |

The full schema is at `core/config.py`. New processors land their own env keys
under `HIREEX_BILLING__<PROCESSOR>__*` and surface in the /admin/webhooks form
once the migration seeds the `payment_processors` row.

## Where the engineer-grade docs live

When you need more than this overview, walk down the sidebar:

- `index.md` — what HireEx is + the high-level loop
- `getting-started.md` — install, bootstrap a tenant, configure ingest
- `architecture.md` — full component reference and data flow
- `configuration.md` — every env var and settings key
- `ingestion.md` — four-adapter pipeline and dedup
- `scoring.md` — per-user scoring engine and reuse short-circuit
- `jobs-and-schedules.md` — cron table + per-job detail
- `billing.md` — bring-your-own model key, optional subscription plans
- `agent.md` — long-lived background agents, signal channels
- `multi-tenancy.md` — per-user isolation guarantees
- `privacy-and-data.md` — what stays in-tenant, what leaves
- `tavily.md` — Tavily integration

If something here disagrees with code, the code is the source of truth and this
doc needs an update.
