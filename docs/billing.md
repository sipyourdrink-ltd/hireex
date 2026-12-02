# Billing: bring your own model key, optional subscriptions

## Overview

HireEx does not resell language-model access. Every model call made for a
user runs on that user's own model-provider key, and the provider bills the
user directly. The optional subscription module (Lemon Squeezy, or a manual
processor) only gates plan limits and features; it never meters or charges
model usage.

## Model keys

- A user stores an OpenRouter key in Settings (`user_settings.openrouter_api_key`).
- `OpenRouterBackend` built for a user (`core/llm/backends/openrouter.py`)
  uses only that key. Without one it raises `UserApiKeyMissingError`
  (`core/llm/errors.py`); a removed key is picked up within 30 seconds and
  raises the same error on the next call. The operator key is never used in
  its place.
- Routes that queue model work (`/score/run`, `/score/rescore-one`,
  `/rescore`) check for the key up front with `require_user_llm_key`
  (`core/settings_store.py`) and answer 400 instead of failing in the
  background. The API maps the error to
  `{"detail": {"kind": "llm_key_missing", "detail": "..."}}` with status 400.
- Only operator-run commands without a user (CLI, evaluation tooling) use
  `OPENROUTER_API_KEY`. A multi-user deployment can leave it empty.
- Score rows keep `model_used`, `prompt_tokens` and `completion_tokens` for
  the user's own reference; nothing is priced or charged.

There is no prepaid wallet, top-up, per-call price, markup, minimum charge,
included monthly model credit, per-user provider sub-key or operator-funded
free-model pool. Migration `2026_05_02_0002` drops the tables and columns those
features used (`wallet_ledger`, `model_calls`, `free_pool_cache`, the wallet,
credit and sub-key columns on `users`, and the cost columns on `job_scores`).

## Tavily

Agent web research runs only on the Tavily key the user stored in their own
settings; there is no installation-wide key (`TAVILY_API_KEY` is ignored).
Without a user key the feature is off. Per-user and global daily call caps are
held in Redis (`core/agents/tavily_wallet.py`, a call counter, not a money
balance). See `tavily.md`.

## Optional subscription plans

- Off by default: `HIREEX_BILLING__PROVIDER=none` builds no processor, and the
  checkout, portal and webhook routes answer "billing disabled".
- Plans (`free`, `plus`, `pro`) and their limits live in
  `core/billing/plans.py` (`DEFAULT_PLANS`), overridable per slug through the
  `pricing_config` table (/admin/plans, /admin/pricing).
- Checkout accepts plan slugs and the `nerd_pack` add-on only; there are no
  top-up products.
- Webhooks (`core/billing/lemonsqueezy.py`,
  `core/billing/processor_dispatch.py`) update `users.plan`, keep subscription
  and invoice snapshots, and drop a refunded or cancelled subscription to the
  free plan.
- Processor adapters live under `core/billing/processors/`.

## Related Files

- `core/llm/backends/openrouter.py` — user-key-only backend
- `core/llm/errors.py` — `UserApiKeyMissingError`
- `core/settings_store.py` — per-user settings and `require_user_llm_key`
- `core/billing/plans.py` — plan table and cache
- `core/billing/lemonsqueezy.py` — optional Lemon Squeezy client and webhooks
- `core/billing/processor_dispatch.py` — provider-neutral webhook dispatch
- `core/db/migrations/versions/2026_05_02_0002_drop_llm_resale_wallet.py`
