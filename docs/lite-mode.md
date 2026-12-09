# Lite mode: one container, no external services

Lite mode runs HireEx for one person on their own machine: one image, one
`docker run`, no account, no key, no external service. PostgreSQL (with
pgvector) and Redis run inside the container on `127.0.0.1`; all state lives
in a named Docker volume.

## Quickstart

1. Clone this repository and `cd` into it.
2. `docker build -t hireex .`
3. `docker run -d --name hireex -p 127.0.0.1:8080:8080 --add-host=host.docker.internal:host-gateway -v hireex-data:/data hireex`

When the log (`docker logs hireex`) shows `Open http://localhost:8080`, open
that address. Measured on a laptop: 5–6 seconds from `docker run` to that
line on a fresh volume. `GET /api/setup/status` reports what the first run
still needs (an LLM mode, job sources). No env file is needed: keys are
entered in settings, the database password is generated on first start.

`docker compose -f compose.lite.yml up -d` does the same with Compose.

To use another port, set it on both sides, e.g.
`-e HIREEX_PORT=9090 -p 127.0.0.1:9090:9090`; the log line follows
`HIREEX_PORT`.

## One process, one port: web UI and API

In lite mode one process serves everything on `HIREEX_PORT`
(`api/single.py`):

| Path | Served |
|---|---|
| `/api/...` | the API, with the same auth and checks as below (`/api/setup/status`, `/api/settings/llm`, `/api/local-models/status`, ...) |
| `/healthz`, `/health` | liveness, also at `/api/healthz` |
| everything else | the web UI: a static export copied into the image at `/app/web-dist` |

The web UI is a set of static files: `/` is `index.html`, `/<route>` is the
export's `<route>.html` (or `<route>/index.html`), assets are served as
files, and an unknown path answers the export's `404.html` with status 404.
The `Host` check applies to the web files and the API alike.

Image builds:

- `docker build -t hireex .` builds the web app as a static export
  (`NEXT_OUTPUT=export`, with `NEXT_PUBLIC_API_BASE=/api` so the web client
  calls the API under `/api`; no network after the package install, Next.js
  telemetry off) and copies `web/out` to `/app/web-dist`. If the web build
  produces no `web/out/index.html`, the image build stops with a message
  saying so.
- `docker build --build-arg WITH_WEB=0 -t hireex .` skips the web build (no
  Node stage). `/` then answers a JSON pointer to `/api/setup/status`.

With external services (`HIREEX_DATABASE__URL` set) the image serves the API
with its routes at the root, as before (`/setup/status`, `/settings/llm`,
`/api/local-models/status`); the paths in the API list below are relative to
`/api` in lite mode and to `/` in that layout. `/api/local-models/*` is the
same path in both.

## Single local user

There is no login in lite mode. Every request runs as one local user
(`owner@localhost`, created on first use, admin of its own instance). This is
safe only while the port is published on loopback (`-p 127.0.0.1:...`), as
in the commands above. Do not publish a lite container on a public address;
use the multi-user deployment (external PostgreSQL, Redis and GoTrue) for
that.

- **Host check.** The API answers 400 to any request whose `Host` header is
  not `localhost`, `127.0.0.1` or `[::1]`, so a web page cannot reach it
  through DNS rebinding. A name you reach it by on purpose can be added with
  `HIREEX_AUTH__ALLOWED_HOSTS` (comma-separated, no ports).
- **Remote or LAN access** is an explicit opt-in,
  `HIREEX_AUTH__ALLOW_REMOTE=true`, and it requires login: with the no-login
  single-user mode still on, the container refuses to start. Set
  `HIREEX_AUTH__LOCAL_SINGLE_USER=false` and configure the auth service.
- **Other images.** The published API image carries this entrypoint too:
  without `HIREEX_DATABASE__URL` it starts this no-login single-user
  instance, so a multi-user deployment always sets the database URL.

## Local models (Ollama)

Choose an LLM mode in settings:

| Mode | Calls go to | Key |
|---|---|---|
| `local` | your Ollama server (`<base_url>/v1`, OpenAI-compatible) | none |
| `own_key` | OpenRouter, on your own key | yours, write-only |
| `none` | nowhere; AI features are off | — |

In `local` mode no call goes to any other provider. The default address is
`http://localhost:11434`; the image sets `HIREEX_LOCAL_LLM_BASE_URL` to
`http://host.docker.internal:11434`, so the container reaches Ollama on the
host (this needs `--add-host=host.docker.internal:host-gateway`, or the
`extra_hosts` entry in `compose.lite.yml`). Ollama must listen on an address
the container can reach (for example `OLLAMA_HOST=0.0.0.0`).

Local model calls use Ollama's native chat endpoint (`<base_url>/api/chat`)
and send a context window with every request (`options.num_ctx`, 8192 tokens;
set `HIREEX_LOCAL_LLM_NUM_CTX` to change it, 2048 to 131072). A scoring
prompt is longer than Ollama's default window (2048 tokens on the version
tested), and Ollama's OpenAI-compatible endpoint cannot change the window per
request, so any model you pick in settings works without extra setup. The
model list still comes from `<base_url>/v1/models`. The tested models are
listed in [model tiers](model-tiers.md).

API (paths relative to `/api` in lite mode, see above):

```
GET  /settings/llm
     -> {"mode": "local"|"own_key"|"none",
         "local": {"base_url": str, "model": str|null},
         "own_key": {"key_set": bool}}
PUT  /settings/llm
     <- {"mode": ..., "local": {"base_url": str?, "model": str?},
         "own_key": {"key": str?}}          # key is write-only, never returned
GET  /settings/llm/local/models?base_url=http://localhost:11434
     -> {"models": [str]}                    # 422 bad URL, 502 unreachable
POST /settings/llm/local/test   <- {"base_url": str, "model": str}
     -> {"ok": bool, "message": str}
GET  /settings/keys
     -> {"openrouter": {"key_set", "enabled", "used_for", "notice"},
         "tavily":     {"key_set", "enabled", "used_for", "notice"}}
PUT  /settings/keys/{openrouter|tavily}   <- {"key": str, "notice_acknowledged": bool}
                                           # "" removes it; a Tavily key needs the notice acknowledged
GET  /setup/status
     -> {"first_run": bool, "auth_mode": str,
         "llm": {"mode": str, "configured": bool},
         "sources_enabled": [str], "sources_available": [str], "steps": [...]}
```

The `/settings/llm/local/*` and `/api/local-models/*` endpoints and the
local backend reach an Ollama address. They accept only `http`/`https`
without credentials, query or fragment, never follow redirects, do not use
proxy settings from the environment, and time out within seconds (60 s for
the test generation). Before every request the host name is resolved and
each address is checked: link-local addresses (169.254.0.0/16, fe80::/10,
where cloud metadata lives) and `fd00:ec2::254` are refused with 422
`blocked_address`, also when a name resolves to them.

Who sets the address:

- **Lite (single user):** you do, in settings; it is expected to reach your
  own machine.
- **Multi-user install:** only the operator, with `HIREEX_LOCAL_LLM_BASE_URL`.
  Users choose a model only; any other address answers 403
  `local_base_url_operator_only`, and a previously stored one is ignored.

## Keys

Every keyed service runs only on a key you enter in settings, as an opt-in:
OpenRouter (own-key mode) and Tavily (web search). Nothing ships with a key,
and there is no installation-wide key: without your key the feature is off
and the API says so (`llm_key_missing`, `key_set: false`). Tavily shows a
notice before you enable it: search queries are sent to Tavily and may be
used to train its models.

## Job discovery

Discovery uses the public job-board sources listed in
[ingestion.md](ingestion.md). **Every source is off until you turn it on**,
at first run or in settings (`POST /api/settings` with
`{"source_enabled": {"remoteok": true, ...}}`); `/api/setup/status` lists
them in `sources_available` and keeps the `sources` step open until one is
on.
The first discovery run that deduplicates postings downloads the local
embedding model (fastembed, about 100 MB, from Hugging Face) into the
container, once; starting the container itself makes no outbound connection.
Discovery runs inside the container — no worker container and no queue:

- on demand: `POST /api/procs/ingest/action` with `{"action": "start"}`;
- on a schedule: set `auto_pipeline` in settings (or `HIREEX_AUTO_PIPELINE=true`);
  the API's supervisor then starts the ingest command every 30 minutes.

Both are off at startup, so starting the container makes no outbound
connection.

## Maintenance jobs

The API process also runs the maintenance jobs of the periodic table
(`core/discovery/periodic.py`), on by default: retention sweep (daily),
Redis cap recycler (hourly), billing drift check (daily, no-op without a
billing provider), health snapshot and stale score-claim release (every
5 minutes), URL re-verify of postings (every 6 hours), techmap re-import
(weekly, skipped without its data directory), cron-failure alerter
(5 minutes), email outbox drain (every minute) and the daily digest
(skipped without mail delivery configured). Each job first runs 5 minutes
after start (the minute jobs after one minute), then on its period.

Only the URL re-verify makes outbound requests, and only to sources a
user turned on: with every source off it contacts nothing. It sends the
honest `HireEx/<version>` User-Agent, honours robots.txt, and treats a
403, a 429 or a robots.txt refusal as "source unavailable" for that run,
with no retry. No job calls a model provider or Tavily.

Opt out with `HIREEX_DISABLE_MAINTENANCE_JOBS=1` (all jobs) or a
comma-separated list of job ids, e.g.
`HIREEX_DISABLE_MAINTENANCE_JOBS=verify_jobs_sweep,daily_shortlist_mail`.
`HIREEX_ENABLE_MAINTENANCE_JOBS=0` (the former opt-in variable) also turns
them all off.

## Why embedded PostgreSQL and not SQLite

The code cannot run on SQLite without a rewrite:

- `pgvector` columns and an HNSW index (semantic dedup);
- row-level security policies, driven by `set_config` session variables, on
  every user-scoped table;
- `JSONB` columns with GIN indexes, `INET` and `CITEXT` types;
- `pg_try_advisory_lock` leader election in the supervisor;
- raw SQL with `ON CONFLICT`, `CAST(... AS jsonb)` and other
  PostgreSQL-only syntax in about 80 migrations.

So the image carries PostgreSQL 17 with pgvector from the Debian archive and
runs it on `127.0.0.1` only. The superuser password is random per volume
(`/data/secrets/db_password`, mode 600).

## Redis

Redis is embedded, not replaced: about twenty modules use it for caches,
rate limits, daily caps and single-flight locks. The code already fails open
without Redis, but that would silently drop the rate limits and locks. The
embedded `redis-server` listens on `127.0.0.1` only and keeps nothing on
disk (cache data only). Set `REDIS_URL` to use an external Redis instead.

## Data, upgrades and backups

`/data` (the named volume) holds the database (`postgres/`), per-user files
(`users/`), run state (`state/`) and generated secrets (`secrets/`). An
upgrade is a new image on the same volume: the entrypoint runs the
migrations on every start. Back up the volume while the container is
stopped.

## Using external services

Set `HIREEX_DATABASE__URL` (and `REDIS_URL`) and the same image starts no
embedded service, does not enable the single local user and serves the API
with its routes at the root (`api.main:app`).

## Smoke test

`scripts/lite_smoke.sh [image]` checks the points above against a built
image: one `docker run`, the `Open http://localhost:<port>` line, time to
ready, `/` (the web UI, or the JSON pointer in a `WITH_WEB=0` image) and
`/api/setup/status`, a setting surviving stop/start and an image
upgrade on the same volume, no outbound connection at startup, and one
offline discovery run that attempts only job-board hosts.
