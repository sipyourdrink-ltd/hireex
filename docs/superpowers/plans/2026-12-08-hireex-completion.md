# Hireex completion Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Finish the unified Hireex migration with green tests, verified Match and experience modes, Docker/release evidence, and private local Lite deployment.

**Architecture:** Keep Next.js 16 with React 19 and Tailwind 4. Use Muse worker lanes with disjoint file ownership in Tower worktrees; integrate only through Tower merge. Apply TDD and independent review per mission. Production/demo remain excluded.

**Tech Stack:** Next.js 16, React 19, TypeScript, Vitest, Playwright, FastAPI, pytest, Ruff, mypy, Docker Buildx, PostgreSQL.

**Spec:** `docs/superpowers/specs/2026-12-07-hireex-parity-matrix.md`

## Global Constraints

The repository remains private; no public visibility or production/DNS/demo change is allowed. SMTP and demo masking are external blockers until fixed. Paid provider calls are forbidden; only `local`, `apple_local`, or an explicitly stored `own_key` model ending in `:free` may run automatically. Do not send real CV data for diagnostics. Public production and demo remain blocked pending SMTP, demo-masking, target host, DNS and separate owner permission. Keep one API/data model across Guided/Standard/Power. Preserving broken assertions is not a goal criterion; update tests only when the intended product contract changes.

## Review Focus

1. **Old or stale unscored jobs:** the run may score a job only through its ingest `posting_ids`.
2. **Duplicate execution:** one claimed run may have only one source execution and one auto-Match.
3. **Multiple users:** one user’s collection must not score another user’s posting.
4. **Partial provider output:** every failing posting must produce a real failure and remain unscored until retry.
5. **Mobile table overflow:** page width must stay at viewport width; table uses internal scrolling, keyboard focus, and a visible hint.

---

## Task 1: Finish Applications compatibility

**Files:**
- Modify: `web/components/jobs-page.tsx`
- Modify: `web/components/applications.tsx`
- Modify: `web/tests/applications.spec.ts`

**Interfaces:**
- Consumes: shared workbench props from `web/components/jobs-page.tsx`.
- Produces: `resolveApplicationsStatus(pathname): ApplicationStatus` and `applicationsHref(locale, status): string`.

- [ ] **Step 1:** Write failing tests for aliases, note loading, stale note protection, saved views, canonical filters, and URL updates.
- [ ] **Step 2:** Run `cd web && pnpm vitest run tests/applications.spec.ts`.
- [ ] **Step 3:** Implement only the compatibility behavior needed to satisfy them without restoring the old card UI.
- [ ] **Step 4:** Run the same test and verify it passes.
- [ ] **Step 5:** Commit through Tower; do not create a branch or worktree manually.

## Task 2: Finish Triage and drawer compatibility

**Files:**
- Modify: `web/components/triage.tsx`
- Modify: `web/tests/triage.spec.ts`
- Modify: `web/tests/triage-drawer.test.tsx`

**Interfaces:**
- Produces: pinned `review` view and `?job=` deep-link behavior on the shared workbench.

- [ ] **Step 1:** Add failing tests for actions, undo, stale/offline states, hydration, detail lookup, busy state, action rollback, and deep links.
- [ ] **Step 2:** Run both changed test files.
- [ ] **Step 3:** Make only the route compatibility changes required to satisfy them.
- [ ] **Step 4:** Run both changed test files and the drawer suites.
- [ ] **Step 5:** Commit through Tower.

## Task 3: Finish shell, navigation, and Discovery compatibility

**Files:**
- Modify: `web/components/navigation.ts`
- Modify: `web/tests/app-shell.test.tsx`
- Modify: `web/tests/discovery.spec.ts`

**Interfaces:**
- Produces: ten canonical rail links and working legacy shortcuts.

- [ ] **Step 1:** Add failing regression tests for the simplified navigation and Discovery history filter/paging.
- [ ] **Step 2:** Run the three changed suites.
- [ ] **Step 3:** Align implementation and tests with one Jobs destination and one Agent destination.
- [ ] **Step 4:** Run the three changed suites.
- [ ] **Step 5:** Commit through Tower.

## Task 4: Independent frontend review

**Files:** none

- [ ] **Step 1:** Spawn a separate reviewer for all changed frontend files.
- [ ] **Step 2:** Require clean review with merge verdict `merge` before proceeding.
- [ ] **Step 3:** Fix only review findings through the assigned worker, then request re-review.

## Task 5: Complete parity and browser gates

**Files:**
- Modify: `docs/superpowers/specs/2026-12-07-hireex-parity-matrix.md` only for evidence or named external/partial blockers.

- [ ] **Step 1:** Run `cd web && pnpm test && pnpm typecheck && pnpm lint && pnpm build:static`.
- [ ] **Step 2:** Browser-test `/`, `/jobs`, `/triage`, `/applications`, `/agent`, `/discovery`, `/settings`, and Match on desktop/mobile and EN/RU/HE.
- [ ] **Step 3:** Verify Guided collect flow without model ID and Power advanced controls.
- [ ] **Step 4:** Attach actual test/browser evidence to every parity row or name its external blocker.

## Task 6: Docker and CI

**Files:** deployment and CI configuration only when a verified gap requires it.

- [ ] **Step 1:** Build `hireex:candidate` with `deploy/lite/Dockerfile`.
- [ ] **Step 2:** Run `scripts/lite_smoke.sh hireex:candidate`.
- [ ] **Step 3:** Dispatch AMD64 and ARM64 CI for the exact pushed SHA.
- [ ] **Step 4:** Require both architecture digests before release work.

## Task 7: Private release and local Lite

**Files:** release configuration and deployment scripts only.

- [ ] **Step 1:** Push the approved private branch and create the private `v0.1.0` release.
- [ ] **Step 2:** Verify the release workflow publishes the GHCR digest.
- [ ] **Step 3:** Deploy local Lite on the preserved volume.
- [ ] **Step 4:** Verify restart and `HIREEX_REUSE_VOLUME=1` upgrade plus synthetic Match.
- [ ] **Step 5:** Stop before production/demo and record SMTP/demo-masking blockers.

## Self-review

- Every completion criterion maps to Tasks 1–7.
- Each task has independently testable files and focused verification.
- Interfaces are versioned through the shared workbench before route compatibility work consumes them.
- No task may publish public production or demo data.
