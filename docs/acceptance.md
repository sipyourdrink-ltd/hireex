# Hireex acceptance checklist

Each ID maps a capability to its implementation in this source tree.
Record test results against the candidate SHA and image digests using the
[release plan](release-plan.md). The checklist alone cannot establish a
live integration, published artifact or deployment.

Use these four states when recording results.

- **Covered** — the surface exists and an automated check for that behavior is
  present in `tests/`, `web/tests/` or `web/e2e/`. See
  [How to verify](#how-to-verify) for commands.
- **Partial** — see [Confirmed gaps](#confirmed-gaps) for remaining work
  or checks.
- **Not configured** — the behavior needs an operator-provided integration,
  such as SMTP, which is off by default.
- **External** — requires a separately authorized deployment and checks
  from outside the host.

## How to verify

Start at the repository root. Configure [disposable test services](../tests/README.md#test-services)
for pytest. For the separate migration check, set `HIREEX_TEST_DATABASE_URL`
to a fresh PostgreSQL 17 test database after pytest has finished.
Run the installer on an isolated test host
with `HIREEX_IMAGE_DIGEST` set to the candidate digest.

```sh
# Backend lint, types and tests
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

# Frontend, then the separate browser suite with Playwright browsers installed
(cd web && pnpm install --frozen-lockfile && pnpm lint && pnpm typecheck \
  && pnpm build:static && pnpm test)
(cd web && pnpm test:e2e)

# Native amd64 example. Repeat on an ARM host with linux/arm64.
docker build -t hireex:candidate .
sh scripts/lite_smoke.sh hireex:candidate linux/amd64

# Installer against a pinned digest
HIREEX_IMAGE_DIGEST="${HIREEX_IMAGE_DIGEST:?set the candidate digest}" sh install.sh
curl -fsS http://127.0.0.1:8080/api/healthz   # {"status":"ready","ready":true,...}
```

`.github/workflows/ci.yml` defines backend, migration, frontend and provenance
jobs. Frontend CI runs the unit tests. Record the browser suite separately.
`.github/workflows/image.yml` builds and smoke-tests `linux/amd64` and
`linux/arm64` without pushing. Its pull request trigger has path filters.

## Product shell

| ID | Implemented surface | Receipt | Status |
|---|---|---|---|
| SH-01 | App shell with rail, header, account and health indicators | `web/components/app-shell.tsx`, `web/components/navigation.ts`, `web/app/(localized)/[lang]/layout.tsx` | Covered |
| SH-02 | Mobile drawer with focus trap, Escape, backdrop, scroll lock | `web/components/app-shell.tsx`, `web/e2e/shell.spec.ts` | Covered |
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
| DIS-01 | One discovery engine for UI and MCP, at most one queued, active or paused run per user | `app/services/discovery.py`, `/api/discovery/runs`, `mcp/tools.py` | Covered |
| DIS-02 | Run states, actor and lease recovery | `domain/run_state.py`, `/api/discovery/runs/{run_id}/{pause,resume,stop}` | Covered |
| DIS-03 | Time/network/token bounds | `app/services/discovery.py`, `web/components/discovery.tsx` | Covered |
| DIS-04 | Attempt history, ordered events, Logs view | `/api/discovery/runs`, `/api/discovery/runs/{run_id}/events`, `web/components/discovery.tsx` | Covered |
| DIS-05 | Ordered event stream with cursor replay and polling fallback | `/api/discovery/runs/{run_id}/events/stream` (SSE), `/api/discovery/runs/{run_id}/events`, `tests/test_discovery_event_stream.py` | Covered |
| DIS-06 | Schedule enable/cadence/trigger history | `/api/discovery/schedule`, `/api/discovery/schedule/triggers`, `app/services/scheduler.py` | Covered |
| DIS-07 | [Registered adapters](ingestion.md), off by default, with availability and board type | `domain/sources/registry.py`, `app/routes/settings.py`, `/api/sources` | Covered |
| DIS-08 | Robots/refusal semantics, per-source isolation | `domain/sources/base.py`, `app/services/discovery.py` | Covered |
| DIS-09 | Idempotent ingest and dedup | `app/services/ingest.py`, `/api/ingest/run`, `domain/jobs.py` | Covered |
| DIS-10 | Companies, signals, queries, probes, hunts | `/api/agent/{companies,signals,queries,probes,hunts}` | Covered |
| DIS-11 | Filtered CSV exports | `/api/agent/{queries,probes,signals}/export.csv`, `/api/agent/hunts/{run_id}/results/export.csv` | Covered |
| PROC-01 | Ingest/score process controls | `/api/ingest/run`, `/api/jobs/score`, `web/components/stats.tsx`, `web/app/(en)/{ingest,score}/page.tsx` | Covered |
| STAT-01 | Stats dashboards | `/api/stats`, `web/components/stats.tsx`, `web/app/(en)/stats/page.tsx` | Covered |

## Profile, models, scoring

| ID | Implemented surface | Receipt | Status |
|---|---|---|---|
| PROF-01 | Typed/raw profile, import/export/backup | `/api/profile`, `/api/settings/profile`, `/api/settings/profile/{import,export,backup}`, `app/routes/profile.py` | Covered |
| PROF-02 | Extraction limits and commit | `/api/profile/import/{extract,commit}`, `app/routes/profile_import.py`, `app/profile_store.py` | Covered |
| LLM-01 | Local, remote or no model, model list and test | `/api/llm/settings`, `/api/llm/models`, `/api/llm/test`, `domain/llm.py` | Covered |
| LLM-02 | Local URL and DNS/IP validation, HTTPS for custom endpoints in authenticated mode | `domain/llm.py`, `app/routes/llm.py`, `/api/llm/settings` | Covered |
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
| PRIV-01 | Per-user export with row limits and redacted secrets | `/api/privacy/export`, `app/services/privacy.py` | Covered |
| PRIV-02 | Typed confirmation and report of deleted and retained data | `/api/privacy/account`, `web/components/privacy.tsx` | Covered |
| PRIV-03 | Batched retention and maintenance | `/api/operator/maintenance/run`, `app/services/maintenance.py` | Covered |
| MCP-01 | `status`, `hardware_check`, `recommend_model`, `pull_model`, `setup_cv`, `read_settings`, `choose_sources`, `start_discovery` over loopback | `mcp/tools.py`, `mcp/server.py` | Covered |
| MCP-02 | CV setup only under approved local processing | `mcp/tools.py` (`setup_cv`), `/api/llm/settings` | Covered |

## Authentication, admin, commercial integration, packaging

| ID | Implemented surface | Receipt | Status |
|---|---|---|---|
| AUTH-01 | Local owner upsert, Host allowlist, active boot checks | `app/auth.py`, `app/middleware.py`, `app/config.py` (`Settings.validate_for_startup`) | Covered |
| AUTH-02 | Sessions, revocation, CSRF, roles, invitation acceptance | `/api/auth/{logout,magic-link/consume,invitations/accept}`, `/api/admin/sessions/{session_id}/revoke`, `app/routes/auth.py` | Partial — magic-link e-mail **not configured** (G1) |
| ADMIN-01 | Monitoring and KPIs | `web/components/admin.tsx`, `/api/admin/monitoring`, `/api/operator/status` | Covered |
| ADMIN-02 | Users search/filter/state/purge, invitations, audited sessions | `/api/admin/users`, `/api/admin/users/{user_id}/{state,purge}`, `/api/admin/invitations`, `/api/admin/audit` | Partial — no impersonation surface (G4) |
| ADMIN-03 | Jobs browser, run control, audit | `/api/admin/jobs`, `/api/admin/discovery/runs`, `web/app/(en)/legal/[document]/page.tsx`, `web/app/(en)/operator/page.tsx` | Partial — no admin docs panel (G4) |
| ADMIN-04 | Admin stop of any run with audit | `/api/admin/discovery/runs/{run_id}/stop`, `app/services/admin.py` | Covered |
| PKG-01 | One-command installer, readiness gate, no outbound traffic on fresh default startup | `install.sh`, `compose.lite.yml`, `Dockerfile`, `deploy/lite/entrypoint.sh`, `/api/healthz` | Partial — verify startup network behavior separately in R1 (G5) |
| PKG-02 | Restart, upgrade and recovery on a persistent volume | `install.sh`, `deploy/lite/entrypoint.sh` (`/data`), `scripts/deploy_hireex.py --rollback` | Partial — restart health has a smoke test. Verify persistence and recovery in R1 and R8 (G5) |
| PKG-03 | amd64 and arm64 images on the accepted SHA | `.github/workflows/image.yml`, `scripts/lite_smoke.sh`, `.github/workflows/release.yml` | Covered for build and smoke (R2). Record release digests in R3 and public availability in R7 (G5) |
| QA-01 | Keyboard, a11y, 320/375 px, themes, EN/RU/HE | `web/e2e/` (Playwright + axe) | Covered — see [G6](#confirmed-gaps) |
| QA-02 | Clean-room provenance and standard suites | `scripts/check_clean_room.py`, `docs/clean-room-manifest.json`, CI `provenance` job | Covered |
| DEP-01 | Production and isolated demo compositions | `deploy/{production,demo}.yml`, `deploy/Caddyfile`, `scripts/deploy_hireex.py` | **External** — demo runtime implemented (G3). Verify demo isolation and restart in R4–R5 and production in R6 |

## Confirmed gaps

### G1 — SMTP requires explicit operator configuration

- `app/services/mail.py` implements bounded `smtps://` and `smtp://` + STARTTLS
  delivery. Outside demo mode, `app/main.py` installs it when
  `HIREEX_SMTP_URL` and `HIREEX_SMTP_FROM` are both configured.
  `tests/test_mail.py` checks delivery and redaction of credentials and
  message bodies with a fake transport.
- Magic-link requests return `409` in local single-user mode and `503`
  in authenticated mode without a mailer. Demo mode blocks those requests
  and never installs the mailer.
- Magic links and opt-in e-mail notifications are therefore implemented, but
  production use still needs an actual SMTP account, delivery verification and
  the production rollout gate. No successful live e-mail delivery is claimed.

### G2 — Payment removal complete

- The Lite application has no payment routes. Migration `0020_drop_billing`
  drops the billing tables.
- `tests/test_demo.py::test_no_payment_routes_are_registered` checks that no
  payment route is registered. Local users can disable AI, choose a local
  model or configure their own remote provider.

### G3 — Demo runtime and deployment checks

- `HIREEX_DEMO_MODE=true` requires authenticated remote mode and a seed
  directory (`app/config.py`). `app/demo.py` and `DemoGuardMiddleware` in
  `app/main.py` block source collection, provider configuration, invitations,
  profile and settings changes, and account deletion. Demo has no SMTP mailer.
- `HIREEX_DEMO_SEED` loads only explicitly synthetic postings after migrations at
  startup. The import uses stable keys and runs offline. Failed seeding
  blocks readiness. Demo mode rejects `HIREEX_DEMO_RESET_ON_START=true`.
- `tests/test_demo.py` exercises allowed and blocked requests and seed
  validation with synthetic fixtures. Verify repeat imports on restart and
  record deployment checks separately for the candidate image.

### G4 — Admin surface narrower than ADMIN-02/03

- Implemented admin tabs: Monitoring, Users, Sessions, Invitations, Jobs &
  discovery, Audit (`web/components/admin.tsx`).
- User mutations: state (`deactivate`/`restore`), purge, session revocation.
  No impersonation endpoint or UI exists.
- There is no admin UI panel for docs. Legal documents are served at
  `/legal/[document]`; operations status is at `/operator`.

### G5 — Packaging evidence boundary

- The image workflow builds both architectures without pushing.
  `scripts/lite_smoke.sh` checks readiness, static assets, an API call,
  restart health, demo fixtures, logs and invalid configuration refusal.
- R1 checks startup network behavior and persistence across restarts
  and upgrades. R8 requires a compatible backup and a recovery rehearsal.
  Record each separately from restart health.
- The release workflow can push to GHCR on a published release (R3).
  R4–R5 cover demo verification and R6 covers production. R7 requires
  owner approval and an anonymous check of the exact public artifact.
  Keep the results for each stage with the candidate SHA and digests.

### G6 — UX breadth claims need runtime receipts

- SH-08, JOB-16, and QA-01 describe state coverage, keyboard, screen-reader,
  mobile width, RTL, and contrast acceptance. The components and Playwright/axe
  tests exist, but this checklist does not include a recorded browser pass for
  every state in every locale. Record tested combinations, gaps and
  results for each candidate.

## Not claimed here

- Any domain, TLS certificate, registry namespace, or public repository.
- Successful checkout, real payments, or measured margins.
- Sent e-mail of any kind.
- Performance or Lighthouse scores.
