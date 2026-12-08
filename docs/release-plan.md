# Hireex release plan

Staged rollout from a local Lite install to a public release. Nothing here has
been executed: no image has been pushed, no host has been changed, and no domain
is claimed. Each stage ends with explicit evidence and a stop/go gate. The final
public step is gated on owner approval and is never a force-push or a visibility
flip that exposes private history.

Terminology used below:

- **Candidate** — an exact Git SHA plus the image digests built from it.
- **Receipt** — a recorded command and its output (CI run URL, image digest,
  smoke log, health response).
- **Gate** — a checklist that must be satisfied before the next stage starts.

## Stage map

| Stage | Outcome | Environment | Destructive? |
|---|---|---|---|
| R0 | Candidate accepted | CI | No |
| R1 | Local Lite install verified | Developer machine | Local only |
| R2 | Multi-architecture image built and smoked | CI runners | No |
| R3 | Release tagged and digests pinned | Registry (private) | No |
| R4 | Demo environment verified | Isolated host composition | Isolated demo volume |
| R5 | Demo seed and reset rehearsal | Same demo host | Demo volume only |
| R6 | Production rollout | Production host | Yes — requires approval |
| R7 | Public publication | Repository + registry | Yes — requires approval |
| R8 | Rollback | Any stage | Restores previous release |

## R0 — Candidate acceptance

1. Branch is canonical `main` with no uncommitted changes; record
   `git rev-parse HEAD`.
2. CI on that SHA is green: backend lint/types/tests, migrations on fresh
   PostgreSQL 17, frontend lint/types/tests/static export, provenance scan
   (`.github/workflows/ci.yml`).
3. The parity matrix run is recorded as described in
   [docs/acceptance.md](acceptance.md). Every row is covered, partial, not
   configured, or external — never “done by assumption”.
4. Confirmed gaps are listed in the acceptance document. Any gap that blocks
   the intended audience for a stage becomes that stage's gate.

**Gate R0:** green CI on the candidate SHA, clean-room scan passes, acceptance
receipts attached to the release ticket.

## R1 — Local Lite

Purpose: prove the one-command product a self-hoster receives.

1. Build from the candidate tree:
   `docker build -t hireex:candidate .`
2. Smoke on a fresh volume:
   `sh scripts/lite_smoke.sh hireex:candidate linux/amd64` (repeat for
   `linux/arm64` on an ARM host).
3. Installer path, using a locally built image and no network pull:
   run `install.sh` against the candidate tag; confirm it refuses an existing
   container or volume, waits for `/api/healthz`, and prints the URL.
4. Acceptance the install is real, not synthetic:
   - fresh volume boots with migrations applied;
   - `/api/healthz` reports `ready:true` with `migrations`, `database`, `static`;
   - the UI loads and one API call succeeds;
   - restart on the same volume keeps settings;
   - upgrade on the same volume (new tag, same volume) keeps data;
   - logs contain no connection string or secret;
   - startup makes no outbound request.
5. Offline path: export the image to a tar, record its SHA-256, install with
   `HIREEX_ARCHIVE` and `HIREEX_CHECKSUM`, confirm the checksum and platform
   checks actually refuse mismatches.

**Gate R1:** receipts for both architectures (or one architecture plus an
explicitly deferred second), install, restart, upgrade, and offline installs.
No data volume is deleted to make a test pass.

## R2 — Image build in CI

`.github/workflows/image.yml` builds `linux/amd64` and `linux/arm64` without
pushing and runs `scripts/lite_smoke.sh` on each runner.

1. Trigger on the candidate SHA; record the workflow run URL.
2. Record each image's `docker image inspect` output: OS/architecture and image
   ID.
3. Confirm the workflow does **not** push (it has `push: false`) and that no
   secret is supplied to the build.
4. Confirm the build uses locked dependencies only (`uv sync --frozen`,
   `pnpm install --frozen-lockfile`).

**Gate R2:** both matrix jobs green, digests/IDs recorded per architecture.

## R3 — Release tag and pinned digests

1. Push both architecture images to the private release registry and assemble a
   multi-arch manifest.
2. Record the manifest digest (`repo@sha256:…`) and each platform digest in the
   release ticket. These are the only accepted references; tags never stand in
   for digests in production.
3. Tag the source release and attach the acceptance receipts and the
   clean-room manifest version.
4. No public visibility change happens in this stage.

**Gate R3:** manifest digest recorded, release notes list the SHA, both platform
digests, and the known not-configured integrations (mail, billing).

## R4 — Demo environment

Purpose: an isolated, seeded demonstration that cannot spend money or mutate
real data.

Preconditions:

- **Blocker:** demo runtime masking is not implemented in this tree.
  `HIREEX_DEMO_MODE`, `HIREEX_DEMO_SEED`, and `HIREEX_DEMO_RESET_ON_START` are
  validated by `scripts/deploy_hireex.py` but never read by the application
  (`app/`, `domain/`). Do not expose a demo until the application actually
  disables billing, provider writes, and destructive account operations.
- SMTP is not implemented either; the demo must not promise e-mail login.

Procedure once the blocker is closed:

1. Create a host-side env file (mode `0600`) from the release digests. The
   wrapper rejects missing auth, demo secrets, and provider/billing values.
2. Run the wrapper without `--apply` and record the printed plan.
3. Run `scripts/deploy_hireex.py --mode demo --env-file <file> --apply`.
4. Verify: isolated project name, isolated volume, no shared network with
   production, loopback-only origin behind the existing edge, `/api/healthz`
   ready, TLS at the edge, and demo mutations disabled.

**Gate R4:** dry-run plan recorded, isolation verified, demo mutations and
billing disabled, no credential in the environment file beyond auth and host
settings.

## R5 — Demo seed and reset rehearsal

1. Prepare a seed directory of synthetic data; the wrapper refuses a missing or
   empty directory.
2. Run the explicit reset once, then confirm:
   - the demo shows representative jobs, discovery runs, and stats;
   - no real user data, e-mail, key, or invoice exists in the seed;
   - reset is idempotent and never runs automatically at startup.
3. Record before/after evidence (counts, screenshots or API responses).

**Gate R5:** seeded demo reproducible from the seed directory alone; reset
leaves the environment in the same state; no secret in the seed.

## R6 — Production

This stage is destructive and needs explicit owner approval before the first
apply.

Preconditions:

- remote authenticated mode configured: explicit JWT secret, allowed hosts,
  per-user data directory;
- **blocker:** `deploy/production.yml` requires `HIREEX_SMTP_URL` and
  `HIREEX_SMTP_FROM`, but the application has no mail transport. Either the
  transport is implemented and the wrapper contract matches, or production stays
  closed. Invite acceptance works today because the admin receives the
  invitation token; self-service e-mail login does not;
- billing left at `none` unless a provider is intentionally configured with
  plans, webhook secret, and pinned prices;
- TLS termination and DNS at the edge are prepared outside this repository, with
  no domain value committed here;
- the previous release's digest is known and recorded so rollback does not need
  Git or the registry.

Procedure:

1. Prepare the host-side env file (mode `0600`) with digests pinned by
   `repo@sha256:…`.
2. Run the wrapper preflight without `--apply`; record the ops inventory target
   path and the plan.
3. Apply: `scripts/deploy_hireex.py --mode production --env-file <file> --apply`.
   The wrapper records the previous digest, starts the container, waits for
   readiness, then raises the edge.
4. Verify off-box after the separately authorized change:
   - HTTPS and certificate chain on the public hostname;
   - `/api/healthz` ready through the edge;
   - one authenticated session and one API call;
   - tenant isolation: a second account cannot read the first account's jobs,
     export, or notifications;
   - admin chrome hidden for non-admins;
   - no billing checkout succeeds unless configured;
   - logs free of secrets and connection strings.

**Gate R6:** health gate passed, off-box checks recorded, rollback digest
recorded, owner sign-off on the change window.

## R7 — Publication gate (owner approval)

Nothing public happens without an explicit owner decision recorded in the
release ticket. The gate covers:

1. **Source history** — publish to a new public repository whose history
   contains only clean-room commits. Never flip an existing private history to
   public.
2. **Registry namespace** — images published under an approved namespace, by
   digest, with a signature or provenance attestation if the namespace requires
   one.
3. **Domains** — any public hostname is an owner decision made outside this
   plan. This document claims none.
4. **Legal** — privacy and terms drafts reviewed for the published scope;
   contact details supplied by the owner, not invented.
5. **Known gaps** — the acceptance document's not-configured list (mail,
   billing, demo masking) is either closed or explicitly disclosed in the
   release notes and on the public surface.
6. **Billing** — remains `none` unless a separate commercial decision configures
   a provider and publishes real plans.
7. **Artifacts** — release notes list the source SHA, the multi-arch manifest
   digest, per-platform digests, and the installer checksum.

**Gate R7:** written owner approval naming the repository, namespace, and any
domains; no gate item inferred from this file.

## R8 — Rollback

Rollback always keeps the data volume. It never deletes volumes as a shortcut.

### Local Lite

1. `docker stop hireex && docker rm hireex`.
2. Re-run `install.sh` with the previous `HIREEX_VERSION` or the previous
   pinned `HIREEX_IMAGE_DIGEST`, reusing `hireex-lite-data`.
3. Confirm `/api/healthz` ready and the UI serves. If the previous release
   predates a migration, the database is already ahead; the supported recovery
   is a database backup restore taken before the upgrade, not an automatic
   downgrade.

### Production / demo compositions

1. `scripts/deploy_hireex.py --mode production|demo --env-file <file>
   --rollback --apply`.
2. The wrapper re-applies the recorded previous digest, waits for readiness, and
   verifies `/api/healthz` before traffic is considered restored. If the
   previous release also fails health, it reports that explicitly instead of
   claiming success.
3. Keep the failed release's logs and the recorded digest for the incident
   record.

### Data

- Migrations are forward-only in normal operation; there is no automatic schema
  downgrade path in the product.
- Before any production upgrade, take a database backup and record its
  checksum. Restore is the rollback for schema changes.
- The `/data` volume (PostgreSQL, Redis, secrets, settings) is preserved by
  container replacement.

## Receipts to keep per release

- Source SHA and CI run URLs (all jobs).
- Multi-arch manifest digest and per-platform image IDs/digests.
- Installer image digest or archive SHA-256.
- Smoke logs for amd64 and arm64.
- `/api/healthz` response at ready, for Lite and production.
- Off-box checks for production and demo, including the time and address used.
- Previous digest and the rollback command that was rehearsed.
- Acceptance document version and clean-room manifest version.

## Not in scope of this plan

- Performing any deploy, DNS, TLS, or registry write.
- Storing or printing secrets; env files stay on hosts at mode `0600`.
- Claiming domains, payment processing, or e-mail delivery.
- Recovering historical data from earlier installations; any such import is a
  separate, explicit, data-level migration.
