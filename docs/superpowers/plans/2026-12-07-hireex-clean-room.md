# Hireex Clean-Room Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build the complete Hireex product from behavior contracts in a history-free repository, with no earlier first-party code and with verified browser/API/installer parity.

**Architecture:** FastAPI application services and pure Python domain modules use PostgreSQL/pgvector and Redis. One discovery engine serves every trigger and surface. A statically exported Next.js/shadcn frontend shares the Lite process and port. Local single-user, authenticated multi-user, and isolated demo are explicit modes.

**Tech Stack:** Python 3.12, FastAPI, SQLAlchemy async, Alembic, PostgreSQL 17, pgvector, Redis, HTTPX, Next.js 16.5.0, React 19.3.1, TypeScript, Tailwind 4, shadcn 4.23.1, pytest, Vitest, Playwright, Docker Buildx/QEMU.

**Spec:** `docs/superpowers/specs/2026-12-07-hireex-clean-room-design.md` and `docs/superpowers/specs/2026-12-07-hireex-parity-matrix.md`.

## Global Constraints

- Implementation agents read only this new repository. They must not open `/Volumes/Stuff`, archived candidate source, old screenshots, source-analysis logs, private sessions, or secrets.
- Only the coordinator moves the archived repository, runs the provenance comparison, mutates Git, publishes, or deploys. No new worktrees and no concurrent Git index access.
- Every behavior begins with a failing test that is observed failing for the intended reason. Implement minimally, run the same test green, then run the affected existing suites.
- Every task gets a fresh DeepSeek-thinking implementer, an independent spec review, then an independent quality review. Reviewers read the actual diff and rerun the meaningful verification.
- An implementer owns only the listed files and returns a self-reviewed diff without committing. Shared route registration, dependency locks, and Git commits are serialized by the coordinator after acceptance.
- No source renaming/reformatting is used to disguise provenance. Third-party shadcn output is pinned upstream; first-party byte matches are blockers.
- No provider, board, mail, billing, DNS, or production calls during tests. External systems use HTTP-boundary fakes. No real keys or personal CVs enter fixtures.
- The current candidate is diagnostic only. No partial slice is called a full release.

## Review Focus

1. A missing model/key/source must leave the product usable without silently making an external call: Tasks 4–6, 15–17, 31–34 test `none`, offline, and refusal branches.
2. Two users acting/scoring/deleting concurrently must never share state or lose the previous action: Tasks 2, 18–20, 32, 39, 43 test tenant and concurrency boundaries.
3. A run reaching time/network/token limits or losing its worker must stop/reclaim with truthful partial usage: Tasks 24–26 test each limit and lease expiry.
4. A mobile/Hebrew/keyboard user must reach every action without hidden English or broken focus: Tasks 9–12, 21–23, 27–29, 36–38, 45–47, 52 test those states.
5. A fresh/restarted/upgraded container must preserve data, serve every asset as non-root, and make no startup outbound request: Tasks 49–52 exercise this in real images.
6. Empty, oversized, malformed, duplicated, slow, or provider-refused input must not fabricate success: the owning task's RED list includes the relevant boundary, not just a happy path.

## Coordinator Task 0: Preserve and replace the candidate

**Files/state:** archive, never edit: `/Users/sasha/code/products/_archive/hireex-oss-pre-cleanroom-20261207*`; canonical: `/Users/sasha/code/products/hireex-oss`.

- [x] Verify the complete Git bundle, current worktree status, and diagnostic container/volume.
- [x] Move the old registered worktree intact to `_archive/hireex-public-release-worktree-20261207`; prune only its stale registration.
- [x] Move the entire old candidate to `_archive/hireex-oss-pre-cleanroom-20261207`; do not delete its untracked or ignored files.
- [x] Create the new root, copy only `docs/superpowers/specs/2026-12-07-hireex-*.md` and this plan, then run `git init -b main` with no remote.
- [x] Verify `git worktree list` in the archive shows no active linked worktree, the new root contains no old source/.git, and the diagnostic container remains healthy.

Expected: only new clean-room documents and new Git metadata are present in the canonical root. No implementation agent receives the archive path.

## Shared task protocol

Each numbered task below uses five checkboxes:

1. **RED:** write the named test and its explicit assertions before production code.
2. **FAIL:** run the stated focused command and record the intended missing-behavior failure; an import/typo/fixture error is not RED.
3. **BUILD:** implement only the named interfaces and behavior in the exclusive files.
4. **GREEN:** rerun the focused command plus the named neighboring suites; then self-review the actual diff.
5. **REVIEW:** return files, test receipts, concerns, and no commit. Coordinator runs spec then quality review and only then serializes the commit.

Backend commands use `uv run --frozen --extra dev pytest`; frontend commands run in `web/` with `pnpm test`, `pnpm typecheck`, and `pnpm exec playwright test`. PostgreSQL/Redis integration tests use only disposable containers allocated by the coordinator.

---

### Task 1: Project configuration and runtime validation

**Files:** `pyproject.toml`, `.gitignore`, `LICENSE`, `app/config.py`, `tests/test_config.py`, generated `uv.lock`. Only the sole active dependency writer may update the lock; the coordinator serializes dependency changes.
**Interfaces:** `Settings` with `database_url`, `redis_url`, `local_single_user`, `allowed_hosts`, `allow_remote`; `load_settings(env: Mapping[str, str]) -> Settings`.

- [ ] RED: `test_runtime_modes_validate_exposure` asserts Lite defaults are loopback, `allow_remote=True + local_single_user=True` raises `ValueError("remote access requires authenticated mode")`, and production has no generated/default JWT secret.
- [ ] FAIL: `uv run --extra dev pytest tests/test_config.py -q` fails because `app.config` does not exist.
- [ ] BUILD: declare the locked Python/test dependencies and implement env parsing/validation without reading any real `.env`.
- [ ] GREEN: focused test plus `uv run ruff check app tests` and `uv run mypy app` pass; lock with `uv lock` only through coordinator.
- [ ] REVIEW: exact config matrix and lock diff accepted.

### Task 2: PostgreSQL identity baseline and migration

**Files:** `app/db.py`, `app/tables/identity.py`, `migrations/versions/0001_identity.py`, `tests/test_identity_db.py`.
**Interfaces:** `session_scope() -> AsyncIterator[AsyncSession]`; `User`, `UserSession`; `upgrade_head(database_url: str) -> None`.

- [ ] RED: `test_owner_creation_is_concurrent_and_scoped` starts two owner upserts and asserts one id; a second user's session query returns no first-user rows; revoked session cannot authenticate.
- [ ] FAIL: run on a disposable PG17 container and observe missing table/module failure.
- [ ] BUILD: implement transaction-safe identity schema, RLS context helpers, migration, and expiry/revocation timestamps with UTC.
- [ ] GREEN: focused test, migration downgrade/upgrade on a fresh database, and config suite pass.
- [ ] REVIEW: coordinator inspects actual SQL/RLS behavior, not merely ORM declarations.

### Task 3: Application boot, health, setup status, and Host safety

**Files:** `app/main.py`, `app/middleware.py`, `app/routes/setup.py`, `tests/test_boot.py`.
**Interfaces:** `create_app(settings: Settings) -> FastAPI`; `GET /healthz`, `/api/healthz`, `/api/setup/status`.

- [ ] RED: `test_boot_is_host_safe_and_truthful` asserts loopback 200, `evil.example` 400, setup sources empty/off, LLM unconfigured, readiness 503 before migration/static verification.
- [ ] FAIL: focused ASGI test fails because app/routes are absent.
- [ ] BUILD: implement app factory, Host allowlist, explicit readiness checks, setup DTO and API mounting without startup network calls.
- [ ] GREEN: focused tests plus Task 1–2 suites pass; no outbound socket is opened by the boot test.
- [ ] GREEN browser later: root never displays the app before readiness.

### Task 4: Local identity and account contract

**Files:** `app/auth.py`, `app/routes/account.py`, `tests/test_local_auth.py`.
**Interfaces:** `current_user(request, session) -> User`; `require_admin(user: User) -> User`; `GET /api/account`.

- [ ] RED: `test_local_owner_and_authorization` asserts one synthetic local owner/admin, stable id across calls, no cookie required, remote mode rejects missing/invalid credentials.
- [ ] FAIL: focused test fails on missing identity resolver.
- [ ] BUILD: implement only local identity and role guard using Task 2; keep authenticated-mode extension interface explicit.
- [ ] GREEN: focused test plus boot/identity suites pass, including concurrent owner creation.
- [ ] REVIEW: no anonymous fallback after database failure.

### Task 5: Per-user settings store and source flags

**Files:** `app/settings_store.py`, `app/routes/settings.py`, `tests/test_settings.py`.
**Interfaces:** `SettingsStore.get(user_id: UUID) -> UserSettings`; `SettingsStore.update(user_id: UUID, patch: SettingsPatch) -> UserSettings`; `GET|PUT /api/settings`, `GET /api/sources`.

- [ ] RED: `test_settings_are_private_validated_and_persistent` asserts all sources initially off, invalid enum/number rejected, second user sees defaults, updated values survive store recreation and secrets never serialize.
- [ ] FAIL: focused test fails on missing store/routes.
- [ ] BUILD: implement atomic per-user JSON writes, DB-backed source settings, allowlisted update DTOs, cache invalidation and no global fallback.
- [ ] GREEN: focused test plus identity/settings tests pass with two users.
- [ ] REVIEW: no arbitrary path, symlink, or cross-user update.

### Task 6: Typed profile and trait stripping

**Files:** `domain/profile.py`, `app/routes/profile.py`, `tests/test_profile.py`.
**Interfaces:** `CandidateProfile`, `ProfilePatch`; `sanitize_profile(value: Mapping[str, object]) -> CandidateProfile`; `GET|PUT /api/settings/profile`, `POST /api/settings/profile/export`, `/import`.

- [ ] RED: `test_profile_sanitizes_and_round_trips` asserts health/psychological sections are removed, salary floor is editable, >64 KiB and symlink writes fail, user correction survives import dry-run and commit.
- [ ] FAIL: focused test fails on missing profile model/sanitizer.
- [ ] BUILD: implement typed profile, atomic per-user TOML with sanitized backup, dry-run diff and explicit commit.
- [ ] GREEN: focused test plus settings suite passes; no private value appears in logs.
- [ ] REVIEW: exact field matrix and atomicity verified.

### Task 7: Frontend toolchain and pinned upstream primitives

**Files:** `web/package.json`, `web/next.config.ts`, `web/tsconfig.json`, `web/pnpm-workspace.yaml`, generated `web/pnpm-lock.yaml` and upstream `web/components/ui/*`.
**Interfaces:** scripts `dev`, `build`, `typecheck`, `lint`, `test`, `test:e2e`; static `out/` with `/api` client base.

- [ ] RED: `test_frontend_scripts_exist` in `web/tests/toolchain.test.ts` asserts the required scripts and static API base; `pnpm test` initially fails because scaffold is absent.
- [ ] FAIL: record the intended missing-package failure before generating files.
- [ ] BUILD: create minimal Next/React/Tailwind toolchain, install pinned Next 16.5.0/React 19.3.1/shadcn 4.23.1 and declared test dependencies; consult `node_modules/next/dist/docs/` before App Router code.
- [ ] GREEN: `pnpm test -- toolchain`, `pnpm typecheck`, and `NEXT_OUTPUT=export NEXT_PUBLIC_API_BASE=/api pnpm build` produce `out/index.html`.
- [ ] REVIEW: coordinator confirms upstream provenance and lock changes; no old component imports.

### Task 8: Design tokens and state primitives

**Files:** `web/app/globals.css`, `web/lib/utils.ts`, `web/tests/design-tokens.test.ts`, upstream token/config files from Task 7.
**Interfaces:** `cn(...inputs: ClassValue[]) -> string`; semantic CSS tokens for light/dark, focus, state, density and reduced motion.

- [ ] RED: `test_every_state_has_visible_styles` asserts semantic tokens for default/hover/focus/disabled/loading/empty/error/success, two independently defined themes, reduced-motion override, and no gradient/glow/idle animation.
- [ ] FAIL: focused test fails on absent tokens; `elite_ui.py check web/app/globals.css --json docs/evidence/ui-before.json` records baseline.
- [ ] BUILD: implement semantic tokens and focus/density/motion utilities with no old CSS reference.
- [ ] GREEN: token test, `pnpm lint`, and `python3 .../elite_ui.py check web/app/globals.css --against docs/evidence/ui-before.json` show zero errors.
- [ ] REVIEW: every muted/placeholder/dark pair measured by `elite_ui.py contrast`.

### Task 9: Responsive application shell

**Files:** `web/components/navigation.ts`, `web/components/app-shell.tsx`, `web/app/layout.tsx`, `web/tests/app-shell.test.tsx`.
**Interfaces:** `<AppShell locale user>{children}</AppShell>`; ordered `navigationFor(user)`; sidebar, mobile drawer, header, account/health/theme/language/notifications controls.

- [ ] RED: `test_shell_keyboard_responsive_and_authorized` asserts rail persistence, mobile focus trap/restore, `aria-current`, no admin item for non-admin, no autoplay, actual command/navigation mapping.
- [ ] FAIL: `pnpm test -- app-shell` fails because shell is absent.
- [ ] BUILD: implement semantic shell and use upstream primitives; integrate real API health with hidden-tab pause.
- [ ] GREEN: component tests plus Playwright `shell.spec.ts` at 1400 px, 375 px, 320 px, keyboard-only and reduced-motion.
- [ ] REVIEW: fresh reviewer performs five-second scan and screenshot inspection, not self-declared premium.

### Task 10: EN/RU/HE runtime and message coverage

**Files:** `web/i18n.ts`, `web/messages/en.json`, `web/messages/ru.json`, `web/messages/he.json`, `web/tests/i18n.test.ts`.
**Interfaces:** `Locale = "en" | "ru" | "he"`; `t(locale, key, values?) -> string`; `direction(locale) -> "ltr" | "rtl"`; locale path/cookie helpers.

- [ ] RED: `test_catalogs_are_complete_plural_and_rtl` asserts identical key sets, Russian plural branches, Hebrew `dir=rtl`, English prefix-free, no empty/English fallback on RU/HE keys.
- [ ] FAIL: focused test fails on absent catalogs/runtime.
- [ ] BUILD: implement typed catalog access and locale negotiation with first-paint direction.
- [ ] GREEN: focused test plus shell tests; browser asserts `<html lang dir>` on first response for all locales.
- [ ] REVIEW: independent RU and HE reviewers inspect actual catalogs and translated interaction labels.

### Task 11: Onboarding state and recovery API

**Files:** `domain/onboarding.py`, `app/routes/onboarding.py`, `app/main.py`, `tests/test_onboarding.py`. Router registration in `app/main.py` is required for the API to be reachable.
**Interfaces:** `OnboardingDraft`, `OnboardingStep`; `POST /api/onboarding/extract`, `POST /api/onboarding/commit`, `POST /api/onboarding/skip`, `POST /api/onboarding/reset`. The reset action clears only the resumable draft, not an initialized profile. Extraction has an enforced wall-clock timeout and profile commits preserve the accepted optimistic-version guard.

- [ ] RED: `test_onboarding_limits_recovery_and_skip` asserts six-file/10 MiB limits, unsupported/empty/timeout recovery, per-user 24 h draft, all-skip ready, initialized user not forced back.
- [ ] FAIL: focused test fails on missing state machine.
- [ ] BUILD: implement draft state, validation, paste/manual recovery and commit through profile/settings; no model call when `none`.
- [ ] GREEN: focused tests plus profile/settings/onboarding integration pass; two users cannot restore each other's drafts.
- [ ] REVIEW: extraction sends only required text to selected model and nothing to disk/log unintentionally.

### Task 12: Onboarding UI and initialized landing

**Files:** `web/components/onboarding.tsx`, `web/components/home.tsx`, `web/app/(en)/onboarding/page.tsx`, `web/app/(localized)/[lang]/onboarding/page.tsx`, `web/e2e/onboarding.spec.ts`, `web/messages/en.json`, `web/messages/ru.json`, `web/messages/he.json`, `web/lib/onboarding.ts`, `web/lib/account.ts`, `web/lib/locale-core.ts`, `web/i18n.ts`, `web/app/globals.css`, `web/tests/onboarding-client.test.ts`, `app/main.py`, `tests/test_static_export.py`, plus directly affected existing frontend tests. The backend must resolve extensionless Next static-export HTML routes, localized index pages and assets safely; readiness alone is not route acceptance. The static-export route groups replace the provisional `web/app/onboarding/page.tsx`; `/onboarding` joins `EDITION_READY_PATHS` only with EN/RU/HE implementations.
**Interfaces:** three skippable steps CV → sources → AI; initialized `/` redirects/renders Today queue entry, never a shutdown/autoplay tombstone. The client consumes the accepted Task 11 JSON/base64 API, including draft autosave, reset and optimistic profile-version conflict recovery. Real binary/model extraction remains Task 30/31 work and unavailable states must stay honest.

- [ ] RED: `test_all_skip_and_initialized_landing` asserts usable clearly marked sample state, paste recovery, editable review, persisted draft, ready state, initialized landing behavior.
- [ ] FAIL: Playwright scenario fails because pages are absent.
- [ ] BUILD: implement accessible forms, progress, recovery, source/model choices and explicit sample labeling.
- [ ] GREEN: Playwright all-skip, CV failure, reload/resume, completion and initialized-return scenarios pass at 375/1400 px and EN/RU/HE.
- [ ] REVIEW: first vertical slice gets spec and quality reviews before Jobs expansion.

### Task 13: Canonical job persistence and synthetic fixtures

**Files:** `app/tables/jobs.py`, `app/db.py`, `app/main.py`, `domain/jobs.py`, `migrations/versions/0005_jobs.py`, `migrations/env.py`, `tests/test_job_persistence.py`, `tests/fixtures/jobs.json`, `tests/test_identity_db.py`, plus the migration-head assertions in `tests/test_profile.py` and `tests/test_settings.py`. Runtime sessions use the unprivileged application role after owner-run migrations.
**Interfaces:** `JobPosting`, `UserJobState`; `normalize_posting(input) -> JobPosting`; `dedup_key(posting) -> str`.

- [ ] RED: `test_posting_validation_and_dedup` asserts URL/http, description ≥10 chars, salary min≤max, NFKC/casefold/whitespace identity, first/last-seen and per-user action isolation.
- [ ] FAIL: disposable PG test fails on missing schema/normalizer.
- [ ] BUILD: implement canonical shared postings and per-user pivots; synthetic records only, no real personal/employer data.
- [ ] GREEN: duplicate insert/upsert tests and migration on fresh PG pass.
- [ ] REVIEW: migration contains only newly designed schema.

### Task 14: Public source adapters and refusal behavior

**Files:** `domain/sources/base.py`, `domain/sources/ats.py`, `domain/sources/remoteok.py`, `tests/test_sources.py`.
**Interfaces:** `SourceAdapter.fetch(request: FetchRequest) -> AsyncIterator[RawPosting]`; `RobotsPolicy`; source registry for Greenhouse/Lever/Ashby/RemoteOK.

- [ ] RED: `test_sources_validate_attribute_and_stop_on_refusal` asserts honest UA/contact, valid slug handling, original URL/attribution, 401/403/429/disallow stops that source for the run and other sources continue.
- [ ] FAIL: fake-HTTP test fails on missing adapters.
- [ ] BUILD: implement four adapters with bounded timeouts, polite per-domain delays, no credentials, no board enumeration, and no refusal fallback.
- [ ] GREEN: all fake-source tests pass; startup test proves zero outbound sockets.
- [ ] REVIEW: pagination is counted for run budgets and malformed rows are contained.

### Task 15: Ingest, dedup, and company preferences

**Files:** `domain/dedup.py`, `domain/jobs.py`, `app/services/ingest.py`, `app/settings_store.py`, `migrations/versions/0006_ingest.py`, `migrations/env.py`, `tests/test_ingest.py`, `tests/test_settings.py`. Work type is nullable for sources that do not state it; duplicate links and workspace preferences use the same accepted per-user/runtime boundaries.
**Interfaces:** `IngestService.ingest(user_id, postings, run) -> IngestResult`; exact and optional semantic duplicate outcomes; `WorkspacePreferences`.

- [ ] RED: `test_ingest_is_idempotent_and_isolates_failures` asserts no duplicates on rerun, deterministic canonical row, near-duplicate link/threshold floor 0.97, source failure containment, first-three company/five-keyword query preferences.
- [ ] FAIL: focused service test fails on missing ingest path.
- [ ] BUILD: implement transactional persistence, per-user stoplists/preferences and optional embeddings; never require a model to save postings.
- [ ] GREEN: focused test plus source/persistence suites pass with two users.
- [ ] REVIEW: no followed-company promise is converted into a fake subscription.

### Task 16: Job list, facets, stats, digest, and detail APIs

**Files:** `domain/job_query.py`, `app/routes/jobs.py`, `tests/test_job_query.py`.
**Interfaces:** `JobFilter`, `JobPage`; `GET /api/jobs`, `/api/jobs/{id}`, `/api/jobs/facets`, `/api/jobs/stats`, `/api/jobs/digest`. Default sort remains `recent` until real scoring exists; Task 32 owns the transition to adjusted-fit default.

- [ ] RED: `test_every_filter_sort_and_total_is_consistent` asserts literal wildcard search, min/max 60–80 on list+stats, source/work/date/action/archive filters, stable adjusted/raw sort, null scores last and page bounds.
- [ ] FAIL: focused API test fails on missing query implementation.
- [ ] BUILD: implement allowlisted query compiler and DTOs with deterministic tie-breaks and matching stats universe.
- [ ] GREEN: focused tests plus ingest tests pass; invalid sort/work type returns 400, deep-linked off-page id resolves.
- [ ] REVIEW: query plan uses indexes and never string-interpolates user search.

### Task 17: Job actions, archive, notes, and per-user company block

**Files:** `app/services/actions.py`, `app/routes/actions.py`, `migrations/versions/0007_actions.py`, `tests/test_actions.py`.
**Interfaces:** persisted `Action = open|saved|applied|interview|offer|rejected|skipped`, with `next` accepted as an alias for `open`; `ActionResult(previous, current, undo_token)`; single/bulk action/archive/note/block endpoints. The canonical Task 18 bulk/selection transport is `POST /api/jobs/actions` with `{selection: {kind: "ids", ids} | {kind: "all_matching", token}, action}` and `POST /api/jobs/undo` with `{token}`, returning `{previous: JobState[], current: JobState[], undo_token: string|null, affected: integer}`.

- [ ] RED: `test_actions_are_per_user_idempotent_and_audited` asserts unscored-row upsert, 404 unknown, reason≤500/note ownership, idempotent archive, non-admin block affects only caller, second user unchanged.
- [ ] FAIL: focused API test fails on missing action service.
- [ ] BUILD: implement transactions, pivot upserts, per-user blocklist, action history and invalidation.
- [ ] GREEN: focused tests plus job query tests pass; bulk>500 is rejected without partial mutation.
- [ ] REVIEW: no global block or action is introduced.

### Task 18: Real all-matching selection and durable Undo

**Files:** `domain/undo.py`, `app/services/selection.py`, `app/routes/actions.py`, `tests/test_undo_selection.py`, plus one additive public compound-state restore wrapper in `app/services/actions.py`. Signed self-contained tokens use the existing application JWT secret and need no new migration; previous/result states remain bounded and per-user, while PostgreSQL remains the source of truth for restore.
**Interfaces:** `SelectionToken(filters, expires_at, user_id)`; `UndoToken(previous_states, expires_at)`; `apply_selection(token, action)`; `undo(token)`. Canonical routes are `POST /api/jobs/selection`, `POST /api/jobs/actions`, and `POST /api/jobs/undo`; action responses contain ordered `previous`/`current` JobState arrays with posting ids, `undo_token`, and `affected`. All-matching ignores client page boundaries but is capped by the existing 500-item bulk safety limit before any write.

- [ ] RED: `test_all_matching_and_undo_restore_actual_previous_state` constructs three pages, applies all-matching, asserts every matching row changed; Undo restores open/no-action and archive; second user and expired/concurrent token cases fail safely.
- [ ] FAIL: focused test fails on missing token/state implementation.
- [ ] BUILD: implement signed short-lived query tokens, transactional previous-state capture, idempotent Undo and no local-only success.
- [ ] GREEN: focused test plus actions tests pass, including reload/restart persistence.
- [ ] REVIEW: token cannot be reused across user/action or after expiry.

### Task 19: Typed frontend job API and filter model

**Files:** `web/lib/jobs-api.ts`, `web/lib/job-filters.ts`, `web/tests/job-filters.test.ts`.
**Interfaces:** `JobFilter`, `JobPostingDTO`, `listJobs(filter)`, `applyJobs(selection, action)`, `undoJobs(token)`; URL serializer.

- [ ] RED: `test_filter_round_trip_and_max_score` asserts all matrix parameters survive URL→state→API, `max_score` is sent, literal `100%`, default/cleared sort identical and legacy paths map correctly.
- [ ] FAIL: `pnpm test -- job-filters` fails on missing module.
- [ ] BUILD: implement typed client, abortable requests, error normalization and URL state; no fabricated fallback records.
- [ ] GREEN: focused tests plus `pnpm typecheck` pass.
- [ ] REVIEW: mock responses include complete DTOs and offline errors remain visible.

### Task 20: Jobs table, cards, selection, and inspectable job drawer

**Files:** `web/components/jobs-table.tsx`, `web/components/job-drawer.tsx`, `web/tests/jobs-table.test.tsx`.
**Interfaces:** controlled `JobsTable` and `JobDrawer`; keyboard navigation, all presentations, selection, criteria/evidence, source and actions. Tri-state UI sorting uses the additive optional `direction=asc|desc` parameter only for `posted`, `adjusted`, and `raw`; omitted direction preserves the accepted defaults, `recent` accepts no direction, and detail neighbour seeks preserve identical ordering/null semantics. No client-side substitute corpus sort is allowed.

- [ ] RED: `test_table_cards_drawer_are_equivalent_and_accessible` asserts same rows/actions, shift-range, all-matching, `aria-sort`, column/density persistence, mobile 44 px controls, drawer prev/next/deep link.
- [ ] FAIL: focused component test fails on missing components.
- [ ] BUILD: implement table/card/compact views and desktop/mobile drawer using upstream primitives; no nested interactive cards.
- [ ] GREEN: component tests plus Playwright keyboard/mobile/RTL suite; 10,000-row virtual fixture remains responsive.
- [ ] REVIEW: fit drawer shows real evidence, not decorative scoring.

### Task 21: Today/triage workflows and command palette integration

**Files:** `web/components/triage.tsx`, `web/app/triage/page.tsx`, `web/components/command-palette.tsx`, `web/components/app-shell.tsx`, `web/tests/triage.spec.ts`.
**Interfaces:** open queue, filters, selection/bulk/Undo, rescore, process status and context-aware palette.

- [ ] RED: `test_triage_action_undo_palette_and_reload` asserts Apply/Skip/Save, server Undo including open, all-matching bulk, command count/action, filters/scroll/open-item restoration.
- [ ] FAIL: Playwright workflow fails on missing page/palette.
- [ ] BUILD: implement responsive queue and real mutations with optimistic rollback and visible stale/offline states.
- [ ] GREEN: Playwright covers three rows, >page-size selection, reload/restart Undo, palette keyboard and error rollback.
- [ ] REVIEW: no bulk feature is paywalled and no original-site click silently marks applied.

### Task 22: History, applications, legacy aliases, notes, and saved views

**Files:** `web/components/applications.tsx`, `web/app/history/page.tsx`, `web/app/applications/page.tsx`, `web/app/[status]/page.tsx`, `web/tests/applications.spec.ts`, `app/routes/saved_views.py`, `app/settings_store.py`, `tests/test_saved_views.py`; coordinator registers the saved-views router in `app/main.py` after backend review. SettingsStore changes are sequential with Task 17 and reused by Task 35.
**Interfaces:** status tabs next/applied/interview/offer/rejected/skipped/archived; `/applied`, `/skipped`, `/rejected`, `/archived`; private note through `GET /api/jobs/{id}/state` and `PUT /api/jobs/{id}/note`; durable per-user saved filters through `GET|POST /api/saved-views` and `DELETE /api/saved-views/{id}`, persisted by SettingsStore with bounded names/quota and no localStorage source of truth.

- [ ] RED: `test_history_aliases_notes_and_saved_views` asserts exact action/archive mapping, archived inclusion, private note persistence, named filter save/apply/delete, invalid status fallback.
- [ ] FAIL: Playwright workflow fails on missing routes.
- [ ] BUILD: implement one shared applications component and thin route wrappers, with no nonexistent next/interview/offer aliases.
- [ ] GREEN: focused workflows pass in EN/RU/HE at 320/1400 px and after reload.
- [ ] REVIEW: no scheduling/attachment/reminder feature is claimed without an implementation.

### Task 23: Discovery state, schema, and lease semantics

**Files:** `app/tables/discovery.py`, `domain/run_state.py`, `migrations/versions/0009_discovery.py`, `tests/test_run_state.py`.
**Interfaces:** `DiscoveryRun`, `RunEvent`, `RunLimits`, `RunUsage`; legal transitions and terminal outcomes; monotonic event sequence.

- [ ] RED: `test_run_transitions_limits_and_lease` asserts queued/active/paused/terminal graph, invalid transition rejection, actual time/network/token limits, stop actor, orphan lease and ordered events.
- [ ] FAIL: disposable PG/domain test fails on missing model.
- [ ] BUILD: implement transactional state machine, heartbeat/lease, partial unique active run per user, append-only events and usage accounting.
- [ ] GREEN: focused tests plus migration fresh/upgrade tests pass; concurrent start gets one run id.
- [ ] REVIEW: no second run/agent table or lifecycle is introduced.

### Task 24: Unified discovery execution and controls

**Files:** `app/services/discovery.py`, `app/routes/discovery.py`, `tests/test_discovery.py`.
**Interfaces:** `DiscoveryService.start/stop/pause/resume`; run history/detail/events; time/network/token usage; bounded Hunt envelopes.

- [ ] RED: `test_discovery_controls_limits_and_partial_results` asserts idempotent start, stop/pause/resume actor, 120s/5000-token/500-request tick and 3600s/50000-token/5000-request session bounds, Lite 300s/100-request defaults and actual partial counts.
- [ ] FAIL: focused tests fail on missing executor.
- [ ] BUILD: implement one service using ingest/adapters, cooperative control, source-failure isolation, measured HTTP/model wrappers and lease recovery.
- [ ] GREEN: each limit, mid-source stop, slow adapter, queue error, concurrent start and cross-process control tests pass.
- [ ] REVIEW: no alternate identity or retry after source refusal.

### Task 25: Scheduling, worker recovery, streaming, and MCP-compatible start

**Files:** `app/services/scheduler.py`, `app/worker.py`, `app/routes/events.py`, `tests/test_scheduler_events.py`.
**Interfaces:** schedule CRUD/cadence, due-run enqueue, FIFO claim, SSE with polling fallback, shared `start_discovery(user_id)` used by MCP.

- [ ] RED: `test_schedule_recovery_stream_and_shared_start` asserts disabled schedule never runs, due Lite schedule runs, orphan reclaim, event reconnect/order, hidden-tab contract and identical UI/MCP run id.
- [ ] FAIL: focused tests fail on missing scheduler/stream.
- [ ] BUILD: implement scheduler, bounded worker, event stream and shared application-service entrypoint.
- [ ] GREEN: focused tests plus discovery suite pass with a fake clock and no arbitrary sleeps.
- [ ] REVIEW: startup does not enqueue a network run by default.

### Task 26: Discovery UI: overview, controls, runs, and logs

**Files:** `web/components/discovery.tsx`, `web/app/discovery/page.tsx`, `web/app/discovery/[section]/page.tsx`, `web/tests/discovery.spec.ts`.
**Interfaces:** overview/controls/runs/logs, real budgets, schedules, per-run events and reconnect states.

- [ ] RED: `test_discovery_controls_history_logs_and_budgets` asserts start/stop/pause/resume change real state, bounded form values reach API, run filter/page works, Logs route renders ordered events and offline/reconnect is visible.
- [ ] FAIL: Playwright fails on missing routes.
- [ ] BUILD: implement all four surfaces and actual counters, no hardcoded ceilings or enabled 410 controls.
- [ ] GREEN: Playwright covers run completion, each limit display, stop/pause/resume, paging, stream loss and 375 px layout.
- [ ] REVIEW: demo/sample status cannot be mistaken for a real run.

### Task 27: Signals, Queries, Probes, and Hunt data APIs

**Files:** `app/tables/agent_data.py`, `app/services/agent_data.py`, `app/routes/agent_data.py`, `domain/sources/signals.py`, `migrations/versions/0010_agent_data.py`, `tests/test_agent_data.py`.
**Interfaces:** Signal/Query/Probe models, opt-in HN/funding-RSS signal adapters, deterministic resolution, query insertion/fire/yield, three probe kinds, cursor pagination/facets/CSV.

- [ ] RED: `test_agent_entities_grounding_yield_and_pagination` asserts append-only signal consumption, enum-valid inserted query before fire, three probe kinds/30-day expiry, ambiguous/error never promotes, no duplicate cursor rows, filter-matched CSV.
- [ ] FAIL: focused test fails on missing entity behavior.
- [ ] BUILD: implement records, deterministic resolution, optional configured search/model calls, decay/yield and bounded exports through unified runs.
- [ ] GREEN: focused tests plus discovery tests pass; `none` model/search makes no outbound call and gives an explicit empty/configuration state.
- [ ] REVIEW: no RQ/legacy agent lifecycle or automatic unsupported channel appears.

### Task 28: Companies, signals, queries, probes, and hunt UI

**Files:** `web/components/agent-data.tsx`, `web/app/agent/[section]/page.tsx`, `web/tests/agent-data.spec.ts`.
**Interfaces:** overview/controls/companies/signals/queries/probes/logs, company detail/postings, filters/facets/cursor paging/CSV.

- [ ] RED: `test_agent_data_routes_are_real_and_paginated` asserts each route renders actual API data, source/company links, empty-config explanation, no 404 Logs, no duplicate cursor pages and correct export.
- [ ] FAIL: Playwright fails on missing sections.
- [ ] BUILD: implement diagnostic tables/detail drawers, hunt controls and shared discovery components; normal users do not see fake operator editors.
- [ ] GREEN: all sections pass desktop/mobile/HE keyboard and empty/error/dense fixtures.
- [ ] REVIEW: no source-only schema is displayed as though runtime produces it without an actual producer test.

### Task 29: Process and statistics surfaces

**Files:** `app/routes/stats.py`, `web/components/stats.tsx`, `web/app/ingest/page.tsx`, `web/app/score/page.tsx`, `web/app/stats/page.tsx`, `web/tests/stats.spec.ts`.
**Interfaces:** ingest/score state mapped from unified runs, process controls, score/tier/funnel/conversion/hour/axes/cost panels and window selector.

- [ ] RED: `test_process_and_stats_use_real_data` asserts state/control consistency, all seven panels update by window, cost uses receipts, accessible text equivalents and empty/unscored states.
- [ ] FAIL: focused API/Playwright tests fail on missing surfaces.
- [ ] BUILD: implement aggregate APIs and charts without a second process lifecycle; one-shot/scheduled controls call discovery/scoring services.
- [ ] GREEN: focused API, unit and browser tests pass; no decorative budget or static chart values.
- [ ] REVIEW: unscored rows are not labelled high-fit.

### Task 30: Local/own-key model clients and SSRF boundary

**Files:** `domain/llm.py`, `app/routes/llm.py`, `tests/test_llm.py`.
**Interfaces:** `ModelClient.complete(request) -> ModelResult`; `LocalModelClient`, `OwnKeyClient`; model list/test/settings endpoints.

- [ ] RED: `test_model_routing_privacy_and_ssrf` asserts none performs zero calls, local `/api/chat` has `num_ctx`, own-key endpoint/auth is correct, metadata/link-local/credentials/query/fragment/redirect rejected and remote user cannot set base URL.
- [ ] FAIL: fake HTTP test fails on missing client/routes.
- [ ] BUILD: implement clients, URL/DNS validation, no ambient proxy/redirect, timeouts, measured usage and write-only secret storage.
- [ ] GREEN: focused tests plus settings tests pass; exports/logs contain no key.
- [ ] REVIEW: DNS-rebinding and timeout behavior gets adversarial tests.

### Task 31: CV extraction and profile commit

**Files:** `domain/extract.py`, `app/routes/profile_import.py`, `app/routes/onboarding.py`, `app/main.py`, `tests/test_profile_import.py`.
**Interfaces:** PDF/DOCX/RTF/MD/TXT extraction, bounded chain/timeouts, draft profile, paste/manual recovery, atomic commit. Task 31 explicitly wires the real parser/model chain into the Task 11 onboarding boundary and app factory; binary document parsing is local and only the required extracted text crosses the model boundary.

- [ ] RED: `test_cv_extraction_limits_privacy_and_commit` asserts per-file/total size, supported types, empty/timeout/mismatch recovery, trait stripping, only extracted text reaches fake model, embedding failure does not block commit.
- [ ] FAIL: focused tests fail on missing extractors/chain.
- [ ] BUILD: implement parsers, validation, selected-model call, prompt-injection echo rejection and atomic profile write/backup.
- [ ] GREEN: focused tests plus onboarding/profile tests pass; no CV appears in logs.
- [ ] REVIEW: real supported sample documents are tested, not only parser mocks.

### Task 32: Scoring engine, formula, claims, and receipts

**Files:** `domain/scoring.py`, `app/services/scoring.py`, `app/routes/scoring.py`, `app/tables/scoring.py`, `migrations/versions/0008_scoring.py`, `tests/test_scoring.py`, plus score joins/order keys in `domain/job_query.py`, `app/routes/jobs.py`, `tests/test_job_query.py`.
**Interfaces:** `ScoreCriteria`, `ScoreResult`, `score_job(user_id, job_id)`, `rescore(ids, model_override?)`; persisted axes/evidence/reasoning/tailoring and model receipts. Once real adjusted scores are persisted and queryable, change the Jobs default from `recent` to adjusted fit with deterministic null-last tie-breaks in the same task, replace the null-score placeholder in detail neighbour seeks with the same order keys, and update backend/frontend contract tests including equal-key ties.

- [ ] RED: `test_scoring_formula_claims_and_evidence` asserts partial/malformed JSON behavior, axis clamps, exact tier boundaries/freshness monotonicity, duplicate claim protection/stale recovery, per-user receipt and missing-model outcome.
- [ ] FAIL: focused test fails on missing engine.
- [ ] BUILD: implement selected-model scoring, deterministic formula, transactional claims/upserts, evidence/missing/bonus and no person-level judgement.
- [ ] GREEN: focused tests plus job list/scoring integration pass; concurrent calls cannot double-write or double-charge.
- [ ] REVIEW: unscored is distinct from zero; model output is never trusted as authorization or fact.

### Task 33: Scoring and AI settings UI

**Files:** `web/components/score-settings.tsx`, `web/app/settings/scoring/page.tsx`, `web/tests/score-settings.spec.ts`.
**Interfaces:** profile/prompt/source/model editors, model list/test, save/revert, rescore progress and provider/privacy explanation.

- [ ] RED: `test_ai_settings_and_scoring_workflow` asserts local/own-key/none, URL/model validation, key write-only, save/revert, prompt edit, actual rescore progress and no-model explanation.
- [ ] FAIL: Playwright fails on missing settings/workflow.
- [ ] BUILD: implement typed forms and integrations, preserving each editor's independent state and running-process warning.
- [ ] GREEN: Playwright covers all three modes, fake connection failure/success, rescore completion and EN/RU/HE.
- [ ] REVIEW: no disabled `local CLI` placeholder or fake model success.

### Task 34: Grounded posting-field structuring

**Files:** `domain/posting_fields.py`, `app/routes/posting_fields.py`, `app/services/discovery.py`, `tests/test_posting_fields.py`.
**Interfaces:** exactly role_title/company_title/role_location/work_type/salary_min/salary_max/salary_currency/keywords_extracted; evidence, overrides and rerun results.

- [ ] RED: `test_structuring_grounding_overrides_and_limits` asserts verbatim evidence, invented values→unknown, remote/hybrid/onsite, uppercase 3-letter currency, positive salary/min≤max, user correction wins, no-model and per-posting failure containment.
- [ ] FAIL: focused tests fail on missing structuring.
- [ ] BUILD: implement extraction schema, normalized evidence matching, overrides, process-once/force-rerun and token accounting.
- [ ] GREEN: focused tests plus discovery/scoring integration pass; only posting text reaches model.
- [ ] REVIEW: every one of eight fields has positive and negative fixtures.

### Task 35: Full settings and preferences UI

**Files:** `web/components/settings.tsx`, `web/app/settings/[section]/page.tsx`, `web/app/settings/preferences/page.tsx`, `web/tests/settings.spec.ts`.
**Interfaces:** scoring/profile, sources, AI, automation and preferences tabs; deep links/search; source slugs, followed companies/keywords, cadence/dedup/reset controls.

- [ ] RED: `test_settings_search_deep_links_edit_and_reset` asserts actual filtered navigation, all tabs/controls reachable, save/revert per editor, slug validation, defaults reset with cancel/confirm and persisted preferences.
- [ ] FAIL: Playwright fails on missing sections.
- [ ] BUILD: implement settings using typed clients and accessible tabs/forms; no read-only paywall or orphan route.
- [ ] GREEN: Playwright covers every section, invalid values, cancel/confirm, reload, mobile/RTL and independent field saves.
- [ ] REVIEW: reset really resets; settings search does not merely highlight an unchanged page.

### Task 36: Notifications, quiet hours, and email boundary

**Files:** `app/tables/notifications.py`, `app/routes/notifications.py`, `app/services/notifications.py`, `migrations/versions/0011_notifications.py`, `tests/test_notifications.py`.
**Interfaces:** three topics, in-app paging/dismiss/all, SSE/fallback, preferences/quiet hours/timezone, digest and signed unsubscribe.

- [ ] RED: `test_notification_opt_in_dedup_quiet_hours_and_unsubscribe` asserts defaults send nothing, independent topics, only threshold-scored good postings, open-alert dedup, quiet hours, signed no-login stop and configured-mail-only sending.
- [ ] FAIL: focused tests fail on missing service/routes.
- [ ] BUILD: implement persistent notifications, preferences, stream, fake SMTP boundary, HMAC unsubscribe and per-user state.
- [ ] GREEN: focused tests plus discovery/scoring producer integration pass; no old dead notification router is used.
- [ ] REVIEW: operator mail health is truthful and email content is calm/non-shaming.

### Task 37: Notification center and mobile access

**Files:** `web/components/notifications.tsx`, `web/components/app-shell.tsx`, `web/app/notifications/page.tsx`, `web/tests/notifications.spec.ts`.
**Interfaces:** header bell/count, mobile entry, paginated inbox, dismiss/all, topic/quiet-hour/email settings.

- [ ] RED: `test_notification_badge_dismiss_stream_and_mobile` asserts SSE badge update, polling fallback, optimistic dismiss rollback, mark-all, 20-item page, mobile access and saved quiet hours.
- [ ] FAIL: Playwright fails on missing center.
- [ ] BUILD: implement accessible popover/inbox and preferences with actual stream/error states.
- [ ] GREEN: desktop/320 px/HE scenarios and stream reconnect pass.
- [ ] REVIEW: no notification is silently lost when a request fails.

### Task 38: Privacy export, deletion, feedback, and retention

**Files:** `app/services/privacy.py`, `app/routes/privacy.py`, `app/services/maintenance.py`, `tests/test_privacy.py`.
**Interfaces:** full redacted export, typed DELETE, workspace preferences, fit feedback (last 500), batched idempotent retention and maintenance run records.

- [ ] RED: `test_export_delete_feedback_and_retention` asserts every owned section present/no keys, wrong confirm 400, files+records removed while corpus remains, second user intact, feedback cap and retention policy/idempotency.
- [ ] FAIL: focused tests fail on missing privacy service.
- [ ] BUILD: implement transactional export/delete, per-user files, maintenance policies and observable runs; optional modules are explicitly empty rather than fatal.
- [ ] GREEN: focused tests plus two-user isolation and restart tests pass.
- [ ] REVIEW: coordinator independently inspects actual rows/files after deletion.

### Task 39: Data & Privacy and account UI

**Files:** `web/components/privacy.tsx`, `web/app/data/page.tsx`, `web/app/account/page.tsx`, `web/tests/privacy.spec.ts`.
**Interfaces:** export/download, typed deletion, external-service disclosure, fit feedback, profile/plan/language/timezone and sign-out.

- [ ] RED: `test_privacy_export_delete_and_account_controls` asserts real export, disclosure matches selected integrations, wrong/correct confirmation, cancellation no-op, locale/timezone persistence and valid privacy links.
- [ ] FAIL: Playwright fails on missing pages.
- [ ] BUILD: implement all controls with calm irreversible-action explanation and no orphan components.
- [ ] GREEN: Playwright verifies downloaded schema/redaction, delete outcome, cancel and all account controls at mobile/RTL.
- [ ] REVIEW: demo disables destructive/account/provider operations with explanation.

### Task 40: Lite operator, monitoring, and maintenance controls

**Files:** `app/routes/operator.py`, `web/components/operator.tsx`, `web/app/operator/page.tsx`, `web/tests/operator.spec.ts`.
**Interfaces:** context/model/background-job health, maintenance list/toggle/run-now/history, audit and local install check.

- [ ] RED: `test_operator_health_and_run_now_are_truthful` asserts DB/Redis/model/job states, latest failure/time, run-now creates actual maintenance record, disabled job does not run, background-tab polling pauses.
- [ ] FAIL: focused API/browser tests fail on missing surface.
- [ ] BUILD: implement Lite-only operator API/dashboard; multi-user-only operations return explicit unavailable, not fake success.
- [ ] GREEN: focused tests plus maintenance/integration tests pass; install check tests non-root asset/config access.
- [ ] REVIEW: no sensitive config value or private log line is rendered.

### Task 41: Loopback MCP setup server

**Files:** `mcp/server.py`, `mcp/tools.py`, `tests/test_mcp.py`.
**Interfaces:** status, hardware check, model recommendation, explicitly confirmed pull, CV setup, list/choose sources, start discovery through Task 25.

- [ ] RED: `test_mcp_consent_loopback_and_shared_run` asserts non-loopback refusal, no arbitrary URL fetch, pull requires `confirm:true`, CV refused under non-local mode, source defaults off and UI/MCP start returns same run id.
- [ ] FAIL: focused stdio/HTTP tests fail on missing server/tools.
- [ ] BUILD: implement narrow tool schemas and application-service calls, with no secret echo and bounded timeouts.
- [ ] GREEN: all eight tools plus invalid/consent cases pass; no real model download occurs in tests.
- [ ] REVIEW: exact tool effects and consent boundaries are documented from the new code.

### Task 42: Authenticated multi-user, invitations, sessions, and RLS

**Files:** `app/auth.py`, `app/routes/auth.py`, `app/tables/identity.py`, `app/services/privacy.py`, `migrations/versions/0012_auth.py`, `tests/test_multiuser_auth.py`, `tests/test_privacy.py`.
**Interfaces:** magic-link request/consume/logout, secure cookie/session revocation, CSRF, invitations and role/tenant enforcement.

- [ ] RED: `test_magic_link_session_csrf_and_tenant_isolation` asserts invite-only request, configured SMTP only, one-time expiry, secure `__Host-` cookie, revoked/invalid token 401, CSRF rejection, second-user data inaccessible.
- [ ] FAIL: focused tests fail on missing authenticated mode.
- [ ] BUILD: implement signed one-time tokens, fake-mail boundary, secure sessions, invitation lifecycle and RLS stamping without production defaults.
- [ ] GREEN: focused tests plus all existing API authorization suites pass; no magic link/token is logged.
- [ ] REVIEW: independent security-sensitive logic review by a non-author within the owner-admitted route.

### Task 43: Admin users, jobs, monitoring, docs, ops, and audit

**Files:** `app/services/admin.py`, `app/routes/admin.py`, `tests/test_admin.py`.
**Interfaces:** dashboard/KPIs, users/detail/actions, invitations, jobs browser, plans/pricing read config, webhooks, settings, docs, monitoring, ops, discovery admin and immutable audit.

- [ ] RED: `test_admin_authorization_user_lifecycle_and_monitoring` asserts non-admin 404/403 without chrome, search/filter/page reset, deactivate/reactivate/delete/restore/purge policy, audited impersonation/stop and actual service health.
- [ ] FAIL: focused API tests fail on missing admin behavior.
- [ ] BUILD: implement role-guarded services and read models, batched operations and immutable audit; no placeholder KPI or fake run result.
- [ ] GREEN: focused tests plus auth/discovery/privacy suites pass with two tenants and an ultra-admin allowlist.
- [ ] REVIEW: every admin mutation is authorized and audited; upstream-unavailable is explicit.

### Task 44: Full admin console

**Files:** `web/components/admin.tsx`, `web/app/admin/[section]/page.tsx`, `web/tests/admin.spec.ts`.
**Interfaces:** dashboard/KPIs/users/detail/jobs/invitations/plans/pricing/webhooks/settings/docs/monitoring/ops/discovery.

- [ ] RED: `test_admin_every_tab_and_authorization` asserts all tabs real data/actions, non-admin no admin chrome, filters/pagination/retry, cancel-live-mode no-op, docs EN/RU/HE, hidden-tab monitoring pause.
- [ ] FAIL: Playwright fails on missing console.
- [ ] BUILD: implement admin shell/tables/forms/detail drawers with server-driven permissions and real error/empty states.
- [ ] GREEN: all tab workflows pass at desktop/mobile/HE, including user action with audit and monitoring failure.
- [ ] REVIEW: no AI-workbench or maintenance control is linked without a real backend implementation.

### Task 45: LemonSqueezy, plans, wallet, webhooks, and referrals

**Files:** `app/services/billing.py`, `app/routes/billing.py`, `app/services/admin.py`, `app/routes/admin.py`, `app/services/privacy.py`, `migrations/versions/0013_billing.py`, `tests/test_billing.py`, `tests/test_privacy.py`.
**Interfaces:** `BillingProvider` with none/LemonSqueezy/fake; checkout/portal, plans/entitlements, wallet ledger, signed webhook idempotency, quarterly/referral config.

- [ ] RED: `test_billing_signatures_entitlements_wallet_and_refund` asserts default 404 disabled, fixture Plus $9/$5 credit and Pro $29/$25 credit, credit before wallet/3x rollover, fixed top-ups/idempotent order, invalid signature and failed-model refund.
- [ ] FAIL: fake-provider tests fail on missing adapter/ledger.
- [ ] BUILD: implement HTTP-boundary provider adapter, webhook signature/replay handling, transaction-safe entitlement/wallet ledger and operator-only price/variant configuration.
- [ ] GREEN: focused tests plus scoring/admin integration pass; no real charge and quarterly/referral payout stay disabled unless configured.
- [ ] REVIEW: production prices are not inferred from fixtures; no automatic nonexistent referral payout.

### Task 46: Pricing, billing account, and commercial admin UI

**Files:** `web/components/pricing.tsx`, `web/app/pricing/page.tsx`, `web/components/billing-account.tsx`, `web/components/admin.tsx`, `web/tests/billing.spec.ts`.
**Interfaces:** configured plan matrix, checkout/portal, wallet/receipts, quarterly/referral flags and admin pricing/webhook states.

- [ ] RED: `test_pricing_checkout_portal_and_disabled_states` asserts Lite/billing-disabled honesty, configured fixture pricing, fake-provider handoff, upstream failure/no false margin, referral/quarterly disabled by default and demo mutation block.
- [ ] FAIL: Playwright fails on missing commercial surfaces.
- [ ] BUILD: implement public legal/pricing pages and account/admin billing forms backed by configuration; legal content gets separate publication review.
- [ ] GREEN: fake-provider checkout/portal/webhook flows and every disabled/error state pass at mobile/RTL.
- [ ] REVIEW: no real payment, price publication, or referral claim occurs.

### Task 47: Legal pages and final route/link completion

**Files:** `web/app/legal/[document]/page.tsx`, `web/components/legal.tsx`, `web/tests/routes.spec.ts`, `docs/legal/*.md`.
**Interfaces:** privacy/terms/refund with canonical locale links; every navigation/deep-link/legacy route has a real destination or deliberate 404.

- [ ] RED: `test_no_navigation_or_legacy_route_is_broken` enumerates navigation and matrix paths, asserts no missing link/orphan privacy URL, correct legal locale/canonical and intentional 404 for unsupported paths.
- [ ] FAIL: route crawler fails on missing legal/route implementations.
- [ ] BUILD: implement legal templates and close every remaining route gap without inventing unapproved legal terms.
- [ ] GREEN: route crawler and all browser suites pass; legal/public text is separately reviewed before publication.
- [ ] REVIEW: exact final route inventory reconciled with the parity matrix.

### Task 48: Clean-room provenance scanner

**Files:** `scripts/check_clean_room.py`, `tests/test_clean_room_scanner.py`, `docs/clean-room-manifest.json`.
**Interfaces:** `scan(new_root, reference_roots, allowlist) -> ScanReport`; source-extension filtering, generated/dependency exclusion, exact hash and third-party evidence.

- [ ] RED: `test_scanner_detects_first_party_match_and_allows_pinned_upstream` asserts a copied first-party file fails, whitespace-only variation still fails (no normalization bypass), dependency dirs excluded and identical pinned upstream requires evidence.
- [ ] FAIL: focused scanner test fails on missing scanner.
- [ ] BUILD: implement deterministic streaming hashes and machine-readable report without embedding old paths or content in new source.
- [ ] GREEN: adversarial fixtures pass; coordinator runs scanner against both external reference corpora and records zero unexplained first-party matches.
- [ ] REVIEW: actual report and every third-party match inspected, never accepted by exit code alone.

### Task 49: One-command Lite image and persistent runtime

**Files:** `Dockerfile`, `deploy/lite/entrypoint.sh`, `compose.lite.yml`, `tests/integration/test_lite_image.py`.
**Interfaces:** `docker build -t hireex:candidate .`; one loopback port; embedded PG17/pgvector/Redis; `/data`; migrations; non-root runtime; exact ready line.

- [ ] RED: `test_fresh_image_boot_assets_and_no_outbound` asserts fresh volume readiness, every asset/config readable/traversable as app user, no startup outbound, `Open http://localhost:<port>`, invalid remote+passwordless refuses boot.
- [ ] FAIL: run against the unimplemented image contract and record missing/failing behavior, not a mocked Dockerfile text check.
- [ ] BUILD: implement multi-stage locked frontend/backend build, embedded service startup, generated per-volume secrets, migration and shutdown handling.
- [ ] GREEN: real fresh boot, SVG/static full-body reads, API/setup and browser root pass; image contains no `.env`, keys or private files.
- [ ] REVIEW: repeat restart/settings persistence and same-volume upgrade with synthetic data; no volume deletion.

### Task 50: Installer, CI, and ARM64/AMD64 verification

**Files:** `install.sh`, `.github/workflows/ci.yml`, `.github/workflows/image.yml`, `scripts/lite_smoke.sh`, `tests/integration/test_release.py`.
**Interfaces:** pinned archive/index/config SHA verification, platform selection, CI tests/lint/types/migrations, Buildx/QEMU matrix and real manifest publication only after approval.

- [ ] RED: `test_installer_rejects_wrong_platform_checksum_and_unhealthy_image` asserts local-engine requirement, wrong checksum/platform/config refusal, no existing container/volume overwrite, and health/static checks before success.
- [ ] FAIL: run synthetic installer fixtures and observe missing/wrong behavior.
- [ ] BUILD: implement installer and CI workflows with pinned actions/dependencies; local tags only until release gate.
- [ ] GREEN: installer negative/positive fixtures, both architecture image smoke tests and complete CI pass on exact tree; no push in verification workflow.
- [ ] REVIEW: actual image manifests and product receipts inspected; D319/D322 are not accepted as substitutes.

### Task 51: Production and isolated demo composition

**Files:** `deploy/production.yml`, `deploy/demo.yml`, `deploy/Caddyfile`, `scripts/deploy_hireex.py`, `tests/test_deploy_contract.py`.
**Interfaces:** invite-only authenticated product with SMTP, separate synthetic demo reset/masking, GHCR digest pins, Caddy/TLS, rollback and off-box verification.

- [ ] RED: `test_deploy_modes_secrets_and_rollback` asserts production refuses missing auth/SMTP/secrets, demo has no provider/billing/destructive mutation, distinct volumes/domains, previous digest retained and health check required before traffic switch.
- [ ] FAIL: contract tests and dry-run fail on missing deployment behavior.
- [ ] BUILD: implement deterministic compositions and wrapper through the existing ops inventory; no secrets or host-specific private values committed.
- [ ] GREEN: local dry-run/rollback and synthetic edge tests pass; fresh `deploy_check.py preflight` records actual target path before any host mutation.
- [ ] REVIEW: exact dry-run, rollback, domains, registry and owner authorization are a separate release package.

### Task 52: Full black-box acceptance, visual review, and release handoff

**Files:** `web/tests/full-parity.spec.ts`, `docs/acceptance.md`, `README.md`, `docs/clean-room-manifest.json`, `docs/release-plan.md`.
**Interfaces:** traceable matrix ID→API/browser receipt, quickstart/configuration/admin/MCP/privacy docs, release SHA/image digests and retained rollback.

- [ ] RED: `test_every_matrix_id_has_verified_evidence` fails for every uncovered/placeholder route or unverified claim; `elite_ui.py check` and five tests record actual observations.
- [ ] FAIL: run the complete matrix on the candidate and list every missing behavior; no editing the matrix down to match implementation.
- [ ] BUILD: close all discovered gaps and write documentation from observed behavior only; independent RU/HE/spec/quality/final reviews inspect exact tree.
- [ ] GREEN: full backend/frontend/type/lint/migration/image/install/upgrade/rollback/offline/accessibility/mobile/i18n/RTL/security/clean-room suites pass; off-box `hireex.ai` and `demo.hireex.ai` verified after separately authorized deploy.
- [ ] REVIEW: coordinator reads final diff/receipts and reports verified, local-only, blocked, and clean-room status separately. No done claim while any required item is open.

## Commit and integration cadence

- Coordinator commits only after each task's two reviews and affected suites pass, using one coherent commit per task on canonical `main`.
- Route registries and dependency locks are updated by the coordinator in the same task commit after checking writer ownership; implementers never race these files.
- Tasks 1–12 are sequential foundation except Tasks 7–10 can overlap Tasks 2–6 with disjoint `web/` ownership. Tasks 13–29 may split into backend and frontend lanes only after their interface task is accepted. Tasks 30–52 follow the same disjoint-file rule.
- A task that reveals a wrong interface stops downstream work; the coordinator updates the plan and notifies affected agents before further writes.
- Final release is a new public repository/image namespace approved at the publication gate, never a force-push or visibility flip that exposes private history.
