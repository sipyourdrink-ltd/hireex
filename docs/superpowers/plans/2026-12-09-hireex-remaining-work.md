# Hireex Remaining Work Plan — Gates, Parity Evidence, Docker, Release

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Close the last goal criteria for Hireex OSS: parity-matrix evidence, Docker smoke, private GitHub/GHCR release, local Lite deployment. **Architecture:** Code is already green (730 backend + 447 frontend + ruff/mypy/lint/typecheck/build all pass); this plan does verification + packaging + release only, with one code-fix task if evidence finds gaps. **Tech Stack:** FastAPI (uv), Next.js 16 (pnpm), Docker, existing `.github/workflows`, `scripts/lite_smoke.sh`, `compose.lite.yml`.

**Current verified state (2026-12-09 00:56):**
- Backend: `uv run ruff check app domain tests scripts` clean; `uv run mypy app domain` clean; `uv run --frozen pytest -q` → 730 passed, 2 skipped (image/cache-gated, expected).
- Frontend: `pnpm test` 447/447; `pnpm typecheck` clean; `pnpm lint` 0 errors (11 pre-existing warnings); `pnpm build:static` exit 0 (after suspense fix on /triage).
- Live dev servers: web on :3000 (200), API on :8081. Working tree dirty (~131 files), HEAD `98e5fc6`. Commits/pushes/release are **later gates** — do NOT commit until Task 1 receipts pass.

**Blockers (named, do not bypass):**
- Production/demo: SMTP transport + demo masking missing → excluded until separate permission.
- GHCR namespace: must preserve `sipyourdrink-ltd/hireex-oss` unless owner explicitly supersedes.
- No paid calls, no real CV, no public-repo visibility changes, no fake scores.

---

### Task 1: Parity-matrix evidence sweep (no code changes unless a row fails)

**Files:**
- Read: `docs/superpowers/specs/2026-12-07-hireex-parity-matrix.md`
- Modify: `docs/superpowers/specs/2026-12-07-hireex-parity-matrix.md` (add an Evidence column / append evidence lines per row)
- Test: existing `web/tests/full-parity.spec.ts` (must stay green)

- [ ] **Step 1: Run the parity spec as the evidence baseline**

Run: `cd web && pnpm test tests/full-parity.spec.ts`
Expected: PASS. If FAIL, go to Step 3 for that row first.

- [ ] **Step 2: Record evidence per matrix row**

For each ID in the matrix (SH-*, ON-*, HOME-*, HIST-*, ACC-*, JOB-*, and the rest), append one evidence line naming the exact test/browser check that proves it, or mark `Partial`/`External` with the named blocker. Evidence must be a command + output, not prose. Rows already passing via full-parity.spec get that receipt. Rows needing browser evidence get a live check against `http://127.0.0.1:3000` and record the curl status + screenshot/DOM observation.

- [ ] **Step 3: If any row fails, fix it as its own TDD task**

Write the failing test first, run RED, minimal fix, GREEN, then re-run `pnpm test` + `pnpm build:static` + backend gates for the touched area. Do not batch unrelated fixes.

- [ ] **Step 4: Browser-verify the three modes**

Guided/Standard/Power persist via the per-user settings contract (`app/settings_store.py` + workbench). Check each mode renders and persists in the browser: novice Collect → Match → Review without a model ID; advanced keeps detail controls. Record per-mode evidence (API response for the saved setting + page render).

- [ ] **Step 5: Re-run all gates**

Run: `uv run ruff check app domain tests scripts && uv run mypy app domain && uv run --frozen pytest -q` then `cd web && pnpm test && pnpm typecheck && pnpm lint && pnpm build:static`
Expected: all exit 0 (pytest 730+2 skipped, frontend 447+).

- [ ] **Step 6: Commit coherent groups**

`git add` per accepted area (backend / frontend / matrix). One commit per area. Report the exact SHAs.

---

### Task 2: Docker smoke (local, native arch)

**Files:**
- Read: `Dockerfile`, `scripts/lite_smoke.sh`, `compose.lite.yml`
- Modify: only if smoke reveals a defect (then TDD per Task 1 Step 3 pattern)

- [ ] **Step 1: Build the candidate image**

Run: `docker build -t hireex:candidate .`
Expected: exit 0. On Apple Silicon also build the other arch if the release needs it: `docker buildx build --platform linux/amd64,linux/arm64 -t hireex:candidate .`

- [ ] **Step 2: Run the smoke script**

Run: `bash scripts/lite_smoke.sh` (point it at `hireex:candidate` if it takes an image arg)
Expected: pass — record the full output. If it starts the image, curl the health endpoint and confirm `ready:true`.

- [ ] **Step 3: Run the image-gated tests**

Run: `HIREEX_LITE_IMAGE=hireex:candidate uv run --frozen pytest tests/integration/test_lite_image.py -q`
Expected: the previously-skipped test now runs and passes (this closes one of the 2 skips).

- [ ] **Step 4: Commit (if any fix was needed) and record image digest**

`docker inspect --format '{{.Id}}' hireex:candidate` — record the digest in the Task 4 release notes.

---

### Task 3: Independent final review on the exact head

**Files:**
- None (read-only review)

- [ ] **Step 1: Freeze the tree**

Record `git rev-parse HEAD` and `git status --short`. The tree must be committed and clean before review; go back to Task 1 Step 6 if not.

- [ ] **Step 2: Independent SPEC + QUALITY review**

Two fresh agents, read-only, on the exact HEAD SHA: one checks spec compliance against the parity matrix + goal criteria, one checks code quality of the merged areas. Each returns PASS/FAIL with file:line evidence. Reconcile every `UNKNOWN` before proceeding — do not accept on exit code alone. Read actual diffs of every accepted area.

- [ ] **Step 3: If review finds defects, loop back**

Each defect becomes its own TDD task (Task 1 Step 3 pattern), then re-run Task 3 on the new HEAD.

---

### Task 4: Private GitHub release + GHCR and local Lite

**Files:**
- Read: `.github/workflows/*` (release workflow), `README.md` (release section)

- [ ] **Step 1: Push**

`git push` to `sipyourdrink-ltd/hireex-oss` main (repo stays private — verify visibility with `gh repo view --json visibility` before pushing if unsure).

- [ ] **Step 2: Let CI run the matrix on the exact SHA**

AMD64 + ARM64 image matrix must be green on the pushed SHA. Record the run URL. Do not proceed on an older SHA.

- [ ] **Step 3: Create the private source release**

`gh release create` with source SHA / checks / digests from Tasks 1–3. Attach the Task 2 image digest.

- [ ] **Step 4: Verify the GHCR digest exists**

`gh api` for the `sipyourdrink-ltd/hireex-oss` package — confirm the digest from CI.

- [ ] **Step 5: Deploy Lite locally on a preserved named volume**

Use `compose.lite.yml` with the verified image on a named volume; verify restart/upgrade on the same volume (stop, pull verified image, up, data intact, real Match with synthetic fixtures only).

- [ ] **Step 6: Record what remains blocked**

Production/demo stay blocked on SMTP + demo masking. Record both blockers verbatim in the release notes and the parity matrix. **Stop here — do not deploy production/demo.**

---

## Self-review

- Spec coverage: all 5 goal criteria map to tasks (1→criterion 1+3, 2→criterion 4 Docker, 3→criterion 4 review, 4→criterion 5, criterion 2 via Task 1 Step 4). No code feature work remains by design — state is green.
- No placeholders: every step has an exact command and expected output.
- Type consistency: retry — no new code in this plan except TDD fixes that follow the repo's existing patterns.

## Execution handoff

Run Task 1 now (evidence + commit). Tasks 2–4 are sequential after it because the image/release must be built from the committed HEAD.
