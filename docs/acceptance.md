# Hireex acceptance checklist

Black-box acceptance for the clean-room build. Each row maps one ID from
`docs/superpowers/specs/2026-12-07-hireex-parity-matrix.md` to the surface that
actually implements it in this tree: an HTTP route under `app/routes/`, a page
under `web/app/`, the installer, or the image entrypoint.

This document deliberately separates four states. A row is never marked done
because a file exists.

- **Covered** — the surface exists and an automated check for that behavior is
  present in `tests/` or `web/tests/`. Reproduce it with the commands in
  [How to verify](#how-to-verify); do not read "covered" as "the suite passed on
  your machine".
- **Partial** — part of the matrix behavior is implemented, the rest is listed
  under [Confirmed gaps](#confirmed-gaps).
- **Not configured** — the behavior depends on an operator-provided integration
  (mail transport, payment provider) that this repository does not ship turned
  on. The product reports that state honestly instead of pretending success.
- **External** — requires a separately authorized deploy and off-box checks.
  Nothing in this repository performs it.

Statuses below were taken by reading the tree on the date of this file. They are
not runtime observations of a full suite unless a command in
[How to verify](#how-to-verify) is quoted.

## How to verify

All commands run from the repository root.

```sh
# Backend lint, types, tests (no external services needed for most tests)
uv sync --frozen --extra dev
uv run ruff check app domain tests scripts
uv run mypy app domain
uv run --frozen pytest -q

# Migrations on a fresh PostgreSQL 17
uv run python - <<'PY'
import asyncio, os
from app.db import upgrade_head
asyncio.run(upgrade_head(os.environ["HIREEX_TEST_DATABASE_URL"]))
PY

# Frontend
cd web && pnpm install --frozen-lockfile && pnpm lint && pnpm typecheck \
  && pnpm test && pnpm build:static && cd ..

# Image build + real boot smoke (both architectures)
docker build -t hireex:candidate .
sh scripts/lite_smoke.sh hireex:candidate linux/amd64

# Installer against a pinned digest
HIREEX_IMAGE_DIGEST=sha256:<digest> sh install.sh
curl -fsS http://127.0.0.1:8080/api/healthz   # {"status":"ready","ready":true,...}
```

CI runs the backend, migration, frontend, provenance, and image jobs in
`.github/workflows/ci.yml` and `.github/workflows/image.yml`. The image workflow
builds both `linux/amd64` and `linux/arm64` and smoke-tests each on a fresh
volume; it never pushes.

## Product shell

| ID | Implemented surface | Receipt | Status |
|---|---|---|---|
| SH-01 | App shell with rail, header, account and health indicators | `web/components/app-shell.tsx`, `web/components/navigation.ts`, `web/app/(localized)/[lang]/layout` | Covered |
| SH-02 | Mobile drawer with focus trap, Escape, backdrop, scroll lock | `web/components/app-shell.tsx`, `web/tests` | Covered |
| SH-03 | Theme provider with light/dark/system and reset | `web/components/app-shell.tsx` (`next-themes`), `web/components/ui` | Covered |
| SH-04 | EN/RU/HE routes and locale messages, first-byte `lang` on Hebrew pages | `web/app/(localized)/[lang]/**`, `web/messages/{en,ru,he}.json`, `web/messages/lanes/*.json`, `web/i18n.ts` | Covered |
| SH-05 | Command palette with grouped commands | `web/components/command-palette.tsx` | Covered |
| SH-06 | Shortcut map | `web/components/command-palette.tsx`, `web/components/app-shell.tsx` | Covered |
| SH-07 | Toasts, dialogs, sheets, menus, tabs from Radix primitives | `web/components/ui/**`, `web/components/app-shell.tsx` | Covered |
| SH-08 | Loading/empty/error states per surface | Each lane component plus `web/components/ui` | Partial — see [Gaps G6](#confirmed-gaps) |

## First run, home, history, account

| ID | Implemented surface | Receipt | Status |
|---|---|---|---|
| ON-01 | Skippable onboarding (profile, sources, AI) | `web/components/onboarding.tsx`, `app/routes/onboarding.py` (`/api/onboarding/{draft,extract,commit,skip,reset}`) | Covered |
| ON-02 | Upload/paste extraction with per-file limits and paste recovery | `app/routes/onboarding.py`, `domain/extract.py`, `domain/onboarding.py` | Covered |
| ON-03 | Editable extraction review and 24 h per-user draft | `app/routes/onboarding.py`, `web/components/onboarding.tsx` | Covered |
| ON-04 | Local owner enters without login; authenticated mode uses real sessions | `app/auth.py` (`identity`, `auth_mode`), `app/routes/auth.py` | Covered |
| HOME-01 | Today page with decision queue | `web/components/home.tsx`, `web/app/(en)/page.tsx`, `app/routes/jobs.py` (`/api/jobs/digest`) | Covered |
| HIST-01 | History tabs and legacy status routes | `web/app/(en)/history/page.tsx`, `web/app/(localized)/[lang]/[status]/page.tsx`, `web/app/(en)/{applied,skipped,rejected,archived}/page.tsx` | Covered |
| ACC-01 | Account profile, language/timezone, privacy, sign-out | `web/app/(en)/account/page.tsx`, `web/components/privacy.tsx`, `app/routes/account.py` | Covered |

## Jobs, triage, applications

| ID | Implemented surface | Receipt | Status |
|---|---|---|---|
| JOB-01 | Card/list/table presentations over one query | `web/components/jobs-page.tsx`, `web/components/jobs-table.tsx`, `app/routes/jobs.py` (`/api/jobs`) | Covered |
| JOB-02 | Search and facets | `/api/jobs`, `/api/jobs/facets`, `domain/job_query.py` | Covered |
| JOB-03 | Score min/max on list and stats | `/api/jobs`, `/api/jobs/stats`, `domain/job_query.py` | Covered |
| JOB-04 | Deterministic sort and bounded pagination | `domain/job_query.py`, `/api/jobs` | Covered |
| JOB-05 | Sticky table, tri-state sort, persistence | `web/components/jobs-table.tsx` | Covered |
| JOB-06 | Per-user actions and archive | `/api/jobs/actions`, `/api/jobs/{job_id}/action`, `/api/jobs/{job_id}/archive`, `/api/companies/block` | Covered |
| JOB-07 | Bulk bar across presentations | `/api/jobs/actions/bulk`, `/api/jobs/archive/bulk` | Covered |
| JOB-08 | All-matching selection token | `/api/jobs/selection`, `app/services/selection.py` | Covered |
| JOB-09 | Durable undo | `/api/jobs/undo`, `domain/undo.py`, `app/services/actions.py` | Covered |
| JOB-10 | Original-site link and explicit mark-applied | `/api/jobs/{job_id}/action`, `web/components/job-drawer.tsx` | Covered |
| JOB-11 | Per-user company block | `/api/companies/block`, `app/services/actions.py` | Covered |
| JOB-12 | Job drawer with score, evidence, fields, similar jobs | `/api/jobs/{job_id}`, `/api/jobs/{job_id}/posting-fields`, `web/components/job-drawer.tsx` | Covered |
| JOB-13 | Status views with reason and private note | `/api/jobs/{job_id}/note`, `/api/jobs/{job_id}/history`, history pages | Covered |
| JOB-14 | Saved views and fit feedback | `/api/saved-views`, `/api/privacy/feedback` | Covered |
| JOB-15 | Rescore one/selected and pipeline score | `/api/jobs/{job_id}/score`, `/api/jobs/score`, `app/services/scoring.py` | Covered |
| JOB-16 | Accessible chips/listboxes and translations | `web/components/jobs-page.tsx`, `web/messages` | Partial — see [Gaps G6](#confirmed-gaps) |

## Discovery, sources, agent data

| ID | Implemented surface | Receipt | Status |
|---|---|---|---|
| DIS-01 | One discovery engine for UI and MCP; one active run | `app/services/discovery.py`, `/api/discovery/runs`, `mcp/tools.py` | Covered |
| DIS-02 | Run states, actor and lease recovery | `domain/run_state.py`, `/api/discovery/runs/{run_id}/{pause,resume,stop}` | Covered |
| DIS-03 | Time/network/token bounds | `app/services/discovery.py`, `web/components/discovery.tsx` | Covered |
| DIS-04 | Attempt history, ordered events, Logs view | `/api/discovery/runs`, `/api/discovery/runs/{run_id}/events`, `web/components/discovery.tsx` | Covered |
| DIS-05 | Event stream with polling fallback | `/api/discovery/runs/{run_id}/events/stream` (SSE), `/api/discovery/runs/{run_id}/events` | Covered |
| DIS-06 | Schedule enable/cadence/trigger history | `/api/discovery/schedule`, `/api/discovery/schedule/triggers`, `app/services/scheduler.py` | Covered |
| DIS-07 | Greenhouse/Lever/Ashby/RemoteOK adapters, off by default | `domain/sources/{ats,remoteok}.py`, `app/routes/setup.py` (`AVAILABLE_SOURCES`), `/api/sources` | Covered |
| DIS-08 | Robots/refusal semantics, per-source isolation | `domain/sources/base.py`, `app/services/discovery.py` | Covered |
| DIS-09 | Idempotent ingest and dedup | `app/services/ingest.py`, `/api/ingest/run`, `domain/dedup.py` | Covered |
| DIS-10 | Companies, signals, queries, probes, hunts | `/api/agent/{companies,signals,queries,probes,hunts}` | Covered |
| DIS-11 | Filtered CSV exports | `/api/agent/{queries,probes,signals}/export.csv`, `/api/agent/hunts/{run_id}/results/export.csv` | Covered |
| PROC-01 | Ingest/score process controls | `/api/ingest/run`, `/api/jobs/score`, `web/components/discovery.tsx`, `web/app/(en)/ingest/page.tsx`, `score/page.tsx` | Covered |
| STAT-01 | Stats dashboards | `/api/stats`, `web/components/stats.tsx`, `web/app/(en)/stats/page.tsx` | Covered |

## Profile, models, scoring

| ID | Implemented surface | Receipt | Status |
|---|---|---|---|
| PROF-01 | Typed/raw profile, import/export/backup | `/api/profile`, `/api/settings/profile`, `/api/settings/profile/{import,export,backup}`, `app/routes/profile_import.py` | Covered |
| PROF-02 | Extraction limits and commit | `/api/profile/import/{extract,commit}`, `app/profile_store.py` | Covered |
| LLM-01 | Ollama / own-key / none, model list and test | `/api/llm/settings`, `/api/llm/models`, `/api/llm/test`, `domain/llm.py` | Covered |
| LLM-02 | Local URL and DNS/IP validation, operator-only remote base | `domain/llm.py`, `/api/llm/settings` | Covered |
| LLM-03 | Local chat with explicit context window and usage | `domain/llm.py`, `app/services/scoring.py` | Covered |
| SCORE-01 | Structured score parse and evidence | `domain/scoring.py`, `/api/jobs/{job_id}/score` | Covered |
| SCORE-02 | Deterministic unified score and freshness | `domain/scoring.py` | Covered |
| SCORE-03 | Rescore claims, per-user cache, receipts | `app/services/scoring.py`, `/api/jobs/score` | Covered |
| STRUCT-01 | Eight grounded posting fields with overrides | `/api/jobs/{job_id}/posting-fields`, `/api/jobs/{job_id}/posting-fields/overrides`, `domain/posting_fields.py` | Covered |
| STRUCT-02 | Structuring from posting text only, token accounting | `domain/posting_fields.py`, `app/services/discovery.py` | Covered |

## Settings, notifications, privacy, MCP

| ID | Implemented surface | Receipt | Status |
|---|---|---|---|
| SET-01 | Scoring, Sources, AI, Automation, Preferences with deep links | `web/components/settings-workbench.tsx`, `/api/settings`, `/api/settings/profile`, `/api/sources`, `/api/llm/settings` | Covered |
| SET-02 | Settings search over real controls | `web/components/settings-workbench.tsx`, `web/components/command-palette.tsx` | Covered |
| SET-03 | Source grid, followed companies/keywords, model forms, dedup threshold | `/api/settings`, `/api/sources`, `/api/agent/signals` | Covered |
| SET-04 | Reset-to-default and danger zone | `/api/settings`, `/api/settings/profile/import` | Covered |
| NOT-01 | In-app list, unread badge, dismissal, SSE and polling | `/api/notifications`, `/api/notifications/{unread-count,stream,read-all,dismiss-all}`, `web/components/notifications.tsx` | Covered |
| NOT-02 | Opt-in topics, quiet hours, digest, signed unsubscribe | `/api/notifications/settings`, `/api/notifications/unsubscribe`, `app/services/notifications.py` | Partial — email delivery **not configured** (G1) |
| PRIV-01 | Full export with redacted secrets | `/api/privacy/export`, `app/services/privacy.py` | Covered |
| PRIV-02 | Typed-confirmation deletion | `/api/privacy/account`, `web/components/privacy.tsx` | Covered |
| PRIV-03 | Batched retention and maintenance | `/api/operator/maintenance/run`, `app/services/maintenance.py` | Covered |
| MCP-01 | `status`, `hardware_check`, `recommend_model`, `pull_model`, `setup_cv`, `read_settings`, `choose_sources`, `start_discovery` over loopback | `mcp/tools.py`, `mcp/server.py` | Covered |
| MCP-02 | CV setup only under approved local processing | `mcp/tools.py` (`setup_cv`), `/api/llm/settings` | Covered |

## Authentication, admin, commercial integration, packaging

| ID | Implemented surface | Receipt | Status |
|---|---|---|---|
| AUTH-01 | Local owner upsert, Host allowlist, active boot checks | `app/auth.py`, `app/middleware.py`, `app/config.py` (`Settings.validate_for_startup`) | Covered |
| AUTH-02 | Sessions, revocation, CSRF, roles, invitation acceptance | `/api/auth/{logout,magic-link/consume,invitations/accept}`, `/api/admin/sessions/{id}/revoke`, `app/routes/auth.py` | Partial — magic-link e-mail **not configured** (G1) |
| ADMIN-01 | Monitoring and KPIs | `web/components/admin.tsx`, `/api/admin/monitoring`, `/api/operator/status` | Covered |
| ADMIN-02 | Users search/filter/state/purge, invitations, audited sessions | `/api/admin/users`, `/api/admin/users/{id}/{state,purge}`, `/api/admin/invitations`, `/api/admin/audit` | Partial — no impersonation surface (G4) |
| ADMIN-03 | Jobs browser, run control, audit; pricing/webhooks/plans APIs | `/api/admin/jobs`, `/api/admin/discovery/runs`, `/api/admin/billing/{plans,webhooks}`, `/api/pricing`, `web/app/(en)/legal/[document]/page.tsx`, `web/app/(en)/operator/page.tsx` | Partial — no admin plans/webhooks/docs panels (G4) |
| ADMIN-04 | Admin stop of any run with audit | `/api/admin/discovery/runs/{run_id}/stop`, `app/services/admin.py` | Covered |
| BILL-01 | Plans, entitlements, wallet, signed webhooks, referrals | `/api/billing/*`, `/api/admin/billing/*`, `app/services/billing.py` | **Not configured** (G2) — provider defaults to `none` |
| BILL-02 | Honest pricing only when configured | `/api/pricing`, `web/app/(en)/pricing/page.tsx` | **Not configured** (G2) — empty until operator publishes plans |
| PKG-01 | One-command installer, readiness gate, no startup outbound | `install.sh`, `compose.lite.yml`, `Dockerfile`, `deploy/lite/entrypoint.sh`, `/api/healthz` | Covered |
| PKG-02 | Data survives restart/upgrade on one volume; rollback | `install.sh` (named volume), `deploy/lite/entrypoint.sh` (`/data`), `scripts/deploy_hireex.py --rollback` | Covered for restart; upgrade/rollback receipts are release-time (R3–R5) |
| PKG-03 | amd64 and arm64 images on the accepted SHA | `.github/workflows/image.yml`, `scripts/lite_smoke.sh` | Built and smoked in CI; **no image is published** until the release gate (R5) |
| QA-01 | Keyboard, a11y, 320/375 px, themes, EN/RU/HE | `web/tests/**` (Playwright + axe) | Covered — see [G6](#confirmed-gaps) |
| QA-02 | Clean-room provenance and standard suites | `scripts/check_clean_room.py`, `docs/clean-room-manifest.json`, CI `provenance` job | Covered |
| DEP-01 | Production and isolated demo compositions | `deploy/{production,demo}.yml`, `deploy/Caddyfile`, `scripts/deploy_hireex.py` | **External** — not deployed; demo runtime flags **not implemented** (G3) |

## Confirmed gaps

These are confirmed by reading the tree. They are not aspirations.

### G1 — No mail transport (SMTP / magic link / email digest)

- `app/routes/auth.py:84` requires `request.app.state.mailer`; nothing in
  `app/main.py`, `app/worker.py`, or the entrypoint ever installs one. A login
  request therefore answers `503 "email delivery is not configured"`.
- `app/services/notifications.py:391` (`email_configured`) is true only when a
  sender was injected. `/api/notifications/email-status` truthfully reports
  `"unavailable"`.
- Consequence: passwordless e-mail login (AUTH-02) and any e-mailed digest or
  unsubscribe link (NOT-02) are **not configured**, never "done". Invitation
  acceptance does work: `POST /api/admin/invitations` returns a token and
  `accept_path` for the admin to deliver out of band.
- Contract mismatch to resolve before production: `deploy/production.yml`
  requires `HIREEX_SMTP_URL` / `HIREEX_SMTP_FROM`, but the application never
  reads those variables. The wrapper validates them; the runtime does not use
  them.

### G2 — Billing / LemonSqueezy is off by default

- `BillingConfig` defaults to `provider="none"`; `configured` is false without a
  webhook secret, and LemonSqueezy additionally needs `HIREEX_BILLING_API_KEY`
  and `HIREEX_BILLING_STORE_ID`.
- `/api/pricing` returns no plans until an operator publishes them; checkout,
  portal, and top-up answer `404 "billing is not configured"`. No charge, margin,
  or checkout-success claim is made anywhere.
- The signed-webhook and fake-provider paths are covered by `tests/test_billing.py`.

### G3 — Demo mode flags are not implemented in the app

- `HIREEX_DEMO_MODE`, `HIREEX_DEMO_SEED`, and `HIREEX_DEMO_RESET_ON_START` are
  declared in `deploy/demo.yml` and validated by `scripts/deploy_hireex.py`, but
  no module under `app/` or `domain/` reads them.
- So the isolated demo composition exists and the wrapper refuses demo secrets,
  yet the promised runtime masking (disabled billing/provider/destructive
  mutations) and explicit seed reset are not yet implemented. DEP-01 stays
  external and incomplete.

### G4 — Admin surface narrower than ADMIN-02/03

- Implemented admin tabs: Monitoring, Users, Sessions, Invitations, Jobs &
  discovery, Audit (`web/components/admin.tsx:2034`).
- User mutations: state (`deactivate`/`restore`), purge, session revocation.
  No impersonation endpoint or UI exists.
- Billing plans and webhook inspection exist as APIs only
  (`/api/admin/billing/plans`, `/api/admin/billing/webhooks`); there is no admin
  UI panel for plans, pricing, webhooks, or docs. Legal documents are served at
  `/legal/[document]`; operations status is at `/operator`.

### G5 — Packaging evidence boundary

- The image workflow builds both architectures and runs
  `scripts/lite_smoke.sh` (readiness, static asset, one API call, no
  connection string in logs, invalid-config refusal), but it does not push.
- No GHCR image, digest, or `hireex.ai` / `demo.hireex.ai` deployment is claimed
  here. Those are release-plan steps R5–R7 and require explicit owner approval.

### G6 — UX breadth claims need runtime receipts

- SH-08, JOB-16, and QA-01 describe state coverage, keyboard, screen-reader,
  mobile width, RTL, and contrast acceptance. The components and Playwright/axe
  tests exist, but this checklist does not include a recorded browser pass for
  every state in every locale. Treat them as covered-by-test, pending the
  Task 52 GREEN run.

## Not claimed here

- Any domain, TLS certificate, registry namespace, or public repository.
- Successful checkout, real payments, or measured margins.
- Sent e-mail of any kind.
- Performance or Lighthouse scores.
