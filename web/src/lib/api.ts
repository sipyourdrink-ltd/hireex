// Auth-bearing fetches must propagate the `hireex-session` HttpOnly cookie
// to the API across same-site subdomains in prod (`app.hireex.ai` →
// `api.hireex.ai`). Setting it locally is harmless since `localhost:3000`
// and `localhost:8000` are same-site for cookie purposes when the backend
// emits a host-only cookie. Centralised here so every call-site below
// (and the resume / archetype multipart fetches) inherits the same
// posture without duct-tape repetition. See MT-05 §10.
export const API_BASE =
  process.env.NEXT_PUBLIC_API_BASE ?? "http://127.0.0.1:8000";
const BASE = API_BASE;

export type JobAction =
  | "applied"
  | "skipped"
  | "next"
  | "interview"
  | "offer"
  | "rejected";

export type Job = {
  id: number;
  role_title: string;
  company_title: string;
  role_location?: string | null;
  work_type?: string | null;
  salary?: string | null;
  url?: string | null;
  source?: string | null;
  posting_date?: string | null;
  // Ingest-time observation timestamp (ISO-8601). Always present on new
  // rows; nullable only because the server type is nullable for
  // defense-in-depth.
  collection_date?: string | null;

  match_score?: number | null;
  penalty_score?: number | null;
  risk_score?: number | null;
  friction_score?: number | null;
  final_score?: number | null;

  // Compute-on-read freshness layer (2026-04-23). `freshness_bonus` is a
  // 0-5 pt decay bonus anchored on `posting_date` / `first_seen` /
  // `collection_date`; `final_score_adjusted` = unified_score +
  // freshness_bonus. Neither is persisted; the UI can opt into sorting
  // by `-final_score_adjusted` without mutating the stored scorer
  // output.
  freshness_bonus?: number | null;
  final_score_adjusted?: number | null;

  role_fit?: number | null;
  stack_match?: number | null;
  ai_depth?: number | null;
  salary_potential?: number | null;
  growth?: number | null;

  reasoning?: string | null;
  /** MT-311 — One-sentence summary keyed to the strongest match
   *  signal. Optional; null on legacy rows. The drawer falls back to
   *  the first sentence of ``reasoning`` when null. */
  reasoning_summary?: string | null;
  tailoring_hint?: string | null;
  /** MT-318 — Structured CV ↔ JD evidence pairs. Optional and null on
   *  legacy rows; the drawer hides the "What we matched" block when
   *  ``matched`` is empty. */
  match_evidence?: {
    matched: string[];
    missing: string[];
    bonus?: string[];
  } | null;
  /** MT-317 — Backend-supplied dealbreaker reason for rows the
   *  platform pre-filtered out of the daily shortlist. The drawer
   *  uses this to render a polite empty-state instead of a 0/100 ring
   *  + 8 buttons. */
  dealbreaker_reason?: "visa" | "location" | "comp_floor" | "il_only" | "other" | null;

  user_action?: JobAction | null;
  user_action_ts?: string | null;
  user_action_reason?: string | null;

  // Semantic-dedup linkage (T-411/T-414). Non-null on rows the
  // ingest-time near-duplicate detector folded into an existing
  // listing; all three stay null on unique rows and on legacy rows
  // ingested before the feature shipped.
  duplicate_of?: number | null;
  semantic_sim?: number | null;
  score_reused_from?: number | null;

  // Soft-delete flag (T-R05 bulk-block Undo). Defaults to false
  // server-side, so most rows render without the archived banner.
  is_archived?: boolean | null;
};

export type JobListResponse = { items: Job[]; total: number };

export type JobBucketCounts = {
  applied: number;
  next: number;
  maybe: number;
  skip: number;
};

export type JobDayCount = { date: string; count: number };

export type JobStats = {
  total: number;
  scored: number;
  applied: number;
  skipped: number;
  active: number;
  found_today: number;
  scored_today: number;
  applied_today: number;
  avg_unified: number | null;
  avg_match: number | null;
  avg_role_fit: number | null;
  by_bucket: JobBucketCounts;
  by_day: JobDayCount[];
  // Semantic-dedup telemetry (T-414). 0/0 when the pipeline is
  // disabled or has never fired.
  dedup_hit_rate?: number;
  tokens_saved_est?: number;
  cached?: boolean;
};

// ------------------------------------------------------------------
// /stats/aggregate (T-504) — mirrors the Pydantic StatsAggregateResponse.
// ------------------------------------------------------------------

export type StatsWindow = "today" | "7d" | "30d" | "lifetime";

export type StatsHeadline = {
  worth_today: number;
  delta_vs_yesterday: number;
  scored_today: number;
  threshold: number;
};

export type StatsWeekSummary = {
  reviewed: number;
  applied: number;
  conversion: number; // 0..1
};

export type ScoreBin = { bin: string; count: number };

export type TierOverTimePoint = {
  date: string;
  applied: number;
  next: number;
  maybe: number;
  skip: number;
};

export type FunnelStep = { step: string; count: number };

export type ConversionPoint = {
  date: string;
  scored: number;
  applied: number;
  conversion: number | null;
};

export type HeatmapCell = { dow: number; hour: number; count: number };

export type AxisDistributionBin = { bucket: number; count: number };

export type CostPoint = { date: string; usd: number };

export type StatsAggregateResponse = {
  window: StatsWindow;
  generated_at: string;
  range_from: string | null;
  range_to: string;
  headline: StatsHeadline;
  week: StatsWeekSummary;
  score_hist: ScoreBin[];
  tier_over_time: TierOverTimePoint[];
  funnel: FunnelStep[];
  conversion_trend: ConversionPoint[];
  hour_heatmap: HeatmapCell[];
  axis_distributions: Record<string, AxisDistributionBin[]>;
  cost_trend: CostPoint[];
  cached?: boolean;
};

export type Settings = {
  backend: "openrouter";
  model_default: string;
  model_fallback: string;
  base_url: string;
  prefilter_model?: string | null;
  openrouter_api_key?: string | null;
  linkedin_username?: string | null;
  linkedin_password?: string | null;
  // Optional Tavily key — enables web-search / extract / crawl / map
  // enrichment in the discovery agent. Absent = agent still works.
  tavily_api_key?: string | null;
  source_enabled?: Record<string, boolean> | null;
  // Semantic-dedup thresholds (T-414). null => inherit the ingest-time
  // code defaults (0.95 / 0.85).
  dedup_cosine_threshold?: number | null;
  dedup_similar_threshold?: number | null;
  // Auto-pipeline: when true the api supervisor periodically starts
  // ingest + score subprocesses on an interval (HIREEX_AUTO_INGEST_INTERVAL
  // / HIREEX_AUTO_SCORE_INTERVAL env). null => fall back to the
  // HIREEX_AUTO_PIPELINE env var, which itself defaults to false.
  auto_pipeline?: boolean | null;
};

export type OpenRouterModel = {
  id: string;
  name?: string;
  description?: string;
  context_length?: number;
  pricing?: { prompt?: string | number; completion?: string | number };
};

export type OpenRouterModelsResponse = {
  data: OpenRouterModel[];
  total: number;
  free_only: boolean;
  search: string | null;
};

type QueryParams = Record<string, string | number | boolean | undefined | null>;

/** Thrown for any non-2xx response. Callers that want to branch on the
 *  status code (e.g. render an inline "backend not yet migrated" alert on
 *  404) should `instanceof` check this rather than grep the message.
 *
 *  MT-531: ``kind`` carries the FastAPI ``detail.kind`` enum on routes
 *  that return ``{detail, kind}`` envelopes (auto_profile, classify).
 *  The plain string ``detail`` retains the human copy; ``kind`` is what
 *  the SPA branches on so substring-matching the envelope is unnecessary.
 */
export class ApiError extends Error {
  readonly status: number;
  readonly method: string;
  readonly path: string;
  readonly detail: string;
  readonly kind: string | null;

  constructor(
    method: string,
    path: string,
    status: number,
    detail: string,
    kind: string | null = null,
  ) {
    super(`${method} ${path} failed: ${status} ${detail}`);
    this.name = "ApiError";
    this.status = status;
    this.method = method;
    this.path = path;
    this.detail = detail;
    this.kind = kind;
  }
}

/** MT-99 — read the active locale from the persisted ``hireex-locale``
 *  cookie set by next-intl. Returns ``null`` server-side (no
 *  ``document``), letting the caller skip the header. The cookie is the
 *  canonical client signal because the URL ``[locale]`` segment is not
 *  visible to the bare ``fetch`` helper, and ``Accept-Language`` from
 *  the OS often disagrees with the user's chosen UI language. */
function readLocaleCookie(): string | null {
  if (typeof document === "undefined") return null;
  const match = document.cookie.match(/(?:^|;\s*)hireex-locale=([^;]+)/);
  return match ? decodeURIComponent(match[1]) : null;
}

/** Build a `?k=v&...` querystring, dropping null/undefined values. Returns
 *  `""` when there are no params. */
function buildQueryString(params: QueryParams | undefined): string {
  if (!params) return "";
  const pairs = Object.entries(params).flatMap(([k, v]) =>
    v === undefined || v === null ? [] : [[k, String(v)]],
  );
  return pairs.length ? `?${new URLSearchParams(pairs).toString()}` : "";
}

/** Add the `Accept-Language` header from the persisted locale cookie when
 *  one exists. MT-99: cookie wins over OS default; both ride together for
 *  resilience on the server-side resolver. */
function attachLocaleHeader(headers: Record<string, string>): void {
  const locale = readLocaleCookie();
  if (locale) headers["Accept-Language"] = `${locale}, en;q=0.5`;
}

/** Parse FastAPI's `{detail: ...}` error envelope.
 *
 * `detail` may be a plain string (legacy routes) or a `{kind, detail}`
 * object (auto_profile and friends post-MT-531). Returns the human copy
 * in `detail` and the machine slug in `kind` so the UI can branch without
 * substring-matching. Falls back to the raw body when it isn't JSON. */
function parseErrorEnvelope(raw: string): {
  detail: string;
  kind: string | null;
} {
  try {
    const parsed = JSON.parse(raw);
    const inner = parsed?.detail;
    if (inner && typeof inner === "object" && !Array.isArray(inner)) {
      const kind = typeof inner.kind === "string" ? inner.kind : null;
      const detail =
        typeof inner.detail === "string" ? inner.detail : JSON.stringify(inner);
      return { detail, kind };
    }
    if (typeof inner === "string") return { detail: inner, kind: null };
  } catch {
    // Body was not JSON; fall through.
  }
  return { detail: raw, kind: null };
}

/** Read `res.text()` and throw a typed `ApiError` parsed from the FastAPI
 *  error envelope. */
async function throwApiError(
  method: string,
  path: string,
  res: Response,
): Promise<never> {
  const raw = await res.text().catch(() => "");
  const { detail, kind } = parseErrorEnvelope(raw);
  throw new ApiError(method, path, res.status, detail, kind);
}

async function request<T>(
  path: string,
  opts: {
    method?: string;
    body?: unknown;
    params?: QueryParams;
    asText?: boolean;
    rawBody?: string;
    rawContentType?: string;
  } = {},
): Promise<T> {
  const {
    method = "GET",
    body,
    params,
    asText = false,
    rawBody,
    rawContentType,
  } = opts;
  const headers: Record<string, string> = {};
  if (body !== undefined) headers["Content-Type"] = "application/json";
  else if (rawBody !== undefined && rawContentType)
    headers["Content-Type"] = rawContentType;
  attachLocaleHeader(headers);

  const fetchBody =
    body !== undefined
      ? JSON.stringify(body)
      : rawBody !== undefined
        ? rawBody
        : undefined;

  const res = await fetch(`${BASE}${path}${buildQueryString(params)}`, {
    method,
    headers: Object.keys(headers).length ? headers : undefined,
    body: fetchBody,
    cache: "no-store",
    credentials: "include",
  });

  if (!res.ok) await throwApiError(method, path, res);
  if (asText) return (await res.text()) as unknown as T;
  if (res.status === 204) return undefined as unknown as T;
  return (await res.json()) as T;
}

export interface ListJobsParams {
  limit?: number;
  offset?: number;
  sort?: string;
  action?: JobAction | "none";
  min_score?: number;
  max_score?: number;
  remote_only?: boolean;
  /** Comma-separated work-type enum values, e.g. "REMOTE,HYBRID". */
  work_type_in?: string;
  /** ISO datetime lower bound for `posting_date`. */
  posted_after?: string;
  /** ISO datetime lower bound for `collection_date` (inclusive). */
  collected_after?: string;
  /** Comma-separated company_title values. */
  company_in?: string;
  is_archived?: boolean;
  /** Free-text query over role_title + company_title (may be server-side
   *  later; client ignores unknown params). */
  q?: string;
}

export function listJobs(params: ListJobsParams): Promise<JobListResponse> {
  return request<JobListResponse>("/jobs", { params: params as QueryParams });
}

// ---------------------------------------------------------------------------
// Facets & bulk — endpoints added alongside the jobs table overhaul. Each
// wrapper is tolerant to a 404 from an old backend so the frontend can ship
// before the API catches up.
// ---------------------------------------------------------------------------

export type JobFacet = { value: string; count: number };

export type JobFacets = {
  company: JobFacet[];
  country: JobFacet[];
  source: JobFacet[];
  work_type: JobFacet[];
  action: JobFacet[];
  posted_age_bucket: JobFacet[];
};

// The backend returns work_type / action as dicts (`{remote: 902, ...}`) and
// company/country/source as arrays of `{name, count}`. Every consumer on the
// web side iterates a uniform `[{value, count}, ...]` shape, so normalize here.
type RawFacets = {
  work_type?: Record<string, number>;
  company?: { name: string; count: number }[];
  country?: { name: string; count: number }[];
  source?: { name: string; count: number }[];
  action?: Record<string, number>;
  posted_age_bucket?: Record<string, number> | { name: string; count: number }[];
  cached?: boolean;
};

function objectToFacet(obj: Record<string, number> | undefined): JobFacet[] {
  if (!obj) return [];
  return Object.entries(obj)
    .map(([value, count]) => ({ value, count: Number(count) || 0 }))
    .sort((a, b) => b.count - a.count);
}

function namedToFacet(
  arr: { name: string; count: number }[] | undefined,
): JobFacet[] {
  if (!arr) return [];
  return arr.map((x) => ({ value: x.name, count: Number(x.count) || 0 }));
}

export async function getJobFacets(params?: ListJobsParams): Promise<JobFacets | null> {
  try {
    const raw = await request<RawFacets>("/jobs/facets", {
      params: params as QueryParams | undefined,
    });
    return {
      company: namedToFacet(raw.company),
      country: namedToFacet(raw.country),
      source: namedToFacet(raw.source),
      work_type: objectToFacet(raw.work_type),
      action: objectToFacet(raw.action),
      posted_age_bucket: Array.isArray(raw.posted_age_bucket)
        ? namedToFacet(raw.posted_age_bucket)
        : objectToFacet(raw.posted_age_bucket),
    };
  } catch (e) {
    if (e instanceof Error && e.message.includes("404")) return null;
    throw e;
  }
}

/** Mark a batch of ids via the server bulk endpoint. Falls back to N
 *  single-row POSTs when the endpoint is missing (404) so the UI keeps
 *  working during the backend rollout. */
export async function bulkMarkAction(
  ids: number[],
  action: JobAction,
  reason?: string,
): Promise<{ accepted: number }> {
  if (ids.length === 0) return { accepted: 0 };
  try {
    return await request<{ accepted: number }>("/jobs/bulk/action", {
      method: "POST",
      body: { ids, action, reason: reason ?? null },
    });
  } catch (e) {
    if (e instanceof Error && e.message.includes("404")) {
      await Promise.all(ids.map((id) => markAction(id, action, reason)));
      return { accepted: ids.length };
    }
    throw e;
  }
}

export function archiveJob(id: number): Promise<{ status: string; is_archived: string }> {
  return request<{ status: string; is_archived: string }>(`/jobs/${id}/archive`, {
    method: "POST",
  });
}

export function unarchiveJob(
  id: number,
): Promise<{ status: string; is_archived: string }> {
  return request<{ status: string; is_archived: string }>(`/jobs/${id}/unarchive`, {
    method: "POST",
  });
}

/** Add the row's company to the ingest blacklist (persists to
 *  `config/settings.toml [filters].company_blacklist`) and retroactively
 *  archive every existing row from that company. The blacklist is
 *  re-read at the top of every ingest cycle, so future runs skip the
 *  company without a restart. */
export function blacklistCompany(
  id: number,
): Promise<{
  status: string;
  company: string;
  added_to_blacklist: boolean;
  archived_rows: number;
}> {
  return request(`/jobs/${id}/blacklist-company`, { method: "POST" });
}

/** Bulk archive a batch of ids. Tries the server bulk endpoint first and
 *  falls back to N parallel single-row POSTs when the endpoint is missing.
 *
 *  The server-side ``/jobs/bulk/archive`` route isn't shipped yet; requests
 *  today hit ``/jobs/{job_id}/archive`` with ``job_id="bulk"`` and come back
 *  as 422 (pydantic int parsing) rather than 404. We treat both statuses as
 *  "route absent" so this wrapper survives whichever of the two outcomes
 *  the backend currently produces. */
export async function bulkArchive(
  ids: number[],
): Promise<{ accepted: number }> {
  if (ids.length === 0) return { accepted: 0 };
  try {
    return await request<{ accepted: number }>("/jobs/bulk/archive", {
      method: "POST",
      body: { ids },
    });
  } catch (e) {
    if (
      e instanceof Error &&
      (e.message.includes("404") || e.message.includes("422"))
    ) {
      await Promise.all(ids.map((id) => archiveJob(id)));
      return { accepted: ids.length };
    }
    throw e;
  }
}

export function getJob(id: number): Promise<Job> {
  return request<Job>(`/jobs/${id}`);
}

/** Query params accepted by `/jobs/stats`. The backend mirrors `/jobs`
 *  filters so passing the same payload keeps the HiringFunnel honest about
 *  what the visible table shows. */
export interface JobStatsParams {
  action?: JobAction | "none";
  min_score?: number;
  max_score?: number;
  remote_only?: boolean;
  work_type_in?: string;
  posted_after?: string;
  company_in?: string;
  is_archived?: boolean;
  include_archived?: boolean;
}

export function getJobStats(params?: JobStatsParams): Promise<JobStats> {
  return request<JobStats>("/jobs/stats", {
    params: params as QueryParams | undefined,
  });
}

/** Fetch the homepage + /stats composite aggregate for the chosen window.
 *  Server-side 60 s cache; a 30 s client stale-time pairs with that so the
 *  UI stays snappy without drifting more than a minute behind reality. */
export function getStatsAggregate(
  window: StatsWindow = "30d",
): Promise<StatsAggregateResponse> {
  return request<StatsAggregateResponse>("/stats/aggregate", {
    params: { window },
  });
}

export function markAction(id: number, action: JobAction, reason?: string): Promise<void> {
  return request<void>(`/jobs/${id}/action`, {
    method: "POST",
    body: { action, reason: reason ?? null },
  });
}

export function rescore(ids: number[], model_override?: string): Promise<{ accepted: number }> {
  return request<{ accepted: number }>("/rescore", {
    method: "POST",
    body: { ids, model_override: model_override ?? null },
  });
}

export function getSettings(): Promise<Settings> {
  return request<Settings>("/settings");
}

export function saveSettings(s: Settings): Promise<Settings> {
  return request<Settings>("/settings", { method: "POST", body: s });
}

/* Batch W (MT-930 / MT-932 / MT-963) — user-side scorer knobs.
 * Three deterministic re-rank inputs persisted on ``users``. The chip
 * UIs on /settings/preferences read this catalogue + payload then PUT
 * the writer back. NO LLM round-trip. */

export type RolePreferences = {
  prefer: string[];
  avoid: string[];
};

export type GeoPreferences = {
  buckets: string[];
  country?: string | null;
};

export type UserPreferences = {
  min_unified_score: number | null;
  role_preferences: RolePreferences | null;
  geo_preferences: GeoPreferences | null;
};

export type PreferenceCatalogues = {
  roles: { slug: string; label: string }[];
  geo_buckets: string[];
};

export function getMyPreferences(): Promise<UserPreferences> {
  return request<UserPreferences>("/me/preferences");
}

export function saveMyPreferences(p: UserPreferences): Promise<UserPreferences> {
  return request<UserPreferences>("/me/preferences", {
    method: "PUT",
    body: p,
  });
}

export function getPreferenceCatalogues(): Promise<PreferenceCatalogues> {
  return request<PreferenceCatalogues>("/me/preferences/catalogue");
}

export function listOpenRouterModels(
  opts: { freeOnly?: boolean; search?: string; limit?: number } = {},
): Promise<OpenRouterModelsResponse> {
  return request<OpenRouterModelsResponse>("/openrouter/models", {
    params: {
      free_only: opts.freeOnly ?? false,
      search: opts.search ?? undefined,
      limit: opts.limit ?? undefined,
    },
  });
}

export type SourceInfo = {
  name: string;
  label: string;
  requires_auth: boolean;
  default_on: boolean;
  enabled: boolean;
};

export function listSources(): Promise<{ data: SourceInfo[] }> {
  return request<{ data: SourceInfo[] }>("/sources");
}

export function getPrompt(kind: "score" | "filter" = "score"): Promise<string> {
  return request<string>(`/prompt/${kind}`, { asText: true });
}

export function savePrompt(content: string, kind: "score" | "filter" = "score"): Promise<{ bytes: number }> {
  return request<{ bytes: number }>(`/prompt/${kind}`, { method: "POST", body: { content } });
}

// ---------------------------------------------------------------------------
// procs (T280)
// ---------------------------------------------------------------------------

export type ProcName = "ingest" | "score";
export type ProcState = "idle" | "running" | "paused" | "exited";
export type ProcAction = "start" | "stop" | "pause" | "resume";

export type ProcStatus = {
  name: ProcName;
  state: ProcState;
  pid: number | null;
  started_at: number | null;
  exit_code: number | null;
  args: string[];
};

export type LogLine = { ts: number; text: string };

export function getProcs(): Promise<ProcStatus[]> {
  return request<ProcStatus[]>("/procs");
}

export function getProc(name: ProcName): Promise<ProcStatus> {
  return request<ProcStatus>(`/procs/${name}`);
}

export function procAction(
  name: ProcName,
  action: ProcAction,
  args?: string[],
): Promise<ProcStatus> {
  return request<ProcStatus>(`/procs/${name}/action`, {
    method: "POST",
    body: { action, args: args ?? null },
  });
}

export function getProcLogs(name: ProcName, tail = 200): Promise<{ lines: LogLine[] }> {
  return request<{ lines: LogLine[] }>(`/procs/${name}/logs`, { params: { tail } });
}

// T-505: structured session-scope metrics. `started_at` is null before
// the proc's first run; the UI renders "awaiting first cycle" in that
// case and "Last session" when the proc is idle but metrics still carry
// non-zero counters from the most recent run.
export type ProcCounters = {
  fetched: number;
  scored: number;
  duplicates: number;
  off_topic: number;
  failed: number;
  cycles: number;
};

export type ProcOperational = {
  tokens_total: number;
  tokens_per_sec_60s: number;
  retries: number;
  errors: number;
  avg_row_latency_ms_60s: number;
};

export type ProcMetrics = {
  process: string;
  started_at: number | null;
  counters: ProcCounters;
  operational: ProcOperational;
};

export function getProcMetrics(name: ProcName): Promise<ProcMetrics> {
  return request<ProcMetrics>(`/procs/${name}/metrics`);
}

// Legacy text endpoint kept around for any route still editing the raw
// TOML via Monaco. The new structured editor (A11) uses
// `getProfile()`/`putProfile()` below, which talk to
// `/settings/profile` and exchange a typed `CandidateProfile` JSON payload.
export function getProfileToml(): Promise<string> {
  return request<string>("/profile", { asText: true });
}

export function saveProfileToml(content: string): Promise<{ bytes: number }> {
  return request<{ bytes: number }>("/profile", { method: "POST", body: { content } });
}

// ---------------------------------------------------------------------------
// Candidate profile (structured) — lands with sibling agent A5. Every
// helper is tolerant to a 404 so the visual editor can ship before the
// backend migration runs; callers branch on `ApiError.status === 404`.
// ---------------------------------------------------------------------------

export type ProfileFormat = "toml" | "yaml" | "json";

/** Mirrors the real `CandidateProfile` Pydantic schema at
 *  `core/profile/schema.py`. Only the well-known fields the visual form
 *  touches are typed; everything else rides through the `[k: string]:
 *  unknown` index signatures so PUT round-trips preserve the rich
 *  scoring-prompt inputs (`personality`, `psych_traits`, `weights`,
 *  `preferences.positive_modifiers`, …) untouched. */
export type CandidateProfile = {
  candidateProfile?: {
    identity?: string;
    summary?: string;
    total_years?: number;
    target_roles?: string[];
    proof_stack?: unknown[];
    [k: string]: unknown;
  };
  core?: { tools?: string[]; [k: string]: unknown };
  secondary?: { tools?: string[]; [k: string]: unknown };
  exploratory?: { tools?: string[]; [k: string]: unknown };
  avoid_stack?: Record<string, string>;
  constraints?: {
    preferred_work_modes?: string[];
    reject_phrases?: string[];
    geography?: {
      preferred?: string;
      primary_regions?: string[];
      acceptable_with_visa?: string[];
      neutral?: string;
      penalized?: string;
      dealbreaker?: string;
      israel_policy?: string;
      [k: string]: unknown;
    };
    salary?: {
      floor?: Record<string, number>;
      target_min?: Record<string, number>;
      target_max?: Record<string, number>;
      stretch?: string;
      [k: string]: unknown;
    };
    [k: string]: unknown;
  };
  hard_no?: Record<string, boolean | unknown>;
  preferences?: {
    reject_phrases?: string[];
    preferred_domains?: string[];
    avoid_domains?: string[];
    [k: string]: unknown;
  };
  [k: string]: unknown;
};

export type ProfileImportResponse = {
  proposed: CandidateProfile;
  current: CandidateProfile;
};

export function getProfile(): Promise<CandidateProfile> {
  return request<CandidateProfile>("/settings/profile");
}

export function putProfile(profile: CandidateProfile): Promise<CandidateProfile> {
  return request<CandidateProfile>("/settings/profile", {
    method: "PUT",
    body: profile,
  });
}

export function exportProfile(format: ProfileFormat): Promise<string> {
  return request<string>("/settings/profile/export", {
    method: "POST",
    params: { format },
    asText: true,
  });
}

export function importProfile(
  text: string,
  format: ProfileFormat,
  apply: boolean,
): Promise<ProfileImportResponse> {
  return request<ProfileImportResponse>("/settings/profile/import", {
    method: "POST",
    params: { format, apply },
    rawBody: text,
    rawContentType: "text/plain",
  });
}

// ---------------------------------------------------------------------------
// Auto-profile (resume → draft CandidateProfile). The request is a
// multipart upload; `request<T>` only handles JSON / raw-text bodies, so we
// talk to fetch directly here. Preview-only: the server never writes to
// disk on this route. Commit goes through `commitProfile` below.
// ---------------------------------------------------------------------------

export type AutoProfileResponse = {
  draft_profile: CandidateProfile;
  warnings: string[];
  token_cost: number;
  model_used: string;
};

export async function autoProfile(
  files: File[],
): Promise<AutoProfileResponse> {
  const form = new FormData();
  for (const f of files) form.append("files", f, f.name);
  // MT-99: forward the active locale on the multipart fetch too — the
  // ``request<T>`` helper handles JSON paths but multipart calls land
  // on bare ``fetch``. Without this the server resolves locale from
  // the OS-default ``Accept-Language`` and the welcome email subject
  // ships in English to a German UI.
  const headers: Record<string, string> = {};
  attachLocaleHeader(headers);
  const res = await fetch(`${BASE}/settings/auto_profile`, {
    method: "POST",
    body: form,
    cache: "no-store",
    credentials: "include",
    headers: Object.keys(headers).length ? headers : undefined,
  });
  if (!res.ok) await throwApiError("POST", "/settings/auto_profile", res);
  return (await res.json()) as AutoProfileResponse;
}

export type CommitProfileResponse = {
  written_bytes: number;
  backup_path: string | null;
};

export function commitProfile(
  profile: CandidateProfile,
): Promise<CommitProfileResponse> {
  return request<CommitProfileResponse>("/settings/commit_profile", {
    method: "POST",
    body: { profile },
  });
}

// ---------------------------------------------------------------------------
// MT-06 onboarding finalize.
// ---------------------------------------------------------------------------

export type LocationScope =
  | "city"
  | "country"
  | "continent"
  | "remote"
  | "worldwide"
  | "selected_countries";

export type WorkMode = "remote" | "hybrid" | "onsite" | "any";

export interface FinalizeOnboardingRequest {
  profile: CandidateProfile;
  location_scope: LocationScope;
  location_targets: string[] | null;
  work_mode: WorkMode;
}

export interface FinalizeOnboardingResponse {
  first_run_id: string;
  profile_committed_at: string;
}

/** Finalise onboarding: commit the parsed profile + the two-question
 *  wizard answers, receive a `first_run_id` to mount on the scan-progress
 *  strip on the `/triage` route. */
export function finalizeOnboarding(
  body: FinalizeOnboardingRequest,
): Promise<FinalizeOnboardingResponse> {
  return request<FinalizeOnboardingResponse>("/onboarding/finalize", {
    method: "POST",
    body,
  });
}

// ---------------------------------------------------------------------------
// T-506: onboarding, archetype, scoring-prompt overrides.
//
// Kept on a separate cluster from the strict `SettingsPayload` flow because
// `POST /settings` shape must stay backwards-compatible (ticket DNB
// invariant). These four helpers talk to the new `/settings/onboarding`,
// `/settings/overrides`, `/settings/scoring_prompt`, and `/onboarding/*`
// endpoints added alongside the wizard.
// ---------------------------------------------------------------------------

export type ArchetypeSlug =
  | "ai_engineer"
  | "devops"
  | "backend"
  | "sysadmin"
  | "data_engineer"
  | "frontend";

export const ARCHETYPE_LABELS: Record<ArchetypeSlug, string> = {
  ai_engineer: "AI engineer",
  devops: "DevOps / Platform",
  backend: "Backend / API",
  sysadmin: "Sysadmin / IT",
  data_engineer: "Data engineer",
  frontend: "Frontend / Full-stack",
};

// T-508: the ``onboarded`` field on this type is retired. File state
// via ``getPersonalization()`` below is the onboarding gate's only input.
export type OnboardingState = {
  archetype: ArchetypeSlug | null;
};

export function getOnboarding(): Promise<OnboardingState> {
  return request<OnboardingState>("/settings/onboarding");
}

export function putOnboarding(s: OnboardingState): Promise<OnboardingState> {
  return request<OnboardingState>("/settings/onboarding", {
    method: "PUT",
    body: s,
  });
}

export type ClassifyArchetypeResponse = {
  archetype: ArchetypeSlug | null;
  known_archetypes: ArchetypeSlug[];
};

export async function classifyArchetype(
  files: File[],
): Promise<ClassifyArchetypeResponse> {
  const form = new FormData();
  for (const f of files) form.append("files", f, f.name);
  // MT-99: same locale propagation as ``autoProfile`` — direct ``fetch``
  // bypasses the ``request<T>`` helper, so we set the header inline.
  const locale = readLocaleCookie();
  const headers: Record<string, string> = {};
  if (locale) headers["Accept-Language"] = `${locale}, en;q=0.5`;
  const res = await fetch(`${BASE}/onboarding/classify_archetype`, {
    method: "POST",
    body: form,
    cache: "no-store",
    credentials: "include",
    headers: Object.keys(headers).length ? headers : undefined,
  });
  if (!res.ok) {
    // Swallow the error — classification is best-effort by contract.
    return { archetype: null, known_archetypes: [] };
  }
  return (await res.json()) as ClassifyArchetypeResponse;
}

export function getOverrides(): Promise<string> {
  return request<string>("/settings/overrides", { asText: true });
}

export function saveOverrides(content: string): Promise<{ bytes: number }> {
  return request<{ bytes: number }>("/settings/overrides", {
    method: "POST",
    body: { content },
  });
}

export function getResolvedScoringPrompt(): Promise<string> {
  return request<string>("/settings/scoring_prompt", { asText: true });
}

// ---------------------------------------------------------------------------
// T-508 personalization surface — pill, strip, and onboarding gate all
// read from the single canonical endpoint below. File statuses flow out
// of on-disk classification (size + bytes vs shipped .example). No
// separate flag.
// ---------------------------------------------------------------------------

export type PersonalizationFileKey =
  | "candidate_profile"
  | "score_prompt"
  | "filter_prompt"
  | "search_queries"
  | "ats_companies";

export const PERSONALIZATION_FILE_KEYS: readonly PersonalizationFileKey[] = [
  "candidate_profile",
  "score_prompt",
  "filter_prompt",
  "search_queries",
  "ats_companies",
] as const;

// Only four keys accept /settings/generate/; candidate_profile uses
// /settings/auto_profile instead. Exported so the strip can guard its
// "Generate from my profile" button against the profile row.
export type GeneratableKey = Exclude<
  PersonalizationFileKey,
  "candidate_profile"
>;

export type PersonalizationFileStatus = "personalized" | "stub" | "missing";

export type PersonalizationFile = {
  key: PersonalizationFileKey;
  label: string;
  path: string;
  example_path: string;
  status: PersonalizationFileStatus;
  size: number;
  example_size: number;
  last_modified: string | null;
};

export type PersonalizationSummaryStatus =
  | "personalized"
  | "partial"
  | "default";

export type PersonalizationSummary = {
  status: PersonalizationSummaryStatus;
  personalized_count: number;
  total: number;
};

export type PersonalizationResponse = {
  summary: PersonalizationSummary;
  files: PersonalizationFile[];
  role_headline: string;
  generated_at: string;
  cached?: boolean;
  /** Set by POST /settings/personalization/skip — gate treats this as
   *  "already configured" and stops redirecting to the wizard. */
  skipped_onboarding?: boolean;
  /** MT-367 — true when the user has materialized data in the DB
   *  (≥1 ``job_scores`` row or a non-NULL ``profile_embedding`` on
   *  ``users``). The gate ORs this into its bypass alongside
   *  ``skipped_onboarding`` and ``is_ultra_admin`` so SQL-imported /
   *  admin-hydrated accounts don't get punted into the wizard. */
  has_user_data?: boolean;
};

export function getPersonalization(): Promise<PersonalizationResponse> {
  return request<PersonalizationResponse>("/settings/personalization");
}

/** Marks the user as having explicitly dismissed the onboarding wizard.
 *  Sets ``skipped_onboarding: true`` in user_settings.json and clears the
 *  server-side TTL cache so the gate's next poll no longer redirects. */
export function skipOnboarding(): Promise<void> {
  return request<void>("/settings/personalization/skip", { method: "POST" });
}

/** Raw text of one of the four generatable files (``candidate_profile``
 *  goes through ``/settings/profile``). Empty string when the file is
 *  absent. */
export function getPersonalizationFile(
  key: GeneratableKey,
): Promise<string> {
  return request<string>(`/settings/file/${key}`, { asText: true });
}

export type DraftResponse = {
  draft_content: string;
  warnings: string[];
  model_used: string;
  tokens_spent: number;
};

export function generateFile(key: GeneratableKey): Promise<DraftResponse> {
  return request<DraftResponse>(`/settings/generate/${key}`, {
    method: "POST",
  });
}

export type CommitFileResponse = {
  path: string;
  bytes_written: number;
  status: PersonalizationFileStatus;
};

export function commitFile(
  key: GeneratableKey,
  content: string,
): Promise<CommitFileResponse> {
  return request<CommitFileResponse>(`/settings/commit/${key}`, {
    method: "POST",
    body: { content },
  });
}

/* ---------------------------------------------------------------------- *
 * MT-803 — Triage pipeline-status surface.
 *
 * The pill polls ``/triage/pipeline-status`` every 30 s and renders a
 * green/amber/red dot per the rule documented in the ticket. On red,
 * the click handler calls ``/triage/refresh`` which enqueues an
 * immediate per-user ingest tick (rate-limited per plan — Free 1/day,
 * Plus 5/day, Pro unlimited; over-cap returns 429 with Retry-After).
 * ---------------------------------------------------------------------- */

export type PipelineHealth = "green" | "amber" | "red";

export type PipelineStatus = {
  /** ISO timestamp of newest ``maintenance_runs`` row name='ingest'. */
  last_cycle_at: string | null;
  /** ISO timestamp of newest ``job_listings.created_at``. */
  last_insert_at: string | null;
  /** Caller-scoped ``job_scores`` rows since today's local midnight. */
  new_today_count: number;
  /** Inserts grouped by source over the rolling last 24 h. */
  per_source_24h: Record<string, number>;
  /** Server-side green/amber/red verdict (frozen contract). */
  health: PipelineHealth;
};

export type RefreshAccepted = {
  run_id: string;
  used: number;
  cap: number | null;
  enqueued_at: string;
};

/** Resolve the browser's IANA TZ so the server can compute local-today. */
function browserTimezone(): string | undefined {
  if (typeof Intl === "undefined") return undefined;
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || undefined;
  } catch {
    return undefined;
  }
}

export function getPipelineStatus(): Promise<PipelineStatus> {
  const tz = browserTimezone();
  return request<PipelineStatus>("/triage/pipeline-status", {
    params: tz ? { tz } : undefined,
  });
}

export function refreshPipeline(): Promise<RefreshAccepted> {
  return request<RefreshAccepted>("/triage/refresh", { method: "POST" });
}
