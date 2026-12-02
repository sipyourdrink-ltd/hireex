# Privacy and data

HireEx is a multi-tenant SaaS at **app.hireex.ai**. All user data lives in our managed Postgres database and object storage. This document describes what we hold, where, how long, and how it's protected.

---

## Data storage and location

### Managed Postgres (multi-tenant)

Hosted on Supabase (or equivalent managed provider). Every table uses `user_id` for row-level filtering; RLS policies enforce isolation at the database level.

| Table | What | Owner |
|---|---|---|
| `users` | Account identity (email, auth token, plan, created_at) | User |
| `user_settings` | Preferences (archetype, model choice, source toggles, API keys, credentials) | User |
| `user_profiles` | Parsed resume / CV data (extracted text, skills, experience) | User |
| `job_listings` | Job postings scraped from public sources (title, company, link, description, metadata) | Global (shared across all users, deduplicated) |
| `job_scores` | Per-user scoring results (job_id, user_id, match_score, reasoning, created_at) | User |
| `agent_audit_entries` | Audit log of agent actions (boot, task completion, signals) | User (per MT-13 long-memory) |
| `admin_audit` | Impersonation and admin actions (admin_id, user_id, action, timestamp) | Global (admin visibility only) |
| `model_calls` | LLM API call metadata (user_id, model, tokens_in, tokens_out, cost_cents, timestamp) | User (for billing reconciliation) |

### Object storage

*(Currently unclear if resume PDFs are stored; see **Action items** below.)*

Assumed location: S3 or equivalent object store (search `core/storage/` or grep for `boto3` / `s3_client`).

- **Resumes:** User-uploaded PDFs (if stored at all) would be keyed by `user_id` for isolation.

### Email metadata

- **GoTrue (auth container):** Stores magic-link tokens and email verification state. Tokens expire after 24 hours.
- **Resend (account B, hireex.ai domain):** Stores transactional email metadata (delivery status, bounce reason, sent_at). Operator-configurable retention via Resend dashboard.

### Redis (ephemeral)

- **DB 0:** Cache (session data, job dedup fingerprints, rate-limit counters). TTL-based eviction.
- **DB 3:** RQ job queue (scored jobs, ingest batches, long-running tasks). Jobs are persisted until marked done or dead-lettered.

---

## Data retention and deletion

### Per-plan retention (job_scores)

Automatically pruned nightly by `core/maintenance/retention.py`. Each user's retention window is set by their plan:

| Plan | Job scores retained | Agent audit (long-memory) | Notes |
|---|---|---|---|
| Free | 7 days | 365 d (boot_complete, task_completed only) | Minimal history |
| Plus | 30 days | 365 d (long-memory events only) | Mid-tier history |
| Pro | 180 days | 365 d (full audit + long-memory) | Maximum history for recovery |

**Audit tables (non-user-scoped, all plans):**

- `score_reuse_audit` — 30 days (analytics only)
- `webhook_inbox` — 14 days (Lemon Squeezy webhook receipts)
- `model_calls` — 365 days (cost reconciliation)
- `maintenance_runs` — 90 days if ok=true, 365 days if ok=false (failure investigation)
- `admin_audit` — 730 days (2 years) by default; operator-tunable via `HIREEX_OBSERVABILITY__ADMIN_AUDIT_RETENTION_DAYS` (MT-196)

**Agent dead-letter queue:**

- `agent_dead_letter` — 90 days (post-mortem analysis; RQ's internal failed-registry is 7 days only)

**Corpus tables (NEVER pruned; permanent):**

- `job_listings` — Scraped postings are kept forever. No user-specific retention applies; they are deduplicated and reused across all users.
- `agent_signals` — Permanent.
- `agent_job_postings` — Permanent.
- `agent_signal_channels` — Permanent.

### Account deletion

**Current status:** No DELETE endpoint yet (action item below).

When implemented, cascading delete will target:

- `user_settings`, `user_profiles`, `job_scores`, `agent_audit_entries` (user-owned)
- User's rows in `admin_audit` (if any)
- User's API key records in `user_credentials` (if any)
- Resumes in object storage (if stored)

### Resume parsing

Parsed resume data (extracted skills, experience, education) is stored in `user_profiles` table. No encryption at rest (action item below).

---

## Tenant isolation

Every SQL query filters by `user_id` at the application level and optionally via Row-Level Security (RLS) at the database level.

- **RLS enabled?** Check `core/db/rls.py` or inspect `grants` in migrations (e.g., `GRANT SELECT ON job_scores TO app_user`).
- **Implicit filtering:** The `current_user` context (from GoTrue JWT) is threaded through all routes; unauthenticated requests are rejected before any data access.
- **Audit trail:** Any admin impersonation is logged in `admin_audit` with timestamps, admin_id, and action.

---

## Outbound data

### LLM providers

When scoring a job, HireEx sends:

1. **The job description** (title, company, description, metadata)
2. **Aggregated user profile** (archetype, target roles, key skills, salary range, constraints)

These are sent to OpenRouter (`https://openrouter.ai/api/v1`) and routed to the selected model. The provider's data policy applies; check [openrouter.io/privacy](https://openrouter.io/privacy).

**BYOK (bring-your-own-key):** If a user configures their own OpenRouter API key or BYOK provider, the API call goes directly to that provider with the same data.

### Job board APIs

Ingestion makes outbound requests to:

- **LinkedIn** — uses the user's own stored credentials (username / password) via the LinkedIn scraper. Only reads what the user's account can see. Subject to LinkedIn's Terms of Service.
- **JobSpy adapters** — Indeed, Google Jobs, Glassdoor, ZipRecruiter, Bayt, Naukri, etc. Each adapter respects the job board's public API terms or robots.txt.
- **ATS job boards** — Greenhouse, Lever, Ashby, Workable, RemoteOK, WeWorkRemotely. Public job feeds only.

### Email

- **GoTrue magic-link delivery:** Sent via Resend's SMTP relay. GoTrue has the user's email; the link is sent by Resend.
- **Transactional emails:** Invoice confirmations, subscription updates, password resets (if added). Also via Resend.

### Third-party platforms

- **Lemon Squeezy** — subscription events (subscribe, upgrade, cancel, invoice) are sent as webhooks to `api.hireex.ai/webhooks/lemonsqueezy`. Customer email, plan, and subscription id are visible in the webhook payload.
- **GitHub** — CI/CD logs are visible to repo collaborators only (private repo).

---

## Security and compliance

### Authentication

- **GoTrue magic links:** No password storage; users authenticate via email link (24-hour expiry).
- **Session cookies:** `hireex-session` cookie holds a JWT signed by `HIREEX_AUTH__JWT_SECRET`. HTTPS-only in production.

### Encryption in transit

- All API calls are HTTPS.
- Postgres and Redis connections use TLS (if available in managed provider).

### Encryption at rest

- **Managed Postgres:** Encryption at rest handled by Supabase (default enabled).
- **Redis:** Depends on managed provider (Upstash, Redis Enterprise, etc.). Check provider's data sheet.
- **Resume data in Postgres:** No field-level encryption (action item below).

### Rate limiting

- Per-user API call rate limits enforced via Redis counters.
- Per-IP request rate limiting (middleware).

### Audit logging

- `admin_audit` table logs every admin action (impersonation, manual user updates).
- `model_calls` logs every LLM API call (cost tracking + fraud detection).
- `agent_audit_entries` logs task execution and recovery signals (MT-14 long-memory).

### Secret management

- All secrets live in GitHub Secrets (production) or `.env` file (local dev).
- Rotation procedures documented in [docs/operations/github-secrets.md](operations/github-secrets.md).
- Operator-managed `HIREEX_AUTH__JWT_SECRET` must be rotated every 90 days (or on compromise).

---

## Data export and GDPR

### Export (currently unavailable)

No endpoint yet for users to download their data in CSV / JSON format (action item below).

### Right to deletion

Users can request account deletion via support. When implemented, the cascade delete will wipe:

- Profile, settings, credentials
- Job scores and agent audit (within the retention window)
- Long-memory events (kept 365 days regardless of plan)

**Caveat:** The global `job_listings` corpus is never deleted; only user-owned rows are purged.

### Data retention policies

- No automated backups are accessible to users; Supabase retains PITR backups for 7 days.
- Deleted data may persist in backups for up to 30 days (provider SLA).

---

## Third-party sub-processors

Data may be processed by:

- **Supabase** (managed Postgres host)
- **Upstash / Aiven / Redis Enterprise** (managed Redis host)
- **OpenRouter** (LLM provider)
- **Resend** (transactional email)
- **Lemon Squeezy** (billing)
- **GitHub** (CI/CD, artifact storage, secrets)

Each processor is subject to their own privacy policy. Links:

- [Supabase Privacy](https://supabase.com/privacy)
- [OpenRouter Privacy](https://openrouter.io/privacy)
- [Resend Privacy](https://resend.com/privacy)
- [Lemon Squeezy Privacy](https://www.lemonsqueezy.com/privacy)

---

## Data you control

Settings you can change in `/settings`:

- Archetype, target roles, skills
- Job sources (LinkedIn on/off, indeed on/off, etc.)
- LLM provider and model (BYOK)
- API keys and credentials (LinkedIn username/password, Tavily key, custom OpenRouter key)

These are stored in `user_settings` and are always encrypted in transit (HTTPS).

---

## Policy gaps and action items

**TODO — implement before production scale:**

1. **Account deletion endpoint** — no `DELETE /account` yet. Need cascade logic + confirmation email.

2. **Data export (GDPR right to access)** — no endpoint to download user's data as CSV/JSON.

3. **Resume storage encryption** — `user_profiles.raw_text` (parsed resume) has no field-level encryption. Decision: encrypt before storing, or leave plaintext?

4. **Resume storage location** — unclear if user-uploaded PDFs are kept in Postgres BYTEA or offloaded to S3. Audit needed.

5. **Data retention policy document** — no public-facing page at hireex.ai/privacy that covers the per-plan retention windows. Draft needed.

6. **IP logging** — do we store IP addresses in `admin_audit` or `model_calls`? Audit needed for GDPR compliance (Israel data-residency considerations).

7. **Webhook log retention** — Lemon Squeezy webhook receipts (`webhook_inbox`) have a 14-day window. Customer decision: keep longer for audit?

8. **Agent long-memory scope** — `boot_complete` and `task_completed` events are kept 365 days even on Free tier (MT-13). Should this be per-plan?

**Policy checklist for operator:**

- [ ] Privacy policy published at hireex.ai/privacy (must cover third-party sub-processors)
- [ ] Data retention policy published (or linked from privacy policy)
- [ ] Refund policy published at hireex.ai/refund (Lemon Squeezy terms apply)
- [ ] GDPR Data Processing Agreement available (if EU users expected)
- [ ] Israel data residency compliance confirmed with Supabase + Upstash
- [ ] Regular backup restore tests (weekly minimum)
