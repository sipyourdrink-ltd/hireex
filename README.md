# Hireex

![Hireex — local job-search workspace](docs/assets/hero.svg)

Hireex is a small local workspace for keeping a job search in order. It collects postings from public sources, scores them against your own profile with an AI model you choose, and keeps your applications, notes, and history in a local database on a machine you control.

It will not find you a job. It will only help you keep track of the ones that did not answer.

There is no central operator collecting CVs. Your CV, profile, and views are stored locally, and the AI, if you use one, is one you pick. A local or free model can cost nothing. A paid model costs what its provider charges, on your own account, and only if you choose to use it.

Hireex runs as a single container with embedded PostgreSQL 17 (pgvector) and Redis. By default it is for one person on `localhost`, with no login and no external setup. Invite-only multi-user use on a server you operate is possible, but it is not the default and needs more careful setup.

- License: Apache-2.0 (see [LICENSE](LICENSE))
- Python 3.12, FastAPI, PostgreSQL 17 + pgvector, Redis
- Next.js static export served by the same API process
- English, Russian, and Hebrew UI (`/`, `/ru`, `/he`)

> **Release status (read this before installing).** A release is tagged, but publishing the image to the registry is in progress and is not yet confirmed. Do not expect the one-command pull below to succeed until that is confirmed; if it fails, build from source instead. Nothing below claims a successful install until the published image is confirmed.

## What it does

### Jobs and applications

`/` opens the decision queue. `/jobs` shows the same records as cards, a compact list, or a table.

- Literal search plus source, work type, location, date, score, status, and archive filters; filters live in the URL so a view can be restored.
- Minimum and maximum score apply to the job list and the stats.
- Per-user states: open, saved, applied, interview, offer, rejected, skipped, and an independent archive. Bulk actions, “all matching” selection, and undo that survives reload.
- Original-site links never change status by themselves; marking applied is a separate, explicit action. Per-user company blocking.
- Job drawer with description, score, criteria, evidence, posting fields, source link, notes, and similar jobs.
- History views (`/history`, `/applied`, `/skipped`, `/rejected`, `/archived`) with timestamps, reason, and private note.

### Discovery and sources

`/discovery` and `/ingest` drive one discovery engine shared with the MCP tools and the scheduler.

- Supported sources: Greenhouse, Lever, Ashby, RemoteOK, SmartRecruiters, Workable, Rippling, and Airtable. Every source is off by default; enable the ones you want in settings.
- Airtable works from pasted CSV of a public shared view and from live REST import with your own token. It does not scrape a shared-view page anonymously, because that site’s robots policy disallows it.
- Polite fetching with attribution, robots/refusal handling, and per-source failure isolation: one failing source does not stop the others.
- Run states (queued, active, paused, completed, stopped, limit reached, failed), with stop, pause, and resume; one active run per user. Time, network, and token limits, ordered events, live stream with polling fallback, optional schedules, idempotent ingest with deduplication.
- `/stats` shows score distribution, tier mix, funnel, conversion, activity, and model-cost trends.

### Profile, models, and scoring

`/onboarding` (skippable) and Settings manage profile data.

- Upload or paste a CV (PDF, DOCX, RTF, MD, TXT; six files, 10 MiB each). CV bytes are never stored, only extracted text and drafts, which survive 24 hours.
- Editable extraction review; typed/raw editing, import/export, diff, atomic writes, backup.
- Pick `none`, local Ollama, your own OpenRouter key, or on-device Apple models. Local and on-device options make no external AI call. Keys are write-only: never echoed, exported, or logged. `none` makes no model call.
- Local model addresses must resolve only to loopback or private addresses; link-local and metadata addresses are refused, redirects not followed, environment proxies ignored.
- Structured scoring with evidence, missing criteria, bonus, reasoning, and a documented deterministic unified score with freshness adjustment. Scores are an aid; the original posting is the source of truth.
- `/agent` covers companies, signals, queries, and probes, with CSV export.

### Notifications and tools

- In-app notifications with unread badge, bulk dismissal, SSE stream with polling fallback, and per-user opt-in topics, quiet hours, and digest frequency.
- `mcp/` exposes loopback-only tools sharing the UI services: `status`, `hardware_check`, `recommend_model`, `pull_model` (with confirmation), `extract_cv`, `setup_cv`, `read_settings`, `choose_sources`, `start_discovery`.

## Set up with Claude (recommended)

The fastest path is the Claude plugin: it bundles the `hireex-setup` skill
and starts the local `hireex` MCP server, so the agent asks four questions
(experience mode, AI and budget, CV path or text, sources) and does the setup
with you. Install it with:

```
/plugin marketplace add sipyourdrink-ltd/hireex
/plugin install hireex@hireex
```

With a local clone, register the local marketplace and run the same install
slash commands. In Claude Code's terminal, the equivalent CLI commands are
`claude plugin marketplace add sipyourdrink-ltd/hireex` and
`claude plugin install hireex@hireex`. Then paste the exact prompt from [docs/agent-setup.md](docs/agent-setup.md#the-prompt)
into your Claude session. The same prompt works in Codex, Gemini and other
clients, using their native question tool where available and plain text
otherwise — it does not claim those clients can install Claude plugins.

The web cannot install the local app: a browser-only assistant cannot reach
your Hireex on `http://localhost:8080`. This repo is private until
pre-publication ends; cloning and `uvx --from git+https://...` need repo
access first (`gh auth login` or a token with `repo` scope). Privacy:
with a local model, CV extraction stays on your device and the only other
outbound traffic here is the confirmed model download and enabled-source
searches. If you explicitly choose and re-confirm a remote AI provider, the
CV you paste may be sent to that provider; the setup asks again before
sending it.

## Privacy, in plain terms

- Everything lives on your machine: local database and data volume. No central copy of your CVs or profile is collected.
- Local mode needs no account and makes no outbound request at startup. With every source off, running discovery contacts nothing; the only periodic network use is re-checking postings from sources you enabled.
- `/data` gives a full export with secrets redacted, and typed-confirmation deletion (`DELETE MY DATA`) of your own records. Shared job postings stay; a few append-only records cannot be purged by the app and are reported as retained rather than silently dropped.
- Keys live in a mode `0600` file in a `0700` directory, are never returned by the API, and logs never print a connection string or secret.
- With an `own_key` model or any keyed search, your key and queries go to that provider under your account and its terms. Nothing ships with a key already filled in.

## Install

### Requirements

- A running Docker engine (Docker Desktop or Docker Engine) for `amd64` or `arm64`, plus `curl`
- Enough free disk for the image plus a fresh data volume

### One command (once the image is published)

```sh
curl -fsSLO https://raw.githubusercontent.com/sipyourdrink-ltd/hireex/main/install.sh
sh install.sh
```

The installer refuses an existing container or volume with the same name, pulls (or loads) the image for your platform, optionally verifies a pinned digest, starts on `127.0.0.1:8080` with volume `hireex-lite-data` at `/data`, waits for `/api/healthz` to report ready, and removes what it created on failure.

If the pull fails before the image is published, that is the reason in the release note above, not your machine: use the source build below.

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

This builds the image locally as `hireex:candidate` and serves <http://localhost:8080>. The volume `hireex-lite-data` holds PostgreSQL, Redis, generated secrets, and per-user settings, so restarts and upgrades on the same volume keep your data. In a prebuilt image those secrets are generated once under `/data/secrets` and reused; the entrypoint refuses remote access without authenticated mode and binds every service to loopback.

### Installer options

| Variable | Default | Meaning |
|---|---|---|
| `HIREEX_IMAGE` | `ghcr.io/sipyourdrink-ltd/hireex` | Image name |
| `HIREEX_VERSION` | `v0.1.0` | Image tag (ignored with an archive) |
| `HIREEX_PLATFORM` | from `uname -m` | `amd64` or `arm64` |
| `HIREEX_IMAGE_DIGEST` | — | `sha256:…` digest; when set, pulls and verifies by digest |
| `HIREEX_REUSE_VOLUME` | `0` | `1` reuses an existing volume for an upgrade |
| `HIREEX_ARCHIVE` / `HIREEX_CHECKSUM` | — | Local archive and its SHA-256 |
| `HIREEX_PORT` | `8080` | Host loopback port |
| `HIREEX_CONTAINER` | `hireex` | Container name |
| `HIREEX_VOLUME` | `hireex-lite-data` | Data volume |
| `HIREEX_HEALTH_TIMEOUT` | `180` | Seconds to wait for readiness |

### Upgrade and rollback

Keep the volume, replace the container:

```sh
docker stop hireex && docker rm hireex
HIREEX_VERSION=<new-tag> HIREEX_REUSE_VOLUME=1 sh install.sh
```

Migrations run at startup; ready is reported only after they apply. To roll back, repeat with the previous tag or digest. The volume is never deleted.

## Running safely (read this)

- Local mode has **no login**. It is safe only while the port is published on loopback (`127.0.0.1:8080`), as above. Do not publish a lite container on a public address; anyone reaching it would have full access.
- The API answers `400` whose `Host` is not `localhost`, `127.0.0.1`, or `[::1]`, so a web page cannot reach it via DNS rebinding. Extra hosts can be added with `HIREEX_ALLOWED_HOSTS`.
- Remote or LAN access is an opt-in (`HIREEX_ALLOW_REMOTE=true`) in authenticated mode: JWT secret (≥ 32 chars), allowed hosts, per-user data directory, invite-only sessions with revocation and CSRF protection. Mail transport is not configured (below), so invitation tokens go out of band.
- Billing is optional and **off by default**. `/pricing` and `/billing` exist, but plans and checkout activate only when an operator configures a payment provider (LemonSqueezy) and publishes plans. Nothing charges you otherwise.

Admin (`/admin`): monitoring, users, sessions, invitations, jobs and discovery runs, audit. Operator (`/operator`): component status and maintenance runs. `GET /api/healthz` reports readiness (`migrations`, `database`, `static`); until ready, UI routes answer `503` “starting”. Startup verifies schema and static export; logs never print secrets.

## External services and rollout

- **E-mail needs SMTP.** `app/services/mail.py` implements bounded SMTP/STARTTLS delivery for explicitly configured remote use. Local/default installs leave it off and report that honestly; no live delivery is claimed.
- **Demo is synthetic and guarded.** Only explicitly synthetic seed postings are imported; provider configuration, billing and destructive writes are blocked. Browser sessions are isolated and revocable. Public deployment is not yet verified; bounded session creation remains a completion task.
- **No published image yet.** CI builds and smoke-tests both architectures without pushing. Install success is not claimed until the final image is published and pulled successfully.

## Configuration

Settings come from explicit environment variables; Hireex never loads a `.env` file.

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
pnpm lint && pnpm typecheck
pnpm build:static && pnpm test

# Image smoke (CI does this for both architectures, without pushing)
docker build -t hireex:candidate .
sh scripts/lite_smoke.sh hireex:candidate linux/amd64
```

The backend serves `web/out` (or an installed `app/web-dist`) and exposes `/api/*` from the same process. To run from source, provide PostgreSQL (needs the `vector` extension) and Redis through `HIREEX_DATABASE_URL` and `HIREEX_REDIS_URL`, build the static export, then start the app with the same factory the entrypoint uses.

## Project layout

```
app/            FastAPI: routes, services, persistence
domain/         Pure domain logic: queries, scoring, sources, dedup
mcp/            Loopback-only MCP server and tools
migrations/     Alembic migrations
web/            Next.js app, static export, and tests
deploy/         Lite entrypoint, production/demo compositions
scripts/        Image smoke test, deploy wrapper, clean-room scanner
install.sh      One-command Lite installer
docs/           Acceptance checklist, release plan, legal drafts
```

## Documentation

- [Acceptance checklist](docs/acceptance.md) — implemented surface, with not-configured integrations called out.
- [Release plan](docs/release-plan.md) — staged rollout with rollback and the publication gate.
- [Lite mode](docs/lite-mode.md) — one-container local use in detail.
- [Assisted setup](docs/agent-setup.md) — Claude plugin, local MCP and the four-question setup prompt.
- [Sources and extensions](docs/sources.md) — supported sources and the reviewed plugin interface.
- [Review prompt](docs/review-prompt.md) — the GPT 6 Pro browser review and completion brief.
- [Privacy policy](docs/legal/privacy.md) and [Terms of use](docs/legal/terms.md) — also served at `/legal/privacy` and `/legal/terms` when built.

## Status

A source release is tagged; the image is not assumed published until its registry digest is verified. The source build is the verified path. SMTP and demo safety controls are implemented, but real mail delivery and public deployment are separate gates; payment providers remain unconfigured. See [docs/acceptance.md](docs/acceptance.md#confirmed-gaps).
