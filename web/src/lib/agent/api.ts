/* Thin fetch wrappers for `/agent/*` HTTP endpoints.
 *
 * MT-934: requests are now routed through the Next.js same-origin
 * proxy at ``/api/agent/[...path]`` (mirrors ``/api/admin/[...path]``).
 * Pre-fix the wrapper hit ``${NEXT_PUBLIC_API_BASE}/agent/...`` cross-
 * origin, which dropped the session cookie (no ``credentials:
 * "include"``, plus the prod ``__Host-hireex-session`` cookie is
 * host-locked to app.example.com). The page's `AgentErrorBanner`
 * therefore saw 401 on every load and bounced the user to /login —
 * a logged-in admin could not reach /agent/overview at all. The
 * proxy keeps the cookie on the same origin and forwards it to the
 * FastAPI backend on the private network.
 *
 * Each helper returns the typed payload directly; transport errors
 * raise `AgentApiError` so callers can branch on `.status`. */

import type {
  AgentFacetsResponse,
  AgentStartResponse,
  AgentStatus,
  CompanyDetailResponse,
  CompanyListResponse,
  CompanyStatus,
  JobPostingListResponse,
  ProbeKind,
  ProbeListResponse,
  QueryListResponse,
  SessionRunBudget,
  SignalListResponse,
  TavilyStatus,
} from "@/lib/agent/types";

// MT-934: same-origin path; the Edge proxy at
// ``/api/agent/[...path]/route.ts`` forwards the cookie to the
// FastAPI backend. Call sites already prefix paths with ``/agent/``,
// so ``BASE = "/api"`` yields the URL ``/api/agent/<rest>``.
const BASE = "/api";

export class AgentApiError extends Error {
  readonly status: number;
  readonly method: string;
  readonly path: string;
  readonly detail: string;
  /** Raw upstream response text for diagnostics. Identical to `detail`
   *  until the backend surfaces a distinct `upstream` field. */
  readonly upstream: string;

  constructor(
    method: string,
    path: string,
    status: number,
    detail: string,
    upstream?: string,
  ) {
    super(`${method} ${path} failed: ${status} ${detail}`);
    this.name = "AgentApiError";
    this.status = status;
    this.method = method;
    this.path = path;
    this.detail = detail;
    this.upstream = upstream ?? detail;
  }
}

type Params = Record<string, string | number | boolean | null | undefined>;

function buildQuery(params?: Params): string {
  if (!params) return "";
  const entries = Object.entries(params).flatMap<[string, string]>(([k, v]) =>
    v === undefined || v === null || v === "" ? [] : [[k, String(v)]],
  );
  if (entries.length === 0) return "";
  return "?" + new URLSearchParams(entries).toString();
}

async function request<T>(
  path: string,
  opts: { method?: string; params?: Params; asText?: boolean } = {},
): Promise<T> {
  const { method = "GET", params, asText = false } = opts;
  const url = `${BASE}${path}${buildQuery(params)}`;
  // MT-934: same-origin to /api/agent/... — the browser attaches
  // ``hireex-session`` / ``__Host-hireex-session`` cookies on the
  // default ``credentials: "same-origin"`` policy, no need for
  // ``include``. The Edge proxy reads ``cookie`` from the incoming
  // request and forwards it to FastAPI on the private network.
  const res = await fetch(url, { method, cache: "no-store" });
  if (!res.ok) {
    const detail = await res.text().catch(() => "");
    throw new AgentApiError(method, path, res.status, detail);
  }
  if (asText) return (await res.text()) as unknown as T;
  if (res.status === 204) return undefined as unknown as T;
  return (await res.json()) as T;
}

// ---------- Status ----------

export function getAgentStatus(): Promise<AgentStatus> {
  return request<AgentStatus>("/agent/status");
}

// ---------- Lifecycle ----------

export function startAgent(
  mode: "daemon" | "session" = "daemon",
  budget?: SessionRunBudget,
): Promise<AgentStartResponse> {
  // The `start` route currently accepts only `?mode=`, but we pass any
  // budget overrides as additional params so a future backend change
  // can pick them up without a UI bump (extra unknown params are
  // ignored by FastAPI today).
  return request<AgentStartResponse>("/agent/start", {
    method: "POST",
    params: {
      mode,
      ...(budget?.wall_seconds != null
        ? { wall_seconds: budget.wall_seconds }
        : {}),
      ...(budget?.tokens != null ? { tokens: budget.tokens } : {}),
      ...(budget?.http_calls != null ? { http_calls: budget.http_calls } : {}),
    },
  });
}

export function stopAgent(): Promise<{ run_id?: string; stopped_at?: string }> {
  return request("/agent/stop", { method: "POST" });
}

/** Shape returned by each item in `GET /agent/runs`. */
export interface AgentRunRow {
  id: string;
  registry_name: string;
  status: "queued" | "running" | "done" | "failed" | "cancelled";
  exit_code: number | null;
  cancel_signaled: boolean;
  started_at: string | null;
  finished_at: string | null;
  created_at: string | null;
  pid: number | null;
}

export interface AgentRunsResponse {
  items: AgentRunRow[];
  total: number;
}

/** List the caller's recent agent runs from `agent_runs`. Does NOT
 *  require the api-worker — reads directly from Postgres via FastAPI. */
export function listRuns(
  limit = 20,
): Promise<AgentRunsResponse> {
  return request<AgentRunsResponse>("/agent/runs", { params: { limit } });
}

export function pauseAgent(): Promise<{ status: string }> {
  return request("/agent/pause", { method: "POST" });
}

export function resumeAgent(): Promise<{ status: string }> {
  return request("/agent/resume", { method: "POST" });
}

// ---------- Read endpoints ----------

export function listCompanies(opts: {
  status?: CompanyStatus | null;
  limit?: number;
  offset?: number;
} = {}): Promise<CompanyListResponse> {
  return request<CompanyListResponse>("/agent/companies", {
    params: {
      status: opts.status ?? undefined,
      limit: opts.limit ?? 100,
      offset: opts.offset ?? 0,
    },
  });
}

export function getCompany(id: number): Promise<CompanyDetailResponse> {
  return request<CompanyDetailResponse>(`/agent/companies/${id}`);
}

export function listCompanyJobs(
  id: number,
  opts: { limit?: number; offset?: number } = {},
): Promise<JobPostingListResponse> {
  return request<JobPostingListResponse>(`/agent/companies/${id}/jobs`, {
    params: {
      limit: opts.limit ?? 100,
      offset: opts.offset ?? 0,
    },
  });
}

export function listSignals(opts: {
  channel?: string | null;
  since?: string | null;
  limit?: number;
  offset?: number;
} = {}): Promise<SignalListResponse> {
  return request<SignalListResponse>("/agent/signals", {
    params: {
      channel: opts.channel ?? undefined,
      since: opts.since ?? undefined,
      limit: opts.limit ?? 100,
      offset: opts.offset ?? 0,
    },
  });
}

export interface ListQueriesOpts {
  limit?: number;
  offset?: number;
  /** Opaque cursor returned as `next_cursor` by the previous page. */
  cursor?: string | null;
  channel?: string | null;
  intent?: string | null;
  /** Substring match on `text`. Server caps at 128 chars (400 above). */
  q?: string | null;
  /** ISO-8601 timestamp (inclusive lower bound). */
  since?: string | null;
  /** ISO-8601 timestamp (inclusive upper bound). */
  until?: string | null;
}

export function listQueries(
  opts: ListQueriesOpts = {},
): Promise<QueryListResponse> {
  return request<QueryListResponse>("/agent/queries", {
    params: {
      limit: opts.limit ?? 50,
      offset: opts.offset ?? 0,
      cursor: opts.cursor ?? undefined,
      channel: opts.channel ?? undefined,
      intent: opts.intent ?? undefined,
      q: opts.q ?? undefined,
      since: opts.since ?? undefined,
      until: opts.until ?? undefined,
    },
  });
}

export interface ListProbesOpts {
  kind?: ProbeKind | null;
  limit?: number;
  offset?: number;
  cursor?: string | null;
  since?: string | null;
  until?: string | null;
  /** `model_used` filter (exact match). */
  model?: string | null;
  /** `output->>'verdict'` filter (exact match). */
  verdict_kind?: string | null;
}

export function listProbes(
  opts: ListProbesOpts = {},
): Promise<ProbeListResponse> {
  return request<ProbeListResponse>("/agent/probes", {
    params: {
      kind: opts.kind ?? undefined,
      limit: opts.limit ?? 50,
      offset: opts.offset ?? 0,
      cursor: opts.cursor ?? undefined,
      since: opts.since ?? undefined,
      until: opts.until ?? undefined,
      model: opts.model ?? undefined,
      verdict_kind: opts.verdict_kind ?? undefined,
    },
  });
}

export function listQueryFacets(): Promise<AgentFacetsResponse> {
  return request<AgentFacetsResponse>("/agent/queries/facets");
}

export function listProbeFacets(): Promise<AgentFacetsResponse> {
  return request<AgentFacetsResponse>("/agent/probes/facets");
}

/** SSE stream URL — `EventSource` consumes this directly. Centralised
 *  so the same `NEXT_PUBLIC_API_BASE` resolution is reused. */
export function logsStreamUrl(): string {
  return `${BASE}/agent/logs/stream`;
}

// ---------- Tool metrics ----------

/** Fetch the Tavily tool status block served by `/agent/tools/tavily/metrics`.
 *  Polled by `useTavilyStatus()` every 5 s. */
export function getTavilyStatus(): Promise<TavilyStatus> {
  return request<TavilyStatus>("/agent/tools/tavily/metrics");
}
