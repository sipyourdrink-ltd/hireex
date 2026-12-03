# Neon Admin / Operator Controls — Dev Notes

Branch: `neon/admin` (branched from base commit `52f7320c`).

## Scope Implemented

All five operator areas from the admin specification plus cross-cutting mode, audit, privacy, and UI rules:

1. **Operator model check** (`/admin/operator/model-check`, `/admin/operator/model-check/run`)
   - Shows configured provider/model, host only (no path/query/credentials), and `key_set` boolean (API key is never echoed or logged).
   - Sends an editable harmless test prompt containing no user data; displays reply snippet, latency (`ms`), and a one-sentence plain-language result.
   - Distinct sentences for timeout vs. rejected key (401/403) vs. upstream failure vs. missing operator key.
   - Optional "Keep masked key" saves the operator key solely in `operator_model_config`; never reads any user's AI or search key.
   - Persists last check time, status, latency, and summary.

2. **Background jobs** (`/admin/operator/jobs`, `.../run-now`, `.../toggle`, `.../runs`)
   - Extends `core/discovery/periodic.py` (`_SCHEDULE_TABLE` + maintenance jobs + `user_scheduled_discovery` flagged `uses_user_key=True`) with one-sentence purposes and DB-backed enable/disable checks (`is_task_enabled_in_db`).
   - Shows last run, result, next run (`"not scheduled"` when disabled), duration, and a per-job recent run log.
   - **Run now** enforces an overlap guard (`running_since` + advisory lock) and is hidden in the UI and refused with HTTP `403` for user-keyed jobs.
   - Disabling a job prevents both `attach_periodic_tasks` / `run_periodic_task` and `enqueue_due_scheduled_attempts` from starting scheduled runs.

3. **Users (multi-user only)** (`/admin/operator/users*`, `/admin/operator/invites*`)
   - Lists users with role (`user`/`admin`), state (`active`/`deactivated`/`pending_delete`), last seen, and aggregate activity counts only (`postings_found`, `postings_scored`, `postings_tracked`, `discovery_runs`).
   - Invites: creates copyable invite links (`/welcome?invite=<token>`) and optionally sends mail with configurable expiry and withdrawal; `GET /auth/invite/{token}`, `POST /auth/invite/accept`, `POST /auth/login` (`invite_token`), and `/welcome` wire token redemption end-to-end into `approved_invitations` so only valid, unexpired, non-withdrawn invites grant preflight sign-in.
   - Deactivate / reactivate: `user_admin_states` companion table blocks sign-in in `api/deps/auth.py` (`_reject_if_operator_deactivated`, HTTP 401) using `pg_admin_rls_scope` so it works under `NOBYPASSRLS` roles and fails closed (HTTP 503) on DB errors, while safely skipping lightweight test doubles; reactivate restores both sign-in and scheduled discovery.
   - Delete with undo: requires exact email confirmation, explains what will be removed, sets a configurable undo window (`undo_seconds`), supports `undo-delete`, and permanently purges user data on schedule via the registered `expired_user_purge` maintenance task in `core/discovery/periodic.py` (every 5 min) as well as on demand.
   - Role toggle & **last-admin guard**: refuses demoting, deactivating, or deleting the last active admin with HTTP `409`.
   - Plain-language user disclosure: `GET /me/operator-visibility` and a dedicated card on `/data` explain what operators can and never can see, plus list any admin-started discovery runs.

4. **Per-user pipeline overview (multi-user only)** (`/admin/operator/users/{id}/pipeline`, `.../run-discovery`)
   - Returns counts, last discovery attempt (time, outcome, duration), and sanitized one-line error categories/reasons.
   - **Run discovery for this user** is offered only when `inspect_user_key_usage` confirms the user has neither an AI key (`openrouter_api_key`, etc.) nor a personal search key (`tavily_api_key`, etc.). Otherwise absent in UI and refused with HTTP `403` and a one-sentence explanation.
   - Allowed admin triggers queue `TriggerKind.ADMIN_COLLECT`; `core/discovery/worker.py` skips `post_ingest_hook` for `admin_collect` so no LLM scoring runs. Users see `"Started by administrator"` on `/discovery` and in `/data`.
   - Privacy test verifies marker strings seeded into CV, notes, job scores, and user keys appear in zero admin responses.

5. **Discovery monitor (multi-user only)** (`/admin/operator/discovery/monitor`, `.../queue/{id}`, `.../pause`, `.../resume`)
   - Ordered waiting queue showing user, trigger kind, queued time, and why each run is waiting, with removal of queued runs (refusing active runs with HTTP `409`).
   - Service-wide pause/resume (`discovery_control_state`): `claim_next_queued_attempt` returns `None` while paused while active runs continue; resuming drains queued runs in strict FIFO order.
   - `core/discovery/executor.py` records sanitized `DiscoverySourceFailure` rows on adapter failure; monitor groups recent failures by source across affected users.

## Cross-Cutting Guarantees

- **Lite mode**: `HIREEX_LITE=1` or `settings.auth.local_single_user=True` hides Sections 3–5 in `/operator` and returns HTTP `403` on every Section 3–5 API route while keeping Sections 1–2 working.
- **Audit**: Every admin mutation records an entry in `admin_audit` (via `record_operator_audit`) with secret keys redacted and queryable at `GET /admin/operator/audit`.
- **Database migration**: `core/db/migrations/versions/2026_12_03_0005_operator_admin_controls.py` chains from `2026_12_03_0004`, creates the 6 operator tables with admin-only RLS policies, and extends `ck_discovery_attempts_trigger` to allow `'admin_collect'`.
- **UI**: Calm neutral styling by default; warning accent (`data-status-tone="warning"`) reserved for failures needing operator action; one-sentence status explanations throughout.

## Verification

- **Backend operator tests**: `tests/unit/test_operator_admin.py` — **12/12 passed** (non-admin 403, lite mode gating, operator model check + timeout/rejected-key sentences + no user key usage, job Run now + overlap + disabled schedule + user-keyed refusal, invites + deactivate/auth-block/reactivate + last-admin guard + delete/undo/purge, privacy markers + AI/search key refusal + user visibility, queue/remove/pause/resume FIFO + source-grouped failures, migration chain).
- **Adjacent feature tests**: `test_operator_admin`, `test_discovery_runs`, `test_user_data`, `test_alerts`, `test_posting_fields` — **62/62 passed**.
- **Full backend unit suite (`tests/unit`)**: **2,270 passed, 76 skipped, 2 failed** — the 2 failures (`test_lite_exposure.py::test_every_documented_publish_is_loopback` and `test_review_round2_minors.py::test_lite_docs_mention_the_embedding_model_download`) are pre-existing clean-room snapshot omissions (`docs/lite-mode.md` is absent in base commit `52f7320c`).
- **Backend lint & Alembic**: `ruff check` — 0 errors across all touched files; `alembic heads` — single head `2026_12_03_0005`.
- **Web checks**: `tsc --noEmit` (0 errors), `eslint .` (0 errors), Vitest (**32/32 passed** across 6 files, including `web/tests/unit/operator-admin.test.tsx`), `pnpm build` (standalone) and `NEXT_OUTPUT=export NEXT_PUBLIC_API_BASE=/api pnpm build` (static export with `out/operator.html`).
- **Playwright smoke + axe WCAG 2 AA**: **11/11 passed** across all routes including `/operator`, `/data`, and `/discovery`.

## Known Gaps & Follow-ups

1. **Live Postgres migration / RLS execution**: No running PostgreSQL server was available in this environment, so `2026_12_03_0005` was verified via Alembic graph inspection (`alembic heads`), migration-module chain test, and SQLite unit fixtures rather than live Postgres `upgrade`/`downgrade` + RLS enforcement queries.
2. **Saved operator key encryption at rest**: When an operator opts into keeping a masked model-check key, `operator_model_config.api_key` stores the key in the admin-only table without an external KMS / envelope-encryption layer (never returned or logged, but encrypting via app secret / KMS is recommended for production).
3. **Pre-existing clean-room doc test failures**: 2 unrelated tests in `tests/unit` expect `docs/lite-mode.md`, which is not present in the base commit `52f7320c`.
