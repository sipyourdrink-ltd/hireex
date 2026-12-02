/* TypeScript mirrors of `core/agents/schemas.py` and `api/schemas.py` agent
 * DTOs.
 *
 * MANUAL-SYNC CONTRACT: this file has no codegen. When the Python side
 * (`core/agents/schemas.py` or `api/schemas.py`) changes, mirror the
 * delta here in the same commit. The shapes the agent UI sends/receives
 * sit at the HTTP boundary, so divergence surfaces as runtime parse
 * errors rather than typecheck errors. Keep field names + enum string
 * values exactly identical to the Python originals. */

export type CompanyStatus = "tracked" | "dormant" | "dead";

export type JobPostingStatus = "live" | "stale" | "closed" | "404";

export type JobWorkType = "remote" | "hybrid" | "onsite" | "unknown";

export type QueryIntent = "seed" | "expansion_probe" | "recovery";

export type QueryChannel =
  | "google"
  | "linkedin"
  | "duckduckgo"
  | "hn"
  | "twitter"
  | "greenhouse"
  | "lever";

export type ProbeKind =
  | "extract_custom_html"
  | "classify_signal"
  | "relevance_gate"
  | "boot_decomposition";

export type AgentMode = "daemon" | "session";

/** Mirror of `CompanyDTO` (boundary shape used by `/agent/companies`).
 *
 *  Items in `CompanyListResponse.items` are returned as raw `dict` rows
 *  from the SQL query (see `api/routes/agent.py::list_companies`), so
 *  some scalar fields may arrive in slightly looser shapes than the
 *  pydantic DTO promises. Keep optionality permissive on the read side. */
export interface CompanyDTO {
  uuid?: string;
  /** SQL-row primary key surfaced for `/agent/companies/{id}` joins. */
  id?: number;
  name_canonical: string;
  domain: string;
  aliases?: string[];
  ats?: Record<string, unknown>;
  careers_url?: string | null;
  discovered_via?: string | null;
  hiring_probability: number;
  status: CompanyStatus;
  first_seen_ts?: string;
  last_probed_ts?: string | null;
  metadata?: Record<string, unknown>;
}

export interface SignalDTO {
  uuid?: string;
  id?: number;
  source_channel: string;
  raw_text: string;
  url?: string | null;
  entity_mentions?: Array<Record<string, unknown>>;
  signal_strength: number;
  observed_ts: string;
  consumed_ts?: string | null;
  session_id?: string | null;
  metadata?: Record<string, unknown>;
}

export interface JobPostingProvenanceDTO {
  query_id?: string | null;
  signal_ids?: string[];
  probe_ids?: string[];
}

export interface JobPostingDTO {
  uuid?: string;
  id?: number;
  /** Embedded `CompanyDTO` per the schema, but the raw SQL list endpoint
   *  surfaces `company_id` instead. Keep both optional so the same type
   *  satisfies both wire shapes. */
  company?: CompanyDTO;
  company_id?: number;
  external_id: string;
  source_channel: string;
  role_title: string;
  role_location?: string | null;
  work_type?: JobWorkType;
  description_text?: string | null;
  apply_url: string;
  posted_date?: string | null;
  first_seen_ts: string;
  last_verified_ts?: string | null;
  promoted_ts?: string | null;
  status?: JobPostingStatus;
  duplicate_of?: string | null;
  session_id?: string | null;
  provenance?: JobPostingProvenanceDTO;
  metadata?: Record<string, unknown>;
}

export interface QueryDTO {
  uuid?: string;
  id?: number;
  text: string;
  intent: QueryIntent;
  channel: QueryChannel;
  fired_ts?: string | null;
  yield_count: number;
  cost_decay: number;
  session_id?: string | null;
  metadata?: Record<string, unknown>;
}

export interface ProbeDTO {
  uuid?: string;
  id?: number;
  kind: ProbeKind;
  /** SHA-256 hex; 64 chars on the wire. */
  input_hash: string;
  /** Cached LLM output payload (probe-kind dependent). */
  output: Record<string, unknown>;
  /** Probes occasionally lack a separate `input` payload — present only on
   *  some kinds. UI `ProbeTable` shows it inside the expand panel. */
  input?: Record<string, unknown> | null;
  token_cost: number;
  duration_ms: number;
  model_used?: string | null;
  session_id?: string | null;
  ts: string;
}

/** Mirror of `AgentTickReport` (api/schemas.py). Captured at the end of
 *  every coordinator tick and surfaced through `AgentStatus`. */
export interface AgentTickReport {
  tick_id: string;
  started_at: string;
  ended_at: string;
  tasks_completed: number;
  new_postings: number;
  verified_postings: number;
  closed_postings: number;
  signals_consumed: number;
  tokens_spent: number;
  http_calls: number;
  stopped_reason: string;
}

/** Mirror of `AgentStatus` (api/schemas.py). Shape returned by `GET
 *  /agent/status`. The tick report and timestamps may be `null` when
 *  the agent has never run.
 *
 *  MT-954: `last_activity_at` is the wall-clock of the caller's most
 *  recent agent_runs row (any registry, any status). Optional so
 *  older deploys without the MT-954 patch don't trip the type. */
export interface AgentStatus {
  running: boolean;
  paused: boolean;
  mode: AgentMode | null;
  run_id: string | null;
  started_at: string | null;
  last_tick_ts: string | null;
  last_tick_report: AgentTickReport | null;
  priority_queue_length: number;
  companies_tracked: number;
  companies_dormant: number;
  /** MT-954 — ISO-8601 UTC; null when the user never had a run. */
  last_activity_at?: string | null;
}

export interface CompanyListResponse {
  items: CompanyDTO[];
  total: number;
}

export interface CompanyDetailResponse {
  company: CompanyDTO;
  recent_postings: JobPostingDTO[];
}

export interface SignalListResponse {
  items: SignalDTO[];
  total: number;
}

export interface QueryListResponse {
  items: QueryDTO[];
  total: number;
  /** Opaque `(fired_ts, id)` cursor for the next page, or `null`/undefined
   *  when the current page is the last. Optional so the legacy v1
   *  response shape `{items, total}` keeps parsing. */
  next_cursor?: string | null;
}

export interface ProbeListResponse {
  items: ProbeDTO[];
  total: number;
  /** Opaque `(ts, id)` cursor. Same contract as `QueryListResponse`. */
  next_cursor?: string | null;
}

/** Distinct-value buckets for the /queries + /probes filter-row dropdowns.
 *
 *  Server returns all lists as arrays, capped at 100 entries. Missing
 *  buckets are `[]`, never `null`. Mirrors `AgentFacetsResponse` on the
 *  Python side (`api/schemas.py`). */
export interface AgentFacetsResponse {
  channels?: string[];
  intents?: string[];
  kinds?: string[];
  models?: string[];
  verdicts?: string[];
}

export interface JobPostingListResponse {
  items: JobPostingDTO[];
  total: number;
}

/** SSE frame shape produced by `/agent/logs/stream`. Each frame
 *  corresponds to one row from `agent_audit_entries`. */
export interface AgentLogEvent {
  event: string;
  ts: string | null;
  ref_ids?: Record<string, unknown>;
}

/** Response from `POST /agent/start`. */
export interface AgentStartResponse {
  run_id: string;
  mode: AgentMode;
  started_at: string;
}

/** Optional one-shot session budget overrides. Mirrors the kwargs the
 *  coordinator accepts for `run_session()`; today the FastAPI handler
 *  ignores them, but the UI form still collects them so the API can
 *  pick them up without a frontend change. */
export interface SessionRunBudget {
  wall_seconds?: number;
  tokens?: number;
  http_calls?: number;
}

/** Mirror of the Tavily metrics hash the FastAPI route serves (T-507).
 *
 *  All numeric fields are optional because the hash starts empty on a
 *  fresh deployment — the hook falls back to zero everywhere so the UI
 *  card does not flash `NaN` before the first call lands. */
export interface TavilyMetrics {
  calls?: number;
  errors?: number;
  tokens_out?: number;
  latency_ms_p50?: number;
  last_called_at?: string;
  last_error_at?: string;
}

export interface TavilyStatus {
  name: "tavily";
  status: "ready" | "not_configured";
  source: "env" | "settings" | "pydantic" | null;
  flags: {
    tavily_enabled: boolean;
    boot_decomp: boolean;
    fire_query_augment: boolean;
    tick_call_cap: number;
  };
  metrics: TavilyMetrics;
}
