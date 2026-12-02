# Operator Guide

Plain-English entry point for HireEx operators. If you have not opened the admin
console for a week and need to decide what to look at first — start here. The
system has three moving parts that matter to your wallet: paid users (revenue),
LLM calls and email/web research (costs), and a set of background jobs that keep
the data fresh (operations). Everything else is implementation detail.

## What brings money

HireEx earns from three product surfaces.

### Subscriptions: Plus and Pro

Plans are defined in `core/billing/plans.py:105` (`DEFAULT_PLANS`). Numbers below
are the in-code defaults; live values for each plan come from the
`pricing_config` table when admin overrides exist (see "Where things are
configured" → /admin/plans).

| Plan | Price (USD/mo) | Daily ranked jobs | Monthly LLM credit (USD) | Retention (days) |
| ---- | -------------- | ----------------- | ------------------------ | ---------------- |
| Free | 0              | 3                 | 0                        | 7                |
| Plus | 9              | 30                | 5                        | 30               |
| Pro  | 29             | unlimited         | 25                       | 180              |

`monthly_credit_cents` is the LLM budget you pre-pay on behalf of the user.
It rolls over up to 3× the grant (`monthly_credit_rollover_cap_cents`,
`core/billing/plans.py:96`); Free has no credit and no rollover.

Margin per Plus user ≈ $9 − $5 credit − processor fee − infra share.
Pro ≈ $29 − $25 − same costs. Margins are slim per user — the model relies on
most users not exhausting credit and Pro users buying top-ups.

### Top-ups (one-shot wallet credits)

Plus and Pro can buy additional wallet credit at fixed amounts. Variants live
in the payment-processor catalog (Lemon Squeezy variants today; provider-
agnostic per MT-947 — see "Webhooks"). Top-ups are pure margin minus processor
fees.

### Nerd Pack (add-on)

Optional add-on for the technical-leaning audience. Unlocks read-only
engineering surfaces (raw scoring breakdown, ingest debug, model-call audit)
without exposing operator controls. Pricing lives in `pricing_config`; it is a
sub-flag, not a fourth plan tier.

## What costs money

HireEx pays four upstream providers. Watch them in this order.

### OpenRouter — the LLM bill

Every paid scoring call goes through OpenRouter. The pricing catalog at
`core/billing/pricing.py:55` (`CATALOG`) carries a default 5x markup over rack
rate (`DEFAULT_MARKUP = 5.0`, `core/billing/pricing.py:25`). Free models charge
zero. The markup floor is enforced at boot via
`assert_charged_meets_markup_floor()` and pinned in
`tests/unit/test_pricing_drift.py`.

Cost runaway is detected by the daily cost-canary at
`core/maintenance/cost_canary.py`. It compares the 7-day window of
`sum(cost_cents_actual) - sum(cost_cents_charged)` and fires when:

- a single day exceeds `cost_canary_threshold_cents` (default 100 = ~$1)
- the 7-day cumulative exceeds `cost_canary_cumulative_threshold_cents`
  (default 500 = ~$5)

When the canary fires you get a CRITICAL log line, an `admin_audit` row of kind
`cost_runaway_klaxon`, and a Resend email to the operator alias. The standard
recovery is documented at `dev/runbooks/cost-runaway-incident.md`.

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

Used by the agent for web search and crawling. Per-user budget tracked in Redis.
See `docs/tavily.md` for integration detail.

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

Maintenance jobs are defined in `core/maintenance/scheduler.py:77`
(`_job_specs()`). All run inside the `api-worker` container under a Postgres
advisory lock so multiple worker replicas never double-fire. Full schedule:

| Job                   | Cadence              | What it does                                |
| --------------------- | -------------------- | ------------------------------------------- |
| email_outbox          | every 1 min          | Drain `email_outbox` to Resend              |
| scheduler_heartbeat   | every 1 min          | Liveness ping into `maintenance_runs`       |
| health_snapshot       | every 5 min          | Snapshot probes into the dashboard table    |
| alert_dispatcher      | every 5 min          | Push admin alerts surfaced in the last tick |
| score_lock_sweep      | every 5 min          | Release stale `job_scores.is_in_flight`     |
| monthly_credit_refill | hourly :05           | Top up users whose billing-cycle hit        |
| cap_recycler          | hourly :15           | Reset Redis daily caps after midnight       |
| verify_jobs_sweep     | every 6 h at :05     | HEAD/GET probe job URLs for liveness        |
| billing_reconcile     | daily 02:00 UTC      | Reconcile processor active-subs vs DB       |
| retention_sweep       | daily 03:00 UTC      | Delete data older than the user's plan      |
| techmap_resync        | weekly Sun 03:00 UTC | Re-pull the `companies_seed` source         |
| authorising_sweep     | daily 03:45 UTC      | Move stuck "authorising" rows to terminal   |
| cost_canary           | daily 04:30 UTC      | Detect cost runaway (klaxon)                |
| refresh_free_pool     | daily 05:00 UTC      | Re-rank top free OpenRouter models          |
| free_pool_worker      | every 3 h ± jitter   | Probe free OR models, write Redis pool      |

Free-pool worker (MT-941) at `core/maintenance/free_pool_worker.py:310`
(`register_free_pool_job`) runs every 3 h with 10-min jitter; pulls top-15 free
models from OpenRouter, probes each against three reference prompts, writes the
qualifying top-5 to Redis under `free_model_pool:v2`. Runtime helpers fall back
to a hardcoded chain at `core/llm/free_pool/runtime.py:44` (`_HARDCODED_CHAIN`)
if the key is missing.

The cron table is the single source of truth — if a job is not in
`_job_specs()`, it does not run. Confirm a job actually fired in the
/admin/maintenance panel, which reads from the `maintenance_runs` table.

## Where things are configured

Five admin tabs cover almost everything you need to touch.

### /admin/plans — Plans and Pricing

Reads/writes the `pricing_config` table. One row per plan slug overrides the
defaults in `DEFAULT_PLANS`. The route invalidates the in-process plan cache
(`invalidate_plan_cache()` at `core/billing/plans.py:258`) on a successful
write so changes are visible on the next request — no redeploy needed.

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

### /admin/pricing — Margin Calculator

Surface for the catalog markup floor enforced at `core/billing/pricing.py`.
Default is 5.0× of OpenRouter rack rate, rounded UP to the next whole cent.
Sliding the floor re-renders per-model charged price; the runtime invariant
`assert_charged_meets_markup_floor()` blocks the save if any model would charge
below the floor.

### /admin/users — Users and wallets

Search, impersonate, and run wallet ops. Impersonation swaps identity for the
request chain (MT-503/MT-935) — the real actor is preserved in `admin_audit`.
Wallet ops include manual top-ups, refunds (atomic credit-back in the same
transaction), and one-shot credit grants.

## When something breaks

Four alert shapes cover ~80% of real production noise.

### Free-pool worker quiet

Symptom: `free_pool_worker` row stops appearing in `maintenance_runs`, or every
free-tier user's scoring fails with "no free model available". Fix: confirm the
worker container is up; if yes, check the OpenRouter management key has not
rotated (see below); if both fine, restart the worker so
`register_free_pool_job()` re-runs.

### Cost canary fired

Symptom: `cost_runaway_klaxon` admin_audit row plus an operator-alias email.
Fix: open `dev/runbooks/cost-runaway-incident.md`. The standard recipe is to
identify the user generating unfunded calls (usually a stuck reconciliation
between OpenRouter rack price and the `pricing_config` row), suspend further
billing for that user, and patch the catalog row.

### Deploy stuck on alembic 2-heads

Symptom: deploy fails at the migration step with "multiple heads detected".
Fix: create a `revision --merge head1 head2` file with no operations and ship
it as the merge node. Recent example: `core/db/migrations/versions/2026_05_01_*`
for the outbox / model-version split.

### OpenRouter management key rotated

Symptom: every BYOK / sub-key call fails with 401. Fix: rotate the
`HIREEX_LLM__OPENROUTER_MANAGEMENT_KEY` env var (and matching `app_settings`
override if any), redeploy `api` + `worker` containers, and run the
re-provisioning sweep so user sub-keys are recreated under the new master.

## Architecture overview

End-to-end path for a single paid scoring request: request → score → wallet →
audit. Reading order matches code execution.

```
HTTP POST /api/score
   |
   v
flows/score.py:867  score_jobs(user_id=...)
   |  per-user gating, profile resolve, model pin
   v
core/billing/wallet.py:356  quote_call(model, user_id)  -> ChargedQuote
   |  validates plan tier + markup floor + balance
   v
core/llm/openrouter.py    OpenRouter HTTP call
   |  free-pool fallback at core/llm/free_pool/runtime.py:219
   v
core/billing/wallet.py:538  consume_call(...)
   |  atomic: decrement (monthly_credit -> wallet_balance),
   |  INSERT model_calls, INSERT wallet_ledger, INSERT job_scores
   v
core/admin/audit.py:94  admin_audit row (impersonation actor, wallet delta)
```

Key invariants:

- `pg_try_advisory_xact_lock` on `wallet:{user_id}` serialises concurrent
  consume_call coroutines per user (`core/billing/wallet.py:188`).
- The score flow short-circuits for admin personas at
  `flows/score.py:903` so admin profiles never burn paid LLM cycles.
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
| OpenRouter master    | `HIREEX_LLM__OPENROUTER_MANAGEMENT_KEY`  | /admin/settings            |
| Resend transactional | `RESEND_API_KEY`                         | /admin/settings            |
| Resend SMTP          | `RESEND_SMTP_PASS_HIREEX`                | env-only                   |
| Tavily               | `HIREEX_TAVILY__API_KEY`                 | /admin/settings            |
| LemonSqueezy API     | `HIREEX_BILLING__API_KEY`                | /admin/webhooks → adapter  |
| LS webhook secret    | `HIREEX_BILLING__WEBHOOK_SECRET`         | /admin/webhooks → adapter  |
| Cost-canary daily    | `HIREEX_BILLING__COST_CANARY_THRESHOLD_CENTS` | /admin/settings       |
| Cost-canary cumul.   | `HIREEX_BILLING__COST_CANARY_CUMULATIVE_THRESHOLD_CENTS` | /admin/settings |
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
- `wallet-and-billing.md` — wallet primitives, plans, processors
- `agent.md` — long-lived background agents, signal channels
- `multi-tenancy.md` — per-user isolation guarantees
- `privacy-and-data.md` — what stays in-tenant, what leaves
- `tavily.md` — Tavily integration

If something here disagrees with code, the code is the source of truth and this
doc needs an update.
