# Configuration

HireEx configuration lives in three layers:

1. **Operator-level settings** — environment variables in `.env` and GitHub Secrets, read by `core/config.py`
2. **Per-user settings** — stored in the `user_settings` table, read via `core/settings_store.py`
3. **Runtime admin settings** — flags and toggles in the `app_settings` table

---

## Operator-level settings (core/config.py)

All settings use the `HIREEX_` prefix and double-underscore for nested fields (e.g., `HIREEX_DATABASE__URL` → `DatabaseSettings.url`).

Full reference: see `core/config.py` for all `BaseSettings` subclasses. Common groups below.

### Database

| Variable | Default | Purpose |
|---|---|---|
| `HIREEX_DATABASE__URL` | `postgresql+asyncpg://user:pass@localhost:5432/hireex` | Primary runtime DSN (app_user role, RLS applies) |
| `HIREEX_DATABASE__MAINTENANCE_URL` | *(optional)* | Privileged DSN for migrations (app_admin role, BYPASSRLS). Falls back to `url` if unset. |
| `HIREEX_DATABASE__ECHO` | `false` | Log all SQL queries to stderr |
| `HIREEX_DATABASE__POOL_SIZE` | `10` | Connection pool size for FastAPI workers |
| `HIREEX_DATABASE__MAX_OVERFLOW` | `20` | Max overflow connections (total pool size = pool_size + max_overflow) |
| `HIREEX_DATABASE__SCORE_POOL_SIZE` | `30` | Larger pool for scoring flows (concurrent upserts) |
| `HIREEX_DATABASE__SCORE_MAX_OVERFLOW` | `30` | Overflow for scoring flows |
| `HIREEX_DATABASE__POOL_TIMEOUT_SECONDS` | `10` | Timeout waiting for a free connection (fail-fast on saturation) |

### Redis

| Variable | Default | Purpose |
|---|---|---|
| `REDIS_URL` | `redis://localhost:6379/0` | Cache + RQ job queue DSN (uses DB 0 for cache, DB 3 for RQ) |

### OpenRouter (sole LLM provider; see ADR-002)

| Variable | Default | Purpose |
|---|---|---|
| `OPENROUTER_API_KEY` | *(required)* | Master scoring key; per-user keys are provisioned from this (MT-16) |
| `OPENROUTER_BASE_URL` | `https://openrouter.ai/api/v1` | API endpoint |
| `OPENROUTER_MODEL_DEFAULT` | `inclusionai/ling-2.6-flash:free` | Default scoring model (smoke-tested free tier) |
| `OPENROUTER_MODEL_FALLBACK` | `openai/gpt-oss-120b:free` | Fallback if default is down (free-tier fallback chain) |
| `OPENROUTER_PREFILTER_MODEL` | `openai/gpt-oss-20b:free` | Cheap pre-filter model (cheaper than default for high volume) |
| `OPENROUTER_MANAGEMENT_KEY` | *(required if per-user keys enabled)* | OR Management API key for provisioning user-owned keys (MT-16) |
| `OPENROUTER_FALLBACK_CHAIN_MAX_BILLABLE_CENTS` | `5` | Hard cap on cumulative billable spend per request (prevents runaway chains) |
| `OPENROUTER_HTTP_REFERER` | *(empty)* | Optional `HTTP-Referer` attribution sent to OpenRouter (typically your public origin); omitted when empty |

### Authentication (GoTrue magic links)

| Variable | Default | Purpose |
|---|---|---|
| `HIREEX_AUTH__JWT_SECRET` | *(required)* | 32+ bytes of base64; **must match `GOTRUE_JWT_SECRET`** in the auth container or all existing JWTs will be invalidated |
| `HIREEX_AUTH__GOTRUE_URL` | `http://auth:9999` | Internal URL to the GoTrue service (compose-internal address) |
| `HIREEX_PUBLIC_ORIGIN` | `http://localhost:3000` | User-facing URL of your deployment; used for login redirects and CORS allow-list |
| `HIREEX_AUTH__COOKIE_NAME` | `hireex-session` | Session cookie name |
| `HIREEX_AUTH__COOKIE_DOMAIN` | *(empty — host-only cookie)* | Cookie domain scope; set (e.g. `.example.com`) only when app and API share a parent domain |
| `HIREEX_ADMIN__ULTRA_ADMINS` | `[]` | JSON list of ultra-admin emails; empty means no ultra-admin |
| `HIREEX_AUTH__COOKIE_SECURE` | `true` | Force HTTPS-only cookies (disable only in local dev) |

### Transactional email (Resend)

Use your own Resend account and a sender on a domain you have verified there. Nothing is sent until `RESEND_API_KEY` and `RESEND_FROM` are set.

| Variable | Default | Purpose |
|---|---|---|
| `RESEND_SMTP_HOST_HIREEX` | `smtp.resend.com` | SMTP relay hostname |
| `RESEND_SMTP_PORT_HIREEX` | `587` | SMTP port (TLS) |
| `RESEND_SMTP_USER_HIREEX` | `resend` | SMTP username |
| `RESEND_SMTP_PASS_HIREEX` | *(required)* | SMTP password (your Resend API key) |
| `RESEND_SMTP_FROM_HIREEX` | *(empty)* | Sender used by GoTrue for magic links; must be a verified address in your Resend account |
| `RESEND_API_KEY` | *(empty)* | Resend REST key for transactional mail; empty disables sending |
| `RESEND_FROM` | *(empty)* | `From` header for transactional mail, e.g. `HireEx <no-reply@example.com>`; empty disables sending |
| `HIREEX_RESEND__REPLY_TO` | *(empty)* | Optional `Reply-To`; omitted when empty |
| `HIREEX_RESEND__SUPPORT_ADDRESS` | *(empty)* | Optional support address in the mail footer; the line is omitted when empty |
| `HIREEX_RESEND__UNSUBSCRIBE_ADDRESS` | *(empty)* | Optional `mailto:` target in `List-Unsubscribe`; only the HTTPS one-click URL is sent when empty |

**Note:** GoTrue (auth container) uses `RESEND_SMTP_PASS_HIREEX` for magic-link delivery. If the key changes, both the API and GoTrue containers must be redeployed.

### Billing (optional)

Billing is disabled by default. With `HIREEX_BILLING__PROVIDER=none` no payment processor is built, the checkout / portal / top-up routes return 404 "billing disabled" and the webhook routes reject every delivery. Plan prices default to 0 and are set by the operator in the admin pricing tab.

| Variable | Default | Purpose |
|---|---|---|
| `HIREEX_BILLING__PROVIDER` | `none` | `none` (billing disabled), `lemonsqueezy`, or `manual` (stub adapter for tests) |
| `LEMONSQUEEZY_API_KEY` | *(empty)* | REST API key for subscriptions, top-ups, customer queries |
| `LEMONSQUEEZY_WEBHOOK_SECRET` | *(empty)* | Signature secret for incoming webhooks (subscription events) |
| `LEMONSQUEEZY_STORE_ID` | *(empty)* | Your store id; required when the provider is `lemonsqueezy` |
| `LEMONSQUEEZY_*_VARIANT_ID` | *(empty)* | Variant ids from your own store (`scripts/seed_lemonsqueezy.py` prints them) |

### Scoring & ingestion

| Variable | Default | Purpose |
|---|---|---|
| `HIREEX_SCORING__BATCH_SIZE` | `25` | Jobs per batch in scoring flows |
| `HIREEX_SCORING__CONCURRENT_REQUESTS` | `3` | Parallel API calls to OpenRouter per batch |
| `HIREEX_SCORING__PARALLEL_JOBS` | `25` | Parallel Postgres upserts during score writes |
| `HIREEX_SCORING__TIMEOUT` | `120` | Per-job timeout (seconds); fail if scoring takes longer |
| `HIREEX_SCORING__MIN_DESCRIPTION_LENGTH` | `50` | Skip jobs with descriptions shorter than this (noise filter) |
| `HIREEX_PREFILTER__ENABLED` | `true` | Enable cheap pre-filter pass (recommended for cost saving) |
| `HIREEX_PREFILTER__MODEL` | `inclusionai/ling-2.6-flash:free` | Pre-filter model slug |
| `HIREEX_PREFILTER__TIMEOUT` | `30` | Pre-filter timeout (seconds) |
| `HIREEX_HTTP__CONTACT` | *(empty)* | Contact (URL or email) appended to the outbound User-Agent as `HireEx/<version> (+<contact>)`; empty sends `HireEx/<version>` only |

### Auto-pipeline (continuous ingest + score)

| Variable | Default | Purpose |
|---|---|---|
| `HIREEX_AUTO_PIPELINE` | `true` | Enable the background ingest → score loop |
| `HIREEX_AUTO_INGEST_INTERVAL` | `1800` | Seconds between ingest runs (30 min) |
| `HIREEX_AUTO_SCORE_INTERVAL` | `300` | Seconds between score runs (5 min) |

### Agent tools (optional)

| Variable | Default | Purpose |
|---|---|---|
| `TAVILY_API_KEY` | *(optional; leave blank to disable)* | Tavily web-search API key (agent tool A-13). Requires `[agent.tools].tavily_enabled=true` in settings.toml |
| `AGENT_AUDIT_HMAC_SECRET` | *(required for the agent)* | HMAC key for the agent audit chain; no default, audit writes raise until it is set |

### Logging

| Variable | Default | Purpose |
|---|---|---|
| `LOG_LEVEL` | `INFO` | Python root logger level (DEBUG, INFO, WARNING, ERROR) |

---

## Per-user settings (user_settings table)

Replaces the single `.hireex/config.json` file from the laptop era. Every setting is scoped to `users.id` (UUID) and row-level-filtered by the database.

**Canonical defaults:** `core/settings_store.py:_DEFAULTS` (lines 32–61)

| Setting | Type | Default | Accessible at |
|---|---|---|---|
| `archetype` | string \| null | null | /settings (select from UI) |
| `skipped_onboarding` | boolean | false | *(internal; set after wizard completes)* |
| `backend` | string | `"openrouter"` | /settings (advanced) |
| `model_default` | string | `"inclusionai/ling-2.6-flash:free"` | /settings (select from free pool) |
| `model_fallback` | string | `"openai/gpt-oss-120b:free"` | /settings (select fallback) |
| `base_url` | string | `"https://openrouter.ai/api/v1"` | /settings (for BYOK) |
| `prefilter_model` | string \| null | null | /settings (optional; falls back to operator default) |
| `source_enabled` | dict | *see below* | /settings → Job sources (toggle Greenhouse, Remote OK, etc.) |
| `dedup_cosine_threshold` | float \| null | null | /settings (semantic dedup sensitivity) |
| `dedup_similar_threshold` | float \| null | null | /settings (string-match dedup sensitivity) |
| `openrouter_api_key` | string \| null | null | /settings (BYOK) |
| `tavily_api_key` | string \| null | null | /settings (for agent web search) |

**`source_enabled` default:**

```python
{
    "greenhouse": True,
    "lever": True,
    "ashby": True,
    "workable": False,
    "remoteok": True,
    "wwr": True,
}
```

**API reference:**

- `GET /settings` — fetch current user's settings (merged over `_DEFAULTS`)
- `PUT /settings` — update settings (UPSERT into `user_settings` table)

**Accessing settings in code:**

```python
from core.settings_store import load_user_settings
from uuid import UUID

# In an authenticated route
settings = load_user_settings(current_user.id)  # dict merged over defaults

# Background callers without a user_id (deprecated, logs warning)
default_settings = load_user_settings(None)
```

---

## Runtime admin settings (app_settings table)

Toggles and feature flags that an operator can change without redeploying. Not yet wired to a UI, but rows can be inserted directly:

```sql
INSERT INTO app_settings (key, value, last_modified)
VALUES ('feature.batch_resumable_ingest', 'true', now());
```

Common flags (scan `core/feature_flags.py` if present for the full list):

| Flag | Type | Purpose |
|---|---|---|
| `feature.batch_resumable_ingest` | boolean | Enable resumable ingest batches (MT-12 safety) |
| `feature.semantic_dedup_enabled` | boolean | Enable pgvector semantic dedup (MT-581) |
| `maintenance.skip_retention_sweep` | boolean | Disable the nightly retention sweep (emergency only) |

---

## Secret rotation runbooks

All secrets are documented in [docs/operations/github-secrets.md](operations/github-secrets.md) — the canonical source for:

- Which secrets go where (repo, environment, containers)
- Rotation cadence (every 60 d for API keys, every 90 d for JWTs)
- Step-by-step procedures (e.g., how to rotate `HIREEX_AUTH__JWT_SECRET`)

Key takeaway: after any secret rotation, re-run `scripts/setup_github_secrets.sh` and trigger a deploy so running containers pick up the new values.

---

## Policy gaps and action items

**TODO — define and enforce:**

1. **Account deletion flow** — currently no `DELETE FROM users` endpoint. Need to wire up the cascade (user_settings, job_scores, agent_audit_entries, user_credentials) and emit a confirmation email. Tracked in ticket MT-XYZ.

2. **Data export (GDPR)** — no endpoint for users to download their data in machine-readable format. Needed for regulatory compliance.

3. **Data retention beyond job_scores** — the `job_listings` corpus is never pruned; job_scores are pruned per plan. Need to decide: are old job listings kept forever, or is there a hard cap?

4. **Resume storage** — parsed resumes are stored in the `user_profiles` table (MT-XYZ). No encryption at rest. Scope and risk TBD.

5. **Admin impersonation audit trail** — `admin_audit` table logs all impersonation actions (MT-196), but no UI to review them. Operator must query Postgres directly.
