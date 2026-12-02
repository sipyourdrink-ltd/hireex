# HireEx — Multi-Tenant Job Ranking SaaS

HireEx is a multi-tenant SaaS platform that ranks job postings against a candidate profile via LLM. An operator and their Free/Plus/Pro users ingest opportunities from four sources, apply LLM pre-filtering and scoring, and see a daily Briefing with ranked opportunities and per-job rationale.

## What HireEx is today

- **Multi-tenant**: one PostgreSQL database, per-user profile embeddings, per-(user, job) score records.
- **SaaS backend** (`api/`): FastAPI on Uvicorn, JWT auth via GoTrue (in-house auth container), optional subscription billing (Lemon Squeezy webhook → `users.plan`). Model calls run on each user's own OpenRouter key; nothing is resold.
- **Web frontend** (`web/`): Next.js 16 App Router, TanStack Query + Table 8, dark-mode-first design.
- **Ingestion**: official-API adapters (ATS Direct for Greenhouse / Lever / Ashby / Workable, Remote OK JSON, We Work Remotely RSS) poll sources and land normalized `JobListing` rows in Postgres.
- **LLM pipeline**: ingest → prefilter (LLM drop pass) → score (per-user fit, on the user's own model key) → dashboard triage.
- **Scoring reuse**: Pro users can copy scores from similar donors (profile embedding nearest-neighbour) to save model calls; Plus users shadow-mode test it.

## The high-level loop

| Phase | Input | Output | File |
|-------|-------|--------|------|
| **Ingest** | Source queries (ATS boards, Remote OK, WWR) | Normalized `job_listings` rows | `flows/ingest.py` |
| **Prefilter** | Unscored jobs | LLM pass/fail stamp on `filtered_jobs` | `flows/prefilter.py` |
| **Score** | Job + candidate profile | Per-user `job_scores` + token usage | `flows/score.py`, `core/scoring/per_user.py` |
| **Present** | Scored jobs | Triage UI (sort, archive, apply) | `web/`, `api/routes/jobs.py` |

## Architecture at a glance

```
┌────────────────────────────────────┐
│ Ingestion (official APIs)          │
│ ats_direct + remote_rss            │
└──────────────┬─────────────────────┘
               │ normalized Job rows
               v
        ┌──────────────┐
        │ Prefilter    │ LLM drop pass
        │ (cheap)      │
        └──────────────┘
               │
               v
        ┌──────────────┐
        │ Scoring      │ LLM fit score on
        │ (strong)     │ the user's own key
        └──────────────┘
               │
      ┌────────┴────────┐
      v                 v
   FastAPI           Next.js 16
   (api/)            (web/)
      │                 │
      └────────┬────────┘
               v
          Postgres
          Redis (cache, rate-limit)
          Pgvector (profile similarity)
```

## Key components

- **Ingestion adapters** (`core/sources/{ats_direct,remote_rss}/`): Source-specific clients for public ATS board APIs and published remote-job feeds; no account logins, no browser automation. Ingest flow fans out via `core.sources.registry.get_enabled_adapters(user_id)` to honor per-user toggles.
- **LLM pre-filtering** (`flows/prefilter.py`, `core/filters/llm_prefilter.py`): Quick pass/fail on title + description. Cheap model, drops obvious non-matches into `filtered_jobs` table.
- **Scoring engine** (`flows/score.py`, `core/scoring/engine.py`): Per-user LLM call against `prompts/score_job.md`. Outputs structured JSON (axes: match, penalty, risk, friction, unified; reasoning; tailoring hint). Persists through `core.scoring.per_user.score_and_persist` (donor reuse + token usage); the call runs on the user's own key.
- **Billing** (`core/billing/plans.py`, `core/billing/lemonsqueezy.py`): optional subscription plans; no wallet, no per-call charge. See [Billing](billing.md).
- **Score reuse** (`core/scoring/reuse.py`, `core/scoring/per_user.py`): Pro users get donor short-circuit (profile embedding nearest-neighbour lookup). Plus users shadow-mode test it (LLM runs anyway, delta audited in `score_reuse_audit`).
- **Agent surface** (`core/agents/`): Async coordinator, signal channels, task dispatch. Orchestrates research + triage across HTML extraction, relevance checks, and prioritized scheduling.
- **API** (`api/`): FastAPI app with routes for `/jobs`, `/settings`, `/score`, `/rescore`, admin surfaces. CORS allow-list per `settings.web.public_origin` (prod) or `http://localhost:3000` (dev).
- **Web** (`web/src/app/`): Next.js layout, triage page (`/jobs`), job detail (`/score/[id]`), settings. Responsive design, accessible.

## Users & plans

| Role | Free | Plus | Pro |
|------|------|------|-----|
| **Scoring calls** | 20/day | 100/day | Unlimited |
| **Score reuse** | — | Shadow-mode test | Live short-circuit |
| **Model access** | claude-opus-4-mini | claude-opus-4 | claude-opus-4 + other models |
| **Agent feature** | Limited | Standard | Full |

The **operator** (you) bootstraps the tenant and configures ingest sources and billing.

## Deployment

- **Containers**: FastAPI (`api/`), Next.js (`web/`), Postgres, Redis. Optional Caddy reverse proxy (`deploy/vps/Caddyfile.fragment`).
- **Auth**: GoTrue in-container + JWT bearer token per endpoint (except `/healthz`, `/auth/*`).
- **Admin pipeline**: `api/supervisor.py` auto-cycles ingest (30 min) and score (5 min) for admin user only. MT-231: replica-safe via `pg_try_advisory_lock()`.
- **Background jobs**: RQ-backed agent coordinator + Tavily research budget tracking in Redis.

## Documentation

- **[Getting started](getting-started.md)** — install, configure, bootstrap tenant.
- **[Architecture](architecture.md)** — full component reference, data flow, db schema, request → key check → score path.
- **[Configuration](configuration.md)** — settings schema, env vars, billing, source toggles.
- **[Privacy & data](privacy-and-data.md)** — what stays in-tenant, what goes to LLM.
- **[Operations](operations/)** — deploy, scale, monitor, troubleshoot.
