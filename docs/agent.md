# Agents

## Overview

Agents are long-lived background job coordinators that watch a per-user signal channel for tasks, execute them one at a time, and report completion. Each agent runs isolated in its own process; the coordinator tick loop drives task discovery, execution dispatch, and result aggregation.

## Core Components

### Coordinator Tick Loop

The `Coordinator` class (core/agents/coordinator.py) manages one agent per user:

```python
class Coordinator(__init__(user_id: UUID, session: AsyncSession)):
    async def run_one_tick(self) -> TickReport:
        # 1. Re-seed from agent_signal_channels table (fetch due tasks)
        # 2. Dispatch each due task to execution engine (e.g., run LLM call)
        # 3. Aggregate metrics (tokens spent, http_calls, stop reason)
        # 4. Return TickReport(tasks_completed, tokens_spent, ...)
```

**Tick cadence**: Every 30–60 seconds (configurable, typical `COORDINATOR_TICK_INTERVAL_SECONDS`). Each tick:

1. **Re-seed** (line 69–79, `_reseed_from_db_enabled()`): Fetch all rows from `agent_signal_channels` where `next_fire_at <= now()` and `status != 'quarantined'`, ordered by `next_fire_at ASC NULLS FIRST`
2. **Dispatch**: For each channel handle, invoke `dispatch_task()` to run the associated work
3. **Report**: Aggregate `TickReport(tasks_completed, tokens_spent, http_calls, stopped_reason)` for observability

**Feature flag** (`_RESEED_FROM_DB_ENV`, line 66): Mandatory for MT-14 (Bug 1 fix, 2026-04-24 incident). Reads fresh on every tick (no cache).

**Gap**: `dispatch_task()` implementation not shown; unclear how work is enqueued (subprocess? thread pool? direct call?).

### Re-seed Mechanism

`core/agents/reseed.py` — pure read query on `agent_signal_channels`:

```python
async def reseed_due_channels(
    user_id: UUID,
    session: AsyncSession,
) -> list[ChannelHandle]:
    # SELECT * FROM agent_signal_channels
    # WHERE next_fire_at <= now() AND status != 'quarantined'
    # AND (user_id = ? OR user_id IS NULL)  # MT-255 scoping
    # ORDER BY next_fire_at ASC NULLS FIRST
```

**Data model** (`ChannelHandle` dataclass, line 35–74):
- `id`: channel UUID
- `user_id`: owner (for multi-tenant scoping)
- `agent_kind`: enum (e.g., `"job_runner"`, `"scorer"`)
- `next_fire_at`: when task is due (NULL = never)
- `status`: enum including `'active'`, `'paused'`, `'quarantined'`
- `config`: JSON blob with task-specific settings

**Query optimization** (line 77–133): Partial index `ix_agent_signal_channels_next_fire_at_status` (migration 2026_04_25_0003) covers the predicate; scans ~O(1) at typical duty cycles.

**Scoping** (MT-255, line 81–102): Post-migration 0013, every row carries `user_id`. Falls back to `user_id IS NULL` for legacy global rows (single-tenant compat).

**Gap**: No explicit ordering within a user's due set; if multiple tasks fire in the same tick, order is stable only within the same millisecond.

### Agent Kinds

Not fully documented in excerpts, but referenced:

- `"job_runner"`: Fetches ranked jobs, returns scored matches
- `"scorer"`: Runs LLM inference over candidate pools
- `"ingester"`: Processes raw resume/CV files, extracts structure

**Gap**: Agent kind enum definition and dispatch table not shown; unclear how `agent_kind` string maps to handler functions.

### Frontend Surface

Agents are exposed to users via:

1. **Agent creation** (implied): POST endpoint to spawn a new channel (e.g., `POST /api/agents`)
2. **Pause / resume** (implied): PATCH endpoints to set `status = 'paused'` / `'active'`
3. **Delete**: Hard-delete channel and associated scheduled tasks
4. **View state**: GET channel details, last execution status, next fire time

**Gap**: No endpoint specs shown; unclear if frontend can inspect `config` blob or if it's opaque to the UI.

### Tick Reporting

`TickReport` (line 101–127) and `SessionReport` (line 130–149) aggregate execution metrics:

```python
@dataclass
class TickReport:
    tasks_completed: int
    tokens_spent: int
    http_calls: int
    stopped_reason: str | None  # "out_of_quota", "rate_limit", None (normal)

@dataclass
class SessionReport:
    ticks_completed: int
    total_tokens_spent: int
    total_http_calls: int
    mean_tokens_per_tick: float
    max_tokens_per_tick: int
```

Used for dashboards, audit logs, and cost tracking (fed back into wallet accounting).

**Gap**: No schema for persistent storage of tick reports; unclear if they're ephemeral (in-memory) or logged to DB.

## Lifecycle

1. **Create**: User initiates agent creation via UI (or API) → new row in `agent_signal_channels`
2. **First tick**: Coordinator detects row on next re-seed, calls `dispatch_task()`
3. **Pause**: User clicks "pause" → set `status = 'paused'` → tick loop skips on next re-seed
4. **Resume**: User clicks "resume" → set `status = 'active'` → tick loop picks up on next re-seed
5. **Delete**: Hard-delete row → no more ticks, associated work dropped

**Quarantine** (status = `'quarantined'`): Automatic isolation on repeated failures (MT-14 circuit-breaker pattern). Requires manual intervention to resume.

## Key Gaps and TODOs

1. **Agent kind dispatch**: Mapping from `agent_kind` string to handler function not shown; unclear if registry-based or switch-based
2. **Work isolation**: No spec for how dispatched tasks are isolated (subprocess, thread, async task?); concurrent execution semantics unknown
3. **Failure handling**: How are transient vs. permanent failures distinguished? When does quarantine trigger?
4. **Frontend config UI**: User-facing settings editor for channel `config` blob not documented
5. **Migration path**: How are agents migrated when schema changes? (e.g., adding a new agent kind)

## Related Files

- `core/agents/coordinator.py` — tick loop, session management
- `core/agents/reseed.py` (137 lines) — channel re-seed query, scoping
- `core/db/models.py` — `agent_signal_channels` table definition
- `api/routes/agents.py` (inferred) — REST endpoints for agent CRUD
