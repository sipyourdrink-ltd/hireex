# Jobs and Schedules

This document is the engineer-grade reference for the HireEx maintenance scheduler.
The plain-English summary lives in `operator-guide.md`. Here we cover where jobs are
defined, how the advisory-lock contract works, and how to add a new job.

## Source of truth

`core/maintenance/scheduler.py::_job_specs()` returns the immutable tuple of
`JobSpec` records. The scheduler bootstrap (`start_scheduler()`) iterates that tuple
and registers each spec on an `AsyncIOScheduler` instance. Adding a job means adding
a `JobSpec` to that tuple — no other registration site exists.

## JobSpec contract

```python
@dataclass(frozen=True, slots=True)
class JobSpec:
    name: str
    hour: str | None         # cron payload (None when minute_interval is set)
    minute: str | None
    second: str | None       # rare, used by health_snapshot
    minute_interval: int | None  # for "every N min" scheduling
    body: Callable[..., Awaitable[Any]]
    day_of_week: str | None = None  # "sun" for weekly, None for daily
```

`name` is the canonical identifier — it shows up in `maintenance_runs.name`, in the
admin "Maintenance Flows" panel, and in the advisory-lock key
(`hashtext('maint:'||name)`). Renaming a job means a fresh lock, which is fine, but
existing audit rows lose the join.

`body` must be an async callable. Most jobs accept a single `AsyncSession`; the
`cap_recycler` job is the exception — it takes a Redis client (passed via
`body_kwargs` from the runner closure).

## Cron table

Reproduced from `_job_specs()` for reference. Times are UTC.

| name                  | trigger              | body module                                 |
| --------------------- | -------------------- | ------------------------------------------- |
| email_outbox          | every 1 min          | `core.maintenance.email_outbox_worker`     |
| scheduler_heartbeat   | every 1 min          | `core.maintenance.scheduler_heartbeat`     |
| health_snapshot       | every 5 min          | `core.maintenance.health_snapshot`         |
| alert_dispatcher      | every 5 min          | `core.maintenance.alert_dispatcher`        |
| score_lock_sweep      | every 5 min          | `core.maintenance.score_locks`             |
| monthly_credit_refill | hourly :05           | `core.maintenance.monthly_credit`          |
| cap_recycler          | hourly :15           | `core.billing.caps`                        |
| verify_jobs_sweep     | every 6 h at :05     | `core.maintenance.verify_jobs_sweep`       |
| billing_reconcile     | daily 02:00          | `core.maintenance.billing_reconcile`       |
| retention_sweep       | daily 03:00          | `core.maintenance.retention`               |
| techmap_resync        | weekly Sun 03:00     | `core.maintenance.techmap_resync`          |
| authorising_sweep     | daily 03:45          | `core.maintenance.authorising_sweep`       |
| cost_canary           | daily 04:30          | `core.maintenance.cost_canary`             |
| refresh_free_pool     | daily 05:00          | `core.billing.free_pool`                   |

The free-pool worker registered separately by
`core.maintenance.free_pool_worker.register_free_pool_job()` runs every three hours
plus jitter; its schedule is co-located with the implementation rather than in
`_job_specs()` because the trigger config is dynamic.

## Stagger rationale

MT-158 staggered the four nightly chain jobs (retention -> authorising ->
cost_canary -> free_pool) so a slow retention sweep cannot race the cost canary on
`model_calls`. The 03:00 / 03:45 / 04:30 / 05:00 spacing absorbs a 30-minute
retention slip.

`techmap_resync` runs Sundays at 03:00, before the daily retention sweep, so a stale
`companies_seed` does not burn 404 retries on shut-down companies for a week.

`verify_jobs_sweep` runs at :05 to stay clear of the :00 hourly chain — `cap_recycler`
runs at :15, leaving :05 as the unused slot inside the same hour.

## Advisory-lock contract

Every job runs inside `with_advisory_lock()`, which:

1. opens a `maintenance_runs` row (`ok = NULL`)
2. calls `pg_try_advisory_xact_lock(hashtext('maint:'||name))`
3. on lock failure: skip the body, log `maint.skip reason=lock_held`, return `None`
4. on success: run the body, finalise the row with `ok=true` + `rows_touched` (or
   `ok=false` + `error` truncated to 8 KiB)

Postgres releases `xact`-flavoured advisory locks on transaction end, so multiple
worker replicas never double-fire — the second-arriving replica gets `False` from
`pg_try_advisory_xact_lock` and no-ops cleanly.

`lock_scope()` (MT-580) opens an explicit `BEGIN` so the advisory lock survives the
body. Without it, an autocommit engine (pgbouncer) would release the lock right
after the SELECT and let a sibling replica race the body.

MT-153 added a guard that fails the run loudly if the body commits mid-flow — that
breaks the `xact_lock` invariant, which would let a sibling replica double-debit
cost on the next run.

## Misfire grace

APScheduler drops misfired jobs silently by default. MT-158 set
`misfire_grace_time=900` so a deploy at 03:25 does not lose the 03:00 retention run
— the next boot picks up the recent miss within 15 minutes. Older drops still log
but do not retry.

## Audit rows

`maintenance_runs` columns:

- `id` — autoincrement primary key
- `name` — JobSpec name
- `started_at`, `finished_at` — UTC timestamps
- `ok` — `NULL` while running, `true` on success, `false` on failure
- `rows_touched` — best-effort extraction from the body's return value
- `error` — first 8 KiB of the exception string when `ok = false`

The admin "Maintenance Flows" panel reads from this table. The 1-minute heartbeat
job exists so the panel can distinguish "everything ran cleanly with no rows
touched" from "the api-worker process is wedged" (MT-574).

## Adding a new job

1. Implement the body as `async def run_<name>(session: AsyncSession) -> Any` in
   `core/maintenance/<name>.py`. Return `int` (rows touched) or an object with a
   `rows_touched` attribute so audit numbers populate.
2. Append a `JobSpec` to `_job_specs()` with `body=run_<name>`. Pick a slot that
   does not race the existing chain.
3. Confirm the job appears in `maintenance_runs` after the next boot. The advisory
   lock fires automatically.
4. If the job needs a Redis client or other non-session dependency, add it to the
   `_resolve_body_call()` switch in `with_advisory_lock`.

Anti-patterns:

- Do not commit mid-body — MT-153 will fail the run.
- Do not run a job under more than one name — the lock is keyed on the name; two
  names mean two locks and two replicas can race.
- Do not skip the `maintenance_runs` write — the admin panel goes blind.
