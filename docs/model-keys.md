# Model keys: bring your own key

## Overview

HireEx does not resell language-model access and has no payment surface. Every
model call made for a user runs on that user's own model-provider key, and the
provider bills the user directly. The application takes no payment, stores no
payment details and has no plans, checkout or payment webhooks.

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
free-model pool.

## Tavily

Agent web research runs only on the Tavily key the user stored in their own
settings; there is no installation-wide key (`TAVILY_API_KEY` is ignored).
Without a user key the feature is off. Per-user and global daily call caps are
held in Redis (`core/agents/tavily_wallet.py`, a call counter, not a money
balance).

## Limits

Usage limits exist only to protect capacity and prevent abuse. They are the
same for every user and cannot be raised by payment.

## Related Files

- `core/llm/backends/openrouter.py` — user-key-only backend
- `core/llm/errors.py` — `UserApiKeyMissingError`
- `core/settings_store.py` — per-user settings and `require_user_llm_key`
