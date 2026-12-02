# Wallet and Billing

## Overview

HireEx's billing surface tracks user spend, enforces plan tier quotas, and manages wallet top-ups through a ledger-based system with atomic operations and advisory locking. The payment provider (Lemon Squeezy) handles subscriptions and one-shot credits; the pricing catalog enforces a 5× default markup over OpenRouter rack rates.

## Key Concepts

### Wallet Primitives

Four atomic operations serialize concurrent wallet access via `pg_advisory_xact_lock` and row-level `FOR UPDATE` locking (core/billing/wallet.py):

1. **`quote_call(user_id, model, session)`** (line 312–485)
   - Pre-flight cost estimate; checks plan tier gating (free users reject paid models), Plus→Pro taster quota remaining, and wallet balance availability
   - Inserts a tentative `model_calls` row with `status='tentative'` to reserve quota before generation starts
   - Returns `CallQuote(model, charged_cents_per_call, plan_tier)` or raises `InsufficientFunds`, `PlanTierError`, `TasterQuotaExceeded`
   - **Gap**: No refund if generation fails after quote; caller must invoke `refund_call()` explicitly

2. **`consume_call(user_id, model, generation_id, session)`** (line 488–635)
   - Finalizes a tentative row, debits wallet, and appends to `wallet_ledger`
   - Enforces `FOR UPDATE` on the user's `wallet_balance_cents` row to serialize concurrent operations
   - Raises `CallNotFound` if the tentative `model_calls` row is missing; raises `InsufficientFunds` if balance has drifted since quote
   - **Gap**: Assumes `generation_id` is globally unique; collision handling not specified

3. **`topup(user_id, amount_cents, source, session)`** (line 720–850)
   - Adds credit to `wallet_balance_cents` and records an `TOPUP` ledger entry
   - Source is typically `"lemon_squeezy"` or `"stripe"` (for future payment providers)
   - Atomically updates balance and ledger in the same transaction
   - Called by Lemon Squeezy webhook handler on successful payment event

4. **`refund_call(user_id, call_id, session)`** (line 978–1100)
   - Reverses a charged `model_calls` row, credits wallet, and records `REFUND` ledger entry
   - Only refunds if call status is `'charged'` (prevents double-refund)
   - Raises `CallNotFound` if the call ID does not exist for this user

**Concurrency Guarantee**: `pg_advisory_xact_lock(user_id_as_int)` serializes all four operations per user (advisory lock pattern at line 169–174). No two concurrent wallets operations for the same user can run in parallel; the second waits for the first transaction to commit.

### Pricing Catalog

`core/billing/pricing.py` defines `CATALOG` (line 52–139), a dict mapping OpenRouter model slugs to `ModelEntry` records:

```python
ModelEntry(
    display="Claude Haiku 4.5",        # UI label
    tier_min="plus",                    # min plan: free/plus/pro
    markup=5.0,                         # multiplier on rack rate
    rack_cents_per_call=0.12,           # OpenRouter posted price (informational)
    charged_cents_per_call=1,           # what user pays (rounded UP)
)
```

**Markup Floor Enforcement** (`assert_charged_meets_markup_floor()`, line 240–270):
- Every paid model must satisfy `charged_cents_per_call >= ceil(rack_cents_per_call * markup)`
- Default markup is 5.0× (line 22: `DEFAULT_MARKUP`)
- Free models (e.g., `inclusionai/ling-2.6-flash:free`) have `markup=0.0` and `charged_cents_per_call=0`
- This invariant is checked at boot and in `tests/unit/test_pricing_drift.py` to detect pricing catalog drift from the MT-16 ticket table
- **Gap**: No runtime re-check after operator updates via admin API; relies on manual test re-run

### Plan Tiers

`core/billing/plans.py` defines three tiers (line 39–44, `Plan` enum):

| Tier  | Price/month | Queries Max | Runs/day | Ranked Jobs/day | Agents | Advanced Edit | Retention | Monthly Credit |
|-------|-------------|-------------|----------|-----------------|--------|---------------|-----------|-----------------|
| Free  | $0          | 1           | 1        | 3               | ✗      | False         | 7 days    | 0¢              |
| Plus  | $9/mo       | 3           | 2        | 30              | ✗      | "partial"     | 30 days   | $5              |
| Pro   | $29/mo      | ∞           | 4        | ∞               | ✓      | True          | 180 days  | $25             |

(See `DEFAULT_PLANS` dict, line 100–134.)

**Tier Enforcement**:
- `plan_allows(plan, model)` (pricing.py, line 189–201): Free users can only invoke free models; Plus/Pro can invoke any model
- `at_least(actual, required)` (plans.py, line 51–67): Helper for rank comparisons using `PLAN_ORDER` tuple

### Plus→Pro Tasters

Plus users can spend up to a cap of Pro-tier paid models per billing cycle, enforced by `pro_taster_quota_used_in_cycle` counter in the wallet module (line 378–412):

- **Default quota**: `PLUS_PRO_TASTER_QUOTA_DEFAULT = 30` (line 141, settable via `Settings.billing.plus_pro_taster_quota`)
- **Decay schedule**: `PLUS_PRO_TASTER_DECAY = (30, 20, 10)` (line 145)
  - Cycle 1 (month 1): 30 calls allowed
  - Cycle 2 (month 2): 20 calls allowed
  - Cycle 3+ (month 3+): 10 calls allowed
- Raises `TasterQuotaExceeded` in `quote_call()` if Plus user exceeds the current cycle's quota on a Pro model

**Gap**: Cycle boundary logic (when does cycle 1 end?) tied to subscription `created_at`; unclear if mid-cycle billing events reset the counter.

### OpenRouter Integration

Per-user API key provisioning and cost lookup (core/billing/openrouter.py):

- **Key provisioning** (`provision_user_key()`, line 115–): Each user gets a sub-key labeled `"hireex-u-{uid_hex}"` (label_for_user(), line 91–102)
- **Cost lookup**: Calls OpenRouter `/api/models` endpoint to fetch rack rates; cache not yet implemented (MT-031 for dynamic model discovery)
- **User keys only**: A call made for a user uses that user's own OpenRouter key. Without one the call raises `UserApiKeyMissingError` (HTTP 400, `llm_key_missing`); the master key is never used in its place. The master key serves only operator-level jobs that run without a user.
- **MT-892 ContextVar**: `or_generation_id` set at runtime to correlate user calls with OpenRouter logs (for cost reconciliation and quota tracking)
- **Redacted errors** (`OpenRouterManagementError`, line 43–53): Error messages strip bearer tokens to prevent accidental leaks in logs

**Gap**: No automatic sub-key rotation or revocation; user keys persist indefinitely.

### Payment Provider (Lemon Squeezy)

Webhook-driven subscription and top-up handling (core/billing/lemonsqueezy.py):

- **Webhook verification** (`verify_webhook()`, line 195–): HMAC-SHA256 signature check with 300-second age tolerance (`_MAX_WEBHOOK_AGE_SECONDS = 300`, line 132)
- **Subscription events** (`process_event()` metadata kind `"subscription"`): Triggered on LS subscription state changes
- **Top-up events** (`"wallet_topup"`): Triggered on one-shot credit purchases ($5/$10/$25/$50)
- **Variant mapping**: `_variant_for_plan()` and `_variant_for_topup()` map HireEx slugs to LS variant IDs
- **Refund policy**: Issued refunds are marked in `wallet_ledger` with reason; user balance credited atomically in `topup()` with source `"refund"`

**Gap**: No automatic reconciliation of LS active subscriptions with DB state; `reconcile_active_subscriptions()` is a scaffold (MT-13 TODO).

### Ledger and Snapshots

`wallet_ledger` tracks all wallet mutations: `SPEND` (paid call), `TOPUP` (subscription/one-shot credit), `REFUND` (reversed call). Each row carries `user_id`, `amount_cents`, `reason`, `created_at`. Linked `invoice_snapshots` store plan-specific monthly snapshots (for accounting and churn analysis).

**Gap**: No automatic ledger retention policy; old rows persist indefinitely.

## Key Gaps and TODOs

1. **Dynamic model discovery** (MT-031): Currently hardcoded free models in `CATALOG`; need daily health-checked top-3 refresh from `/api/frontend/models/find?order=top-weekly`
2. **LS reconciliation** (MT-13): Build out `reconcile_active_subscriptions()` cron to detect and repair LS ↔ DB drift
3. **Sub-key rotation**: No automated OpenRouter key rotation; consider implementing expiration + refresh on access
4. **Cycle boundary semantics**: Plus→Pro taster decay cycle boundary not formally specified; unclear if mid-cycle billing resets counter

## Related Files

- `core/billing/wallet.py` (1192 lines) — atomic operations, locking, quota enforcement
- `core/billing/pricing.py` (287 lines) — catalog, markup floor checks
- `core/billing/plans.py` (275 lines) — tier definitions, cache layer
- `core/billing/openrouter.py` — key provisioning, cost lookup
- `core/billing/lemonsqueezy.py` — payment webhooks
- `core/db/models.py` — `users`, `model_calls`, `wallet_ledger`, `invoice_snapshots` tables
