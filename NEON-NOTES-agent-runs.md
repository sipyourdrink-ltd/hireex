# NEON-NOTES: Discovery-Agent Runs (Part A)

Branch: `neon/agent-runs`

## Design Overview (Clean-Room)

Implemented from `functional-list-agent-runs-20261202.md` (items 1–8) without referencing any prior schema or code.

### Data Model & Indexing (`core/discovery/models.py`, migration `2026_12_03_0001`)

Migration `core/db/migrations/versions/2026_12_03_0001_discovery_attempts.py` chains directly off the newest remaining head (`down_revision = "2026_05_02_0002"`), uses revision `2026_12_03_0001`, adds worker lease/heartbeat columns (`heartbeat_at`, `lease_expires_at`), enforces a unique partial in-flight index per user, and enables Postgres Row-Level Security on all three tables.

- **`discovery_schedules`**: per-user schedule (`enabled`, `cadence_minutes`, `next_due_at`) and default attempt limits (`max_duration_seconds`, `max_network_requests`, `max_model_tokens`). Indexed on `(enabled, next_due_at)`.
- **`discovery_attempts`**: one row per attempt with `phase` (`queued`, `active`, `completed`, `stopped_by_user`, `limit_reached`, `failed`), `trigger_kind` (`manual`, `scheduled`, `triage_refresh`), `outcome_reason`, `limit_hit` (`time`, `network`, `tokens`), stop actor metadata (`stop_requested_at`, `stop_requested_by`, `stop_actor_role`), activity counters (`sources_checked`, `postings_found`, `postings_new`), snapshotted limits, and actual usage (`elapsed_seconds`, `network_requests_used`, `model_tokens_used`).
  - Indexes for multi-year per-user history:
    - `idx_discovery_attempts_user_queued (user_id, queued_at DESC, id DESC)`
    - `idx_discovery_attempts_user_phase_queued (user_id, phase, queued_at DESC, id DESC)`
    - `idx_discovery_attempts_queued_global (queued_at DESC, id DESC)`
    - `idx_discovery_attempts_phase_global (phase, queued_at DESC, id DESC)`
    - `idx_discovery_attempts_inflight_user (user_id) WHERE phase IN ('queued', 'active')`
- **`discovery_attempt_events`**: time-ordered, monotonically sequenced (`seq`) events per attempt with `severity` (`info`, `warning`, `error`) and short human-readable `message`. Indexed on `(attempt_id, seq)`.

### Execution, Worker, Scheduler & Dispatch

- **`core/discovery/limits.py`**: `AttemptLimits`, `LimitTracker`, `AttemptLimitExceeded`, `StopRequestedError`. Enforces time, network request, and model token bounds; exposes `record_model_tokens` for downstream features (Part C2 posting-field structuring).
- **`core/discovery/executor.py`**: executes an attempt against kept `core.sources` adapters and `flows.ingest.bulk_save_job_listings`, records per-source progress and structured events, isolates single-source errors, and responds promptly to stop signals (in-process `asyncio.Event` + DB `stop_requested_at`).
- **`core/discovery/worker.py`**: `python -m core.discovery.worker` runs an `AsyncIOScheduler` (APScheduler, already in `pyproject.toml`) evaluating due `discovery_schedules` under a Postgres transaction advisory lock (`pg_try_advisory_xact_lock`), claiming queued attempts with `FOR UPDATE SKIP LOCKED`, and running periodic maintenance jobs.
- **`core/discovery/dispatch.py`**: replaces the `excluded-pending-rewrite` stub in `api/routes/triage.py` so `POST /triage/refresh` enqueues a real `triage_refresh` attempt (idempotent when an attempt is already in flight).
- **`core/discovery/periodic.py`** & **`core/maintenance/run.py`**: replaces the `excluded-pending-rewrite` maintenance scheduler stubs with `PeriodicTask` (`TypedDict`), data-driven `load_periodic_tasks()`, `PostgresLease` context manager / `run_periodic_task()`, and `attach_periodic_tasks()`. By default `api-worker` schedules discovery-scope tasks only (`scheduler_heartbeat`); legacy maintenance sweeps remain runnable via `python -m core.maintenance.run` or opted in via `HIREEX_ENABLE_MAINTENANCE_JOBS=1`.
- **Compose**: re-enabled `api-worker` in `docker-compose.yml` and `deploy/vps/compose.yaml` pointing to `python -m core.discovery.worker`.

### API Endpoints (`api/routes/discovery.py`)

User routes (auth-gated, user-scoped):
- `GET /discovery/status` — at-a-glance state (item 2)
- `POST /discovery/attempts` — start on demand (item 1)
- `GET /discovery/attempts` — newest-first browse with paging and `outcome` filter (item 6)
- `GET /discovery/attempts/{attempt_id}` — activity counts and limit usage (item 5)
- `POST /discovery/attempts/{attempt_id}/stop` — stop attempt, recorded as user action (item 3)
- `GET /discovery/attempts/{attempt_id}/events` — time-ordered event log (item 7)
- `GET / PUT /discovery/schedule` — schedule and bounds (items 1 & 4)

Admin routes (mounted under `/admin/discovery`, `require_admin`-gated, item 8):
- `GET /admin/discovery/overview`
- `GET /admin/discovery/attempts`
- `GET /admin/discovery/attempts/{attempt_id}`
- `GET /admin/discovery/attempts/{attempt_id}/events`
- `POST /admin/discovery/attempts/{attempt_id}/stop`

## Spec Item to Test Mapping (`tests/unit/test_discovery_runs.py`)

| Spec item | Test(s) |
|---|---|
| 1. Start on demand + schedule | `test_item1_start_on_demand_and_idempotency`, `test_item1_schedule_starts_attempt_automatically` |
| 2. Observe current state at a glance | `test_item2_observe_state_at_a_glance` |
| 3. Stop in-progress attempt promptly | `test_item3_stop_queued_and_active_attempt` |
| 4. Bound by time, network requests, model tokens | `test_item4_time_limit_stops_attempt_and_records_limit`, `test_item4_network_request_limit_stops_attempt`, `test_item4_model_token_limit_stops_attempt` |
| 5. See counts and limit usage | `test_item5_attempt_counts_and_usage` |
| 6. Browse past attempts, paging, outcome filter | `test_item6_browse_paging_outcome_filter_and_isolation` |
| 7. Time-ordered attempt event log | `test_item7_attempt_event_log_ordered_with_severity` |
| 8. Admin cross-user read-only + stop any | `test_item8_admin_reads_all_users_and_stops_any_attempt` |
| Triage refresh dispatch | `test_triage_refresh_enqueues_discovery_attempt`, `tests/unit/test_api_triage_pipeline_status.py` |
| Alembic migration & worker | `test_alembic_migration_chains_from_newest_head`, `test_worker_claim_fifo`, `test_maintenance_scheduler_specs_and_advisory_lock` |

## Stubs Replaced

- `api/routes/triage.py`: `DispatchError` and `dispatch` stub -> `core.discovery.dispatch`
- `core/maintenance/run.py`: earlier scheduler stubs -> `core.discovery.periodic` (`PeriodicTask`, `load_periodic_tasks`, `run_periodic_task`)
- `tests/unit/test_maintenance_cli_session_factory.py`: removed `excluded-pending-rewrite` skip mark
- `api/routes/admin/__init__.py`: mounted `discovery_module.admin_router`
- `docker-compose.yml` & `deploy/vps/compose.yaml`: re-enabled `api-worker`

## Pytest Counts (Python 3.12, offline)

- Baseline (`main`): `2081 passed, 133 failed, 123 skipped, 61 errors`
- After Part A (`neon/agent-runs`): `2098 passed, 133 failed, 121 skipped, 61 errors` (+17 passing, 0 regressions)
- Targeted Part A suite (`test_discovery_runs.py`, `test_api_triage_pipeline_status.py`, `test_maintenance_cli_session_factory.py`): `37 passed`
