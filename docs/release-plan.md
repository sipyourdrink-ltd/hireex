# Hireex release plan

Staged rollout from a local Lite install to a public release. This document
describes the procedure; it is not evidence that a release was published or a
host was deployed. Record the exact candidate and receipts for each execution.
The source-build quickstart remains usable without a public image. Registry
workflow configuration, a tag or an installer default does not prove anonymous
artifact availability. No domain is claimed here.

Each stage ends with evidence and a stop/go gate. The final public step is
gated on owner approval and is never a force-push or a visibility flip that
exposes private history.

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
| R5 | Demo seed and restart rehearsal | Same isolated demo host | Demo fixture only |
| R6 | Production rollout | Production host | Yes — requires approval |
| R7 | Public publication | Repository + registry | Yes — requires approval |
| R8 | Recovery | Any stage | Previous image plus compatible data, with restore if required |

## R0 — Candidate acceptance

1. Branch is canonical `main` with no uncommitted changes; record
   `git rev-parse HEAD`.
2. CI on that SHA is green: backend lint/types/tests, migrations on fresh
   PostgreSQL 17, frontend lint/types/tests/static export, provenance scan
   (`.github/workflows/ci.yml`). Include the native Apple compiler/readiness
   and plugin integration results in the receipt; a native build is not live
   Apple Silicon generation evidence.
3. The parity matrix run is recorded as described in
   [docs/acceptance.md](acceptance.md). Every row is covered, partial, not
   configured, or external — never “done by assumption”.
4. Confirmed gaps are listed in the acceptance document. Any gap that blocks
   the intended audience for a stage becomes that stage's gate.

**Gate R0:** green CI on the candidate SHA, clean-room scan passes, acceptance
receipts attached to the release ticket.

## R1 — Local Lite

Purpose: verify the actual local source-build and installer paths.

1. Build from the candidate tree:
   `docker build -t hireex:candidate .`
2. Smoke on a fresh volume:
   `sh scripts/lite_smoke.sh hireex:candidate linux/amd64` (repeat for
   `linux/arm64` on an ARM host).
3. For an installer test without a registry pull, export the candidate image
   with `docker save`. Pass `HIREEX_ARCHIVE`, its `HIREEX_CHECKSUM`, and matching
   `HIREEX_IMAGE`/`HIREEX_VERSION` to `install.sh`. A local tag alone does not
   suppress its pull. Confirm refusal of an existing container or volume by
   default, and readiness before the URL is printed.
4. Record actual install behavior separately from fake-Docker unit tests:

   - fresh volume boots with migrations applied;
   - `/api/healthz` reports `ready:true` with `migrations`, `database`, `static`;
   - the UI loads and one API call succeeds;
   - restart on the same volume keeps settings;
   - upgrade on the same volume (new candidate, same volume) keeps data, with a
     verified pre-upgrade backup and an explicitly compatible recovery path;
   - logs contain no connection string or secret;
   - startup makes no outbound request.
5. Confirm the archive checksum and platform checks actually refuse mismatches.
   A same-volume installer upgrade additionally requires
   `HIREEX_REUSE_VOLUME=1` after the old container has been stopped and removed.
   The flag preserves the volume; it does not create a backup or downgrade it.

The image smoke script covers fresh boot, readiness, static assets, an API
response, restart health and invalid remote/passwordless configuration. Its
separate demo fixture checks seed readiness, read-only MCP tools/results and
provider-write refusal. It does not by itself prove settings persistence across
different releases, offline installation, no network activity, or a data restore;
those receipts must be recorded separately.

**Gate R1:** receipts for both architectures (or one architecture plus an
explicitly deferred second), install, restart, upgrade, and offline installs.
No existing user volume is deleted to make a test pass. The smoke harness
creates and removes only its own disposable synthetic volume.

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

1. After accepting the exact source SHA, publish an owner-approved GitHub
   release for that tag.
   `.github/workflows/release.yml` checks that tagged commit through
   `scripts/check_release_checks.py`, then builds both architectures and pushes
   a multi-arch image to its configured `ghcr.io/sipyourdrink-ltd/hireex-oss`
   namespace with provenance and SBOM output. Confirm the intended package
   visibility separately; the workflow name does not establish it.
2. Record the manifest digest (`repo@sha256:…`) and each platform digest in the
   release ticket. These are the only accepted references; tags never stand in
   for digests in production.
3. Attach the source SHA, all CI acceptance receipts and the clean-room manifest
   version to the release record. The workflow's publish result does not replace
   a downstream pull/readiness or live-provider check.
4. No public visibility change happens in this stage.

**Gate R3:** manifest digest recorded, release notes list the SHA, both platform
digests, registry visibility, and integrations still unconfigured or unverified
for this deployment (for example mail delivery or native generation).

## R4 — Demo environment

Purpose: an isolated, seeded demonstration that cannot spend money or mutate
real data.

Preconditions:

- `app/demo.py` and the demo middleware now enforce disabled provider
  configuration, invitations, and destructive operations. Startup imports only
  explicitly synthetic seed postings; `tests/test_demo.py` covers the contract.
  The demo must still pass the isolated deployment checks below before exposure.
- Retain the actual candidate's passing demo-mode image smoke from R2, including
  the demo MCP and HTTP refusal paths. Source tests alone do not establish that
  the packaged demo starts, and isolated image checks do not prove deployment
  behind the intended edge.
- SMTP transport exists in `app/services/mail.py` but the demo never installs a
  mailer and must not promise e-mail login.

Procedure:

1. Prepare an explicitly synthetic seed directory and a host-side env file
   (mode `0600`) from the release digests. The wrapper requires the demo's auth
   settings and seed directory and rejects provider and payment credentials.
2. Run the wrapper without `--apply` and record the printed plan.
3. Run `scripts/deploy_hireex.py --mode demo --env-file <file> --apply`.
4. Verify: isolated project name, isolated volume, no shared network with
   production, loopback-only origin behind the existing edge, `/api/healthz`
   ready, TLS at the edge, and demo mutations disabled.

**Gate R4:** dry-run plan recorded, isolation verified, demo mutations
disabled, no credential in the environment file beyond auth and host
settings.

## R5 — Demo seed and restart rehearsal

1. Prepare a seed directory of synthetic data; the wrapper refuses a missing or
   empty directory.
2. Boot an isolated demo fixture, then confirm:

   - the demo shows the seeded synthetic postings; a posting seed does not
     manufacture discovery runs, scores or a successful collection history;
   - no real user data, e-mail, key, or invoice exists in the seed;
   - restarting the same fixture imports the seed idempotently;
   - temporary demo identities have the implemented expiry and active-user cap.
3. Record before/after evidence (counts, screenshots or API responses).

There is no general demo-reset command in `deploy_hireex.py`. Startup imports
synthetic postings but refuses `HIREEX_DEMO_RESET_ON_START=true`; it does not
erase an existing demo volume. Any later clean-slate reset is a separately
reviewed data operation on the identified isolated demo volume.

**Gate R5:** synthetic seed is reproducible, repeat import is idempotent, demo
sessions remain bounded, and no secret or real user material is in the fixture.

## R6 — Production

This stage is destructive and needs explicit owner approval before the first
apply.

Preconditions:

- remote authenticated mode configured: explicit JWT secret, allowed hosts,
  per-user data directory;
- `deploy/production.yml` requires `HIREEX_SMTP_URL` and `HIREEX_SMTP_FROM`.
  `app/services/mail.py` implements bounded SMTP delivery, and the app wires it
  into magic links, invitations and notification email. Production still needs
  an actual configured account and a recorded delivery/login check. A fake
  transport test is not delivery evidence; demo mode does not install a mailer;
- TLS termination and DNS at the edge are prepared outside this repository, with
  no domain value committed here;
- the previous release's immutable image and its compatible pre-upgrade database
  and private-file backup are retained, with a restore rehearsal. The deploy
  wrapper performs a registry pull even for an explicit image rollback; an
  offline recovery procedure therefore needs its own retained image/archive.

Procedure:

1. Prepare the host-side env file (mode `0600`) with digests pinned by
   `repo@sha256:…`.
2. Run the wrapper without `--apply` and record its validated plan. Confirm the
   host's required ops inventory helper is available; that preflight actually
   runs during apply, and its result is kept in the deployment state.
3. Apply: `scripts/deploy_hireex.py --mode production --env-file <file> --apply`.
   The wrapper performs Compose pull/up with a health wait, then verifies the
   configured public health URL and records a successful release. Caddy depends
   on application health; this is not an atomic external-edge traffic switch.
4. Verify off-box after the separately authorized change:

   - HTTPS and certificate chain on the public hostname;
   - `/api/healthz` ready through the edge;
   - one authenticated session and one API call;
   - tenant isolation: a second account cannot read the first account's jobs,
     export, or notifications;
   - admin chrome hidden for non-admins;
   - no payment route answers (`/api/billing/*` and `/api/pricing` return 404);
   - logs free of secrets and connection strings.

**Gate R6:** health gate passed, off-box checks recorded, rollback digest
and compatible backup recorded, owner sign-off on the change window. The
wrapper can retry the previously recorded image after a failed post-up health
verification; it does not restore data or promise recovery from every Compose
command failure. Prove schema/file compatibility before relying on that retry.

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
5. **Known gaps** — the acceptance document's deployment-specific unconfigured
   or unverified items are either closed with receipts or explicitly disclosed
   in the release notes and on the public surface. Implemented SMTP/demo code
   does not prove live delivery or a deployed demonstration.
6. **Payments** — none. The application has no payment surface; model calls
   run on each user's own provider key.
7. **Artifacts** — release notes list the source SHA, the multi-arch manifest
   digest, per-platform digests, and the installer checksum. Before advertising
   a public image or installer URL, verify the exact immutable artifact from an
   anonymous client and retain that receipt. Until then, keep the documented
   installation path as the source build.

**Gate R7:** written owner approval naming the repository, namespace, and any
domains; no gate item inferred from this file.

## R8 — Rollback

Recovery preserves the failed state and requires a compatible image/data pair.
Migrations move forward; changing the image alone does not reverse them. Decide
whether the previous image can read the current schema and private files before
starting it. If it cannot, restore the verified pre-upgrade backup first, while
the application is stopped. Never delete a user's volume as a shortcut.

### Local Lite

1. Stop the application and retain the failed image identity, logs and data.
   Restore the previous compatible backup if schema or file compatibility is
   not established. Keep the backup and failed state separate.
2. Remove only the stopped container. Recreate the previous source-built image
   with its compatible volume, or use `install.sh` with the verified previous
   image digest/archive and `HIREEX_REUSE_VOLUME=1`. Set `HIREEX_VOLUME` to that
   exact volume. The installer otherwise refuses reuse; a tag alone is not an
   immutable image identity.
3. Confirm `/api/healthz`, the UI, profile/settings and representative job data.
   A ready response alone does not prove the intended data was restored.

### Production / demo compositions

1. Complete the same stopped-app backup/compatibility procedure before invoking
   the wrapper. Then run `scripts/deploy_hireex.py --mode <production-or-demo>
   --env-file <file> --rollback --apply` with the actual selected mode.
2. The wrapper re-applies the recorded previous digest, waits for readiness, and
   verifies the configured health URL. It restores no database or private files.
   If the previous release also fails health, it reports that explicitly instead
   of claiming success.
3. Keep the failed release's logs and the recorded digest for the incident
   record.

### Data

- Migrations are forward-only in normal operation; there is no automatic schema
  downgrade path in the product.
- Before an upgrade, retain the database and private application files/secrets
  together with checksums, the image identity and a restore receipt. Restore
  the compatible pre-upgrade state when an older image cannot read newer data.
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
- Compatible pre-upgrade backup identity, checksums and isolated restore result.
- Acceptance document version and clean-room manifest version.

## Not in scope of this plan

- Performing any deploy, DNS, TLS, or registry write.
- Storing or printing secrets; env files stay on hosts at mode `0600`.
- Claiming domains, payment processing, or e-mail delivery.
- Recovering historical data from earlier installations; any such import is a
  separate, explicit, data-level migration.
