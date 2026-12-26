# Lite mode: one container for a local installation

Lite runs the web UI, API, PostgreSQL 17 with pgvector, and Redis in one
container. The default is one local owner without a login. No model key,
external database, or external cache is required. AI, job sources and Auto
pipeline start off; selecting a remote model or enabling discovery introduces
the corresponding network requests.

## Build and start

Use the [source-build quickstart](../README.md#start-with-docker). From a
reviewed checkout, with Docker and Compose available:

```sh
docker compose -f compose.lite.yml up --build -d
```

Open [http://localhost:8080](http://localhost:8080). The supplied composition
builds `hireex:candidate`, publishes only `127.0.0.1:8080`, and keeps data in
`hireex-lite-data`. This
path does not depend on a publicly downloadable image or installer.

The entrypoint prints `Open http://localhost:8080` after migrations, database
access, the static export and the API have been checked. Use
`GET /api/healthz` for readiness; startup time depends on the machine and data.
For another host port, change the Compose port mapping while keeping the
container side at 8080, or configure `HIREEX_PORT` and the mapping together.

A fresh default installation does not start source collection or model
inference. An existing volume retains its enabled schedules and Auto settings,
so an upgrade can resume previously enabled background work.

## Runtime and routes

The image starts `app.main.create_app` through `deploy/lite/entrypoint.sh`.
PostgreSQL and Redis listen on container loopback. The application listens on
the container interface so Docker can publish its port; the host-side loopback
mapping is what keeps the default browser endpoint local.

| Path | Contract |
| --- | --- |
| `/api/healthz` | Readiness, with migration, database and static-export checks; HTTP 503 until ready |
| `/healthz` | Process liveness; it does not prove readiness |
| `/api/setup/status` | The caller's onboarding progress |
| `/api/settings` | Per-user settings; updates use PUT |
| `/api/sources` | Current source registry metadata and enable states |
| `/api/llm/settings` | Actual saved model configuration; secrets are never returned |
| `/api/onboarding/...` | Draft, extraction, review/commit, skip and reset |
| Other paths | The exported web UI, assets and a real 404 for unknown routes |

The Docker build always includes the static export at `app/web-dist`. It uses
locked Python and web dependencies and disables Next.js build telemetry.
`WITH_WEB=0` is not a supported Docker build switch. The Python factory has an
explicit `require_web=False` API-only mode; it does not change API prefixes or
serve a synthetic UI success page.

## Identity and remote access

Local mode resolves requests to one local owner. Keep the published port on
loopback. Host validation applies to API requests and web files. The current
configuration names are `HIREEX_ALLOWED_HOSTS`, `HIREEX_ALLOW_REMOTE` and
`HIREEX_LOCAL_SINGLE_USER`.

Setting `HIREEX_ALLOW_REMOTE=true` while keeping passwordless local mode on is
refused. Authenticated hosting requires `HIREEX_LOCAL_SINGLE_USER=false`, an
explicit host allowlist and data directory, and the application's own session
and CSRF contract. It does not use GoTrue. Treat public exposure as the separate
[production rollout](release-plan.md#r6--production), with TLS and actual
login/delivery checks.

## Models and CV reading

**Settings → AI and models** selects one saved provider and model. Draft form
changes take effect only after **Save**. **Test model** calls that saved
configuration and can contact a remote provider; readiness and a stored key do
not prove a successful generation.

| Saved provider | Destination |
| --- | --- |
| `none` | No model calls |
| `local` | The configured Ollama server on loopback or the private network |
| `apple_local` | Apple Foundation Models on a supported Mac, directly or through the explicit Mac companion |
| `own_key` | OpenRouter, using the selected user's key |
| `huggingface` | The fixed Hugging Face router with an explicitly named upstream |
| `cloudflare_workers_ai` | Workers AI under the configured account |
| `openai_compatible` / `anthropic_compatible` | The exact endpoint and protocol saved by the user |

Keys remain in private per-user application files. Views expose
`api_key_configured`, and privacy exports omit model credentials. The selected
provider, endpoint and account determine which credential binding can be used.
No central key is supplied by the project. See
[provider contracts](provider-evaluation.md) for capabilities and transport
limits.

The wizard uses the actual saved model. Remote CV extraction requires explicit
consent for that request and the **Read my CV** action. Continue and Skip do not
initiate extraction, and consent is cleared when the attempt starts or the
user leaves the upload step. An unknown or failed settings lookup cannot cause
automatic reading. Explicit No model keeps this workflow manual without
clearing a separately saved connection.

### Ollama and Apple from Docker

The Ollama address must be reachable from the Hireex container. `localhost`
inside that container is not the host computer. Docker Desktop on a Mac can use
`http://host.docker.internal:11434`; configure Ollama to accept the container
connection. Linux Docker may additionally need a `host.docker.internal` to
`host-gateway` mapping. The supplied Compose file does not configure Ollama or
add that mapping for you.

Ollama inventory comes from `/api/tags`, generation uses `/api/chat`, and pulls
use `/api/pull`. The model picker combines installed models, four presets and
custom IDs. Downloads target the address currently shown in the form and need
explicit confirmation; they do not save the selected provider. Generation
passes the stored `num_ctx` value as `options.num_ctx` (default 4096; accepted
range 512–131072). A valid setting is not proof that a model can use that much
context or produce the required JSON.

Relevant app endpoints are `GET /api/llm/local/options`,
`POST /api/llm/local/pull`, `GET /api/llm/models` and `POST /api/llm/test`.
Local/Apple selection and local model management are disabled in authenticated
hosted mode. Local destination checks, bounded timeouts and redirect refusal
remain in force.

Apple Foundation Models does not run inside the Linux container. The optional
Mac companion uses `HIREEX_APPLE_LOCAL_URL` and `HIREEX_APPLE_LOCAL_TOKEN`, which
`compose.lite.yml` passes through when configured. Read the
[local-model guide](local-models.md) for the exact Mac setup, supported model
choices and the limits of native CI versus live generation.

## Discovery and maintenance

Choose sources through the UI or `PUT /api/settings` with a `sources` patch.
Use `/api/sources` for the full current registry, including unavailable entries;
onboarding progress is not a substitute for that catalogue. Sources start off,
and employer boards require their own identifiers. See
[Job sources and extensions](sources.md).

The current application uses durable PostgreSQL discovery runs and an
in-process scheduler/worker. `POST /api/discovery/runs` creates a run;
`POST /api/discovery/runs/{run_id}/execute` explicitly executes it.
A queued result is not proof that collection completed. The separate
`POST /api/ingest/run` performs direct ingestion. Semantic deduplication reports
unavailability when no embedding matcher is configured; there is no automatic
first-run download of a promised embedding model.

`auto_pipeline=false` blocks background scheduling, execution and scoring.
Explicit manual execution remains available. Automatic matching admits only
local/Apple models or an explicitly selected OpenRouter model ending in
`:free`; it does not infer that an arbitrary keyed model is free. A `:free`
model also needs a stored permission from the **Data & privacy** page. Settings and
schedule enablement persist across restarts.

Retention is exposed through the operator surface and
`POST /api/operator/maintenance/run`; it reports actual removals and failures.
The retired `core/discovery/periodic.py` job list and its maintenance environment
switches do not describe this application's startup behavior. Fit feedback is
kept locally in bounded ledgers. Project model training and external analytics
are off.

## Data, upgrades and recovery

| Container path | Contents |
| --- | --- |
| `/data/pg` | PostgreSQL data |
| `/data/hireex` | Private per-user settings/profile files and bounded application ledgers |
| `/data/secrets` | Generated database, Redis and session-signing secrets, reused on restart |
| `/data/redis` | Redis runtime directory; this cache has persistence disabled |

Database-backed data and private files both matter. Back up the complete volume
while the container is stopped, record its checksum and the matching image
identity, and verify a restore in isolation before an upgrade. Protect the
backup as private data: it includes secrets. Runtime database operations use
the restricted `hireex_app` role after the startup migrations.

An upgrade replaces the image while reusing the same volume. Migrations run at
startup and move forward. Starting an older image is only a valid rollback when
it supports the current schema and files. Otherwise stop the application and
restore the pre-upgrade compatible backup before starting the previous image.
Keep the failed state and logs for diagnosis; do not delete a user's volume to
make readiness pass. See [Rollback](release-plan.md#r8--rollback).

`install.sh` refuses an existing container and, by default, an existing volume.
A reviewed same-volume replacement requires `HIREEX_REUSE_VOLUME=1` after the
old container has been stopped and removed. This flag preserves data; it does
not establish migration compatibility or create a backup. The installer's
default registry/tag is not evidence that an anonymous release download exists.

## External services and deployment boundaries

The Lite entrypoint always starts its embedded PostgreSQL and Redis and supplies
their generated URLs to the app. Setting an external database or cache URL does
not turn this image into a different deployment layout.

A separately configured application process uses the `Settings` contract and
canonical `HIREEX_DATABASE_URL`, `HIREEX_REDIS_URL` and `HIREEX_DATA_DIR` names.
That layout requires its own startup, migration, authentication and backup
validation; the Lite smoke receipt does not cover it. The supplied production
and demo compositions are documented in the release plan and have separate
exposure gates.

## What the image smoke checks

`scripts/lite_smoke.sh [image] [platform]` boots a fresh disposable volume and
checks migration/readiness status, the UI and a hashed asset, one setup API
response, absence of the database connection string in logs, healthy restart,
and refusal of remote plus passwordless configuration. It also boots a separate
demo volume with an explicitly synthetic seed, checks demo readiness, the exact
three read-only demo MCP tools and the seeded result, and verifies that provider
writes are refused. Normal mode must not expose the demo MCP endpoint. The
script removes only its own synthetic containers and volumes afterward.

These describe the checks performed by the candidate script. A passing receipt
must name the exact image and architecture; it is not inferred from this guide.

The script does not establish live model generation, actual mail delivery,
public artifact availability, restoration of an older data backup, or successful
public deployment. Record those receipts separately when they are required.
