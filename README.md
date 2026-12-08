# Hireex

![Hireex — evidence-led job matching](docs/assets/hero.svg)

A self-hosted job-search workspace. Hireex collects job postings from public
sources, scores them against your own profile with an AI model you choose, and
keeps your applications, notes, and history in a local database on a server you
control.

Hireex runs as a single container with embedded PostgreSQL 17 (pgvector) and
Redis. It is designed for one person on `localhost` by default, and can be
configured for invite-only multi-user use on a server you operate. It ships no
central service and makes no outbound request at startup.

- License: Apache-2.0
- Python 3.12, FastAPI, PostgreSQL 17 + pgvector, Redis
- Next.js static export served by the same API process
- English, Russian, and Hebrew UI (`/`, `/ru`, `/he`)

## Install

### Requirements

- A running Docker engine (Docker Desktop or Docker Engine) for `amd64` or
  `arm64`
- `curl`
- Enough free disk for the image plus a fresh data volume

### One command

```sh
curl -fsSLO https://raw.githubusercontent.com/sipyourdrink-ltd/hireex-oss/main/install.sh
sh install.sh
```

The installer:

1. refuses an existing container or volume with the same name,
2. pulls (or loads) the image for your platform,
3. optionally verifies a pinned image digest,
4. starts the container on `127.0.0.1:8080` with the named volume
   `hireex-lite-data` mounted at `/data`,
5. waits for `/api/healthz` to report ready and checks that the UI is served,
6. removes the container and volume it created if any step fails.

When it finishes it prints the local URL. Open <http://localhost:8080>.

### Offline install

```sh
HIREEX_ARCHIVE=hireex-lite.tar \
HIREEX_CHECKSUM=<sha256-of-archive> \
sh install.sh
```

The archive platform must match the host, and the checksum is mandatory.

### From source (Docker Compose)

```sh
docker compose -f compose.lite.yml up --build
```

This builds the image locally as `hireex:candidate` and serves
<http://localhost:8080>. The named volume `hireex-lite-data` holds PostgreSQL,
Redis, generated secrets, and per-user settings, so restarts and image upgrades
on the same volume keep your data.

### Installer options

| Variable | Default | Meaning |
|---|---|---|
| `HIREEX_IMAGE` | `ghcr.io/sipyourdrink-ltd/hireex-oss` | Image name |
| `HIREEX_VERSION` | `v0.1.0` | Image tag (ignored with an archive) |
| `HIREEX_PLATFORM` | from `uname -m` | `amd64` or `arm64` |
| `HIREEX_IMAGE_DIGEST` | — | Full platform or multi-arch manifest `sha256:…` digest; when set, it selects the pulled image |
| `HIREEX_REUSE_VOLUME` | `0` | Set to `1` to upgrade/roll back against an existing data volume when no container with the target name exists |
| `HIREEX_ARCHIVE` | — | Local image archive (`.tar`) |
| `HIREEX_CHECKSUM` | — | SHA-256 of the archive |
| `HIREEX_PORT` | `8080` | Host loopback port |
| `HIREEX_CONTAINER` | `hireex` | Container name |
| `HIREEX_VOLUME` | `hireex-lite-data` | Data volume |
| `HIREEX_HEALTH_TIMEOUT` | `180` | Seconds to wait for readiness |

### Upgrade and rollback

Upgrade by replacing the container while keeping the volume:

```sh
docker stop hireex && docker rm hireex
HIREEX_VERSION=<new-tag> HIREEX_REUSE_VOLUME=1 sh install.sh
```

Migrations run at startup, and the process reports ready only after they have
applied. To roll back, stop and remove the container and repeat the install with
the previous tag or, for a pinned release, the previous digest. The volume is
never deleted by these steps. For the image-based production and demo
compositions, `scripts/deploy_hireex.py --rollback` uses the recorded previous
digest; see [docs/release-plan.md](docs/release-plan.md).

## What it does

### Today, jobs, and applications

`/` opens the current decision queue. `/jobs` presents the same records as
cards, a compact list, or a full table with one query model.

- Literal search plus source, work type, location, date, score, status, and
  archive filters; filters are restorable from the URL.
- Minimum and maximum score apply to both the job list and the stats universe.
- Deterministic sorting with stable tie-breaks and bounded pagination.
- Per-user states: open, saved, applied, interview, offer, rejected, skipped,
  and an independent archive.
- Bulk actions and a server-side selection token for “all matching”, plus durable
  undo that survives reload.
- Original-site links never change status by themselves; marking applied is a
  separate explicit action.
- Per-user company blocking.
- Job drawer with description, score, criteria, evidence, posting fields, source
  link, notes, and similar jobs.
- History views (`/history`, `/applied`, `/skipped`, `/rejected`, `/archived`)
  with timestamps, reason, and private note.

### Discovery and sources

`/discovery` and `/ingest` drive one discovery engine shared with the MCP tools
and the scheduler.

- Greenhouse, Lever, Ashby, RemoteOK, SmartRecruiters, Workable, Rippling, and
  Airtable shared-view adapters, off by default.
- Airtable supports pasted CSV from a public shared view and live REST API
  import with an owner-supplied personal access token. Anonymous browser
  extraction is not used: Airtable's robots policy disallows the shared-view
  page, and its signed data policy cannot be obtained without opening it.
- Enablement per source; attribution and polite fetching; robots/refusal
  handling with per-source failure isolation.
- Run states: queued, active, paused, completed, stopped, limit reached, failed.
  Stop, pause, and resume across processes; one active run per user.
- Time, network, and token limits with real consumption, attempt history,
  ordered events, and a live event stream with polling fallback.
- Schedule enablement, cadence, and trigger history.
- Idempotent ingest with canonical deduplication.
- `/agent` covers companies, signals, queries, and probes, with filtered CSV
  exports.
- `/stats` shows score distribution, tier mix, funnel, conversion, activity
  heatmap, and model-cost trends.

### Profile, models, and scoring

`/onboarding` (skippable) and the Settings workbench manage profile data.

- Upload or paste a CV (PDF, DOCX, RTF, MD, TXT), up to six files of 10 MiB each,
  with per-file errors and paste recovery.
- Editable extraction review; drafts survive reload for 24 hours.
- Typed and raw profile editing, import/export, diff, per-user atomic writes, and
  backup.
- Model providers: local Ollama, your own provider key, or none. Keys are
  write-only and never returned, exported, or logged. `none` performs no model
  call.
- Local provider URLs are validated against metadata, link-local, and credential
  abuse; remote base URLs are operator-only.
- Structured scoring with evidence, missing criteria, bonus, reasoning, and a
  documented deterministic unified score with freshness adjustment.
- Eight grounded posting fields with verbatim evidence; user overrides survive a
  rerun.

### Notifications, privacy, and data

- In-app notifications with unread badge, individual and bulk dismissal, an SSE
  stream with polling fallback, and opt-in topics, quiet hours, and digest
  frequency per user.
- `/data` (privacy): full export with secrets redacted, and typed-confirmation
  deletion of all user-owned records while shared job data stays.
- Batched retention maintenance is available from the operator surface.
- E-mail delivery is **not configured** in this build: there is no SMTP
  transport, so login e-mail and e-mailed digests are unavailable and the
  product reports that honestly. See
  [docs/acceptance.md](docs/acceptance.md#g1--no-mail-transport-smtp--magic-link--email-digest).

### Authentication and admin

- Default local mode: a single owner enters without a login, and only loopback
  hosts are accepted.
- Remote mode is invite-only authenticated use: explicit JWT secret, allowed
  hosts, per-user data directory, magic-link or invitation sessions with
  revocation and CSRF protection. Mail transport is required for magic links and
  is not configured here.
- Admin (`/admin`): monitoring, users, sessions, invitations, jobs and discovery
  runs, and audit. Non-admins never see admin chrome.
- Operator (`/operator`): component status and maintenance runs.
- Billing is optional and **off by default**. `/pricing` and `/billing` exist,
  but plans, checkout, portal, top-ups, and referrals activate only when an
  operator configures a payment provider (LemonSqueezy) and publishes plans.
  Nothing charges or invents a price otherwise.

### MCP

`mcp/` exposes loopback-only tools that share the same services as the UI:
`status`, `hardware_check`, `recommend_model`, `pull_model` (with explicit
confirmation), `setup_cv`, `read_settings`, `choose_sources`, and
`start_discovery`. A `start_discovery` call returns the same run id the UI sees.

## Configuration

All settings are read from explicit environment variables; Hireex never loads a
`.env` file.

| Variable | Default | Meaning |
|---|---|---|
| `HIREEX_DATABASE_URL` | `postgresql+asyncpg://hireex@127.0.0.1:5432/hireex` | PostgreSQL |
| `HIREEX_REDIS_URL` | `redis://127.0.0.1:6379/0` | Redis |
| `HIREEX_LOCAL_SINGLE_USER` | `true` | Passwordless local owner mode |
| `HIREEX_ALLOW_REMOTE` | `false` | Remote authenticated mode |
| `HIREEX_ALLOWED_HOSTS` | `localhost,127.0.0.1,::1` | Host allowlist |
| `HIREEX_JWT_SECRET` | — | Required in authenticated mode (≥ 32 chars) |
| `HIREEX_DATA_DIR` | ignored `data/users` in Lite | Per-user settings files |
| `HIREEX_PORT` | `8080` | Container listen port |

Optional billing (inactive unless the provider is fully configured):

`HIREEX_BILLING_PROVIDER`, `HIREEX_BILLING_API_KEY`,
`HIREEX_BILLING_STORE_ID`, `HIREEX_BILLING_WEBHOOK_SECRET`,
`HIREEX_BILLING_TOPUP_CENTS`, `HIREEX_BILLING_REFERRALS`,
`HIREEX_BILLING_REFERRAL_PAYOUT_CENTS`, `HIREEX_BILLING_QUARTERLY`.

In a prebuilt image, secrets for the embedded database, Redis, and JWT are
generated once under `/data/secrets` and reused on later starts. The entrypoint
refuses remote access without authenticated mode and binds every service to
loopback.

## Health and operations

- `GET /healthz` — liveness.
- `GET /api/healthz` — readiness (`migrations`, `database`, `static`). Every UI
  route answers `503` with a refreshing “starting” page until readiness is true.
- Startup applies migrations and verifies the schema and the static export; it
  opens no socket except the configured PostgreSQL connection.
- Container logs never print a connection string or secret.

## Development

```sh
# Backend
uv sync --frozen --extra dev
uv run ruff check app domain tests scripts
uv run mypy app domain
uv run pytest -q

# Frontend
cd web
pnpm install --frozen-lockfile
pnpm lint && pnpm typecheck && pnpm test
pnpm build:static
```

The backend serves `web/out` (or an installed `app/web-dist`) as static files
and exposes `/api/*` from the same process. To run from source, provide a
PostgreSQL and Redis instance through `HIREEX_DATABASE_URL` and
`HIREEX_REDIS_URL`, build the static export, then start the app with the same
factory the entrypoint uses:

```sh
HIREEX_DATABASE_URL=postgresql+asyncpg://… \
HIREEX_REDIS_URL=redis://… \
uv run python - <<'PY'
import os
import uvicorn
from app.config import load_settings
from app.main import create_app

uvicorn.run(create_app(load_settings(os.environ)), host="127.0.0.1", port=8080)
PY
```

PostgreSQL needs the `vector` extension. Redis is part of the bundled Lite
stack and is reported in component status; the discovery event stream itself
reads ordered events from the database.

### Image and installer checks

```sh
docker build -t hireex:candidate .
sh scripts/lite_smoke.sh hireex:candidate linux/amd64
```

CI builds and smoke-tests both `linux/amd64` and `linux/arm64` on a fresh volume
without pushing any image (`.github/workflows/image.yml`).

## Project layout

```
app/            FastAPI application: routes, services, persistence, tables
domain/         Pure domain logic: queries, scoring, sources, dedup, run state
mcp/            Loopback-only MCP server and tools
migrations/     Alembic migrations
web/            Next.js app, static export, and tests
deploy/         Lite entrypoint, production/demo compositions, Caddyfile
scripts/        Image smoke test, deploy wrapper, clean-room scanner
install.sh      One-command Lite installer
docs/           Acceptance checklist, parity matrix, legal drafts, release plan
```

## Documentation

- [Acceptance checklist](docs/acceptance.md) — parity matrix to implemented
  surface, with not-configured integrations called out.
- [Release plan](docs/release-plan.md) — staged local, image, demo, and
  production rollout with rollback and the publication gate.
- [Privacy policy](docs/legal/privacy.md) and [Terms of use](docs/legal/terms.md)
  — served at `/legal/privacy` and `/legal/terms` when built.

## Status

This tree is a clean-room rebuild in progress. Backend, frontend, and migration
suites, the image build, and the Lite installer are implemented and exercised in
CI. Remote e-mail login, a configured payment provider, and the demo runtime
masking are not configured; see the confirmed gaps in
[docs/acceptance.md](docs/acceptance.md#confirmed-gaps).
