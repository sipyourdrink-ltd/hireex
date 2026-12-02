# Scoring

This document describes how a `JobListing` row becomes a per-user `job_scores` row —
the LLM call that produces the fit score, the wallet plumbing that pays for it, and
the donor-reuse short-circuit that lets Pro users skip the call when an
embedding-similar peer already paid.

## High-level pipeline

```
JobListing (post-prefilter)
        │
        ▼
   per-user gate ── already scored? ─► skip
        │
        ▼
   donor lookup ── nearest neighbour found? ─► copy score, audit reuse
        │
        ▼ (no donor)
   wallet quote ── insufficient funds? ─► reject
        │
        ▼
   LLM scorer ── prompts/score_job.md
        │
        ▼
   wallet consume + persist job_scores row
```

The orchestrator entry point is `flows.score.run_scoring_for_user()`; it loops over
unscored jobs for a user and calls
`core.scoring.with_quote.score_and_persist_with_wallet()` per row.

## Per-user uniqueness

`job_scores` is keyed on `(user_id, job_listing_id)` — every user gets their own
score row even when the underlying `JobListing` is shared. This is the point where
HireEx's multi-tenant model surfaces: ingestion is shared, scoring is per-user.

`core/scoring/per_user.py` carries the selection helper — it returns `(user_id,
job_listing_id)` tuples that have a `JobListing` row but no `job_scores` row, with
plan-aware caps applied (`runs_per_day`, `ranked_jobs_per_day` from the plan entry).

## In-flight claim

To avoid two replicas scoring the same `(user, job)` pair, the selection path takes a
short-lived `is_in_flight` claim on the `job_scores` row. The `score_lock_sweep` cron
(`core/maintenance/score_locks.py`, every 5 min) releases claims older than 15 min so
a crashed worker does not park a row indefinitely.

## Donor reuse (Pro short-circuit)

`core/scoring/reuse.py` implements the donor lookup. Each user has a profile
embedding stored in `pgvector`. When a Pro user lands on an unscored job, the lookup
runs a cosine-similarity nearest-neighbour query against users whose `job_scores`
row for the same `JobListing` already exists. Above a configurable similarity
threshold, the existing score is copied to a new `job_scores` row for the requesting
user, with `score_reused_from = donor_user_id` and `reuse_similarity = cosine_value`.

Plus users get the same lookup but in shadow mode: the LLM call still runs, the
donor score is recorded for delta audit (`score_reuse_audit` table), and the live
score wins. This is the data-collection path for tuning the threshold.

Free users skip donor reuse entirely.

## Wallet path

`score_and_persist_with_wallet()` calls
`core.billing.wallet.quote_call()` before the LLM, then `consume_call()` after. See
`docs/wallet-and-billing.md` for the wallet contract; the short version is:

1. `quote_call` reserves a tentative `model_calls` row, checks plan tier, and
   raises on insufficient funds or tier mismatch.
2. The LLM call runs.
3. On success, `consume_call` finalises the row, debits the user's wallet, and
   appends a `wallet_ledger` SPEND entry — all under `pg_advisory_xact_lock` and
   `FOR UPDATE` on the wallet balance row.
4. On LLM failure the caller invokes `refund_call` explicitly (no auto-refund).

Free models (`charged_cents_per_call = 0`) skip the debit but still write a
`model_calls` row for audit. The free-tier scoring path uses the dynamic free-pool
chain (`core.llm.free_pool.runtime.get_free_chain()` — populated by the free-pool
worker every three hours).

## LLM prompt

`prompts/score_job.md` instructs the LLM to emit structured JSON with the axes:

- `match` — fit between profile and role
- `penalty` — explicit deal-breakers (location, comp, must-haves missed)
- `risk` — soft signals (company stage, team-fit cues)
- `friction` — application logistics (visa, time-zone, equity terms)
- `unified` — the score that lands in the UI's tier ring
- `reasoning` — short rationale shown in the job-detail view
- `tailoring_hint` — one sentence of advice for the application

The `core.scoring.formulas` module computes `unified` from the four axes, and
`core.scoring.sanitisation` clamps bad LLM output (out-of-range values, NaN, etc.)
to safe defaults so a malformed call never poisons the UI.

## Salvage layer

LLM JSON output is repaired (MT-940) by `core.llm.json_repair` before parsing, so a
single trailing comma or unquoted key does not waste a paid call. Repair attempts are
logged with the original payload truncated to 4 KiB for forensic review.

## Caps and plan gates

Daily caps are enforced in two places:

- `runs_per_day` — capacity for the per-user batch run; checked at the orchestrator
  level.
- `ranked_jobs_per_day` — the slice of scored rows the user is shown in the daily
  briefing. Free is 3, Plus is 30, Pro is unlimited (`None`).

Plan tier on the model itself is enforced at `quote_call` time via
`core.billing.pricing.plan_allows()`.

## Observability

Every scoring call writes:

- `model_calls` — one row per LLM call with `cost_cents_actual`, `cost_cents_charged`,
  `model`, `generation_id`, `status` (`tentative` / `charged` / `refunded`).
- `wallet_ledger` — one row per debit/credit event.
- `job_scores` — the per-user score row, with `score_reused_from` and
  `reuse_similarity` populated when the donor short-circuit fired.

The cost-canary cron (`core/maintenance/cost_canary.py`) reads `model_calls` to
detect unfunded breaches across the seven-day window. The KPI dashboard reads
`job_scores` and `wallet_ledger` for per-user metrics.
