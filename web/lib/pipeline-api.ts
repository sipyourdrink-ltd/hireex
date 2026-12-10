import { API_BASE } from "@/lib/api-base";

export const DISCOVERY_RUN_STATUSES = [
  "queued",
  "active",
  "paused",
  "completed",
  "stopped_by_user",
  "limit_reached",
  "failed",
] as const;

export type DiscoveryRunStatus = (typeof DISCOVERY_RUN_STATUSES)[number];

export type DiscoveryRun = {
  id: string;
  status: DiscoveryRunStatus;
  networkCalls: number;
  tokens: number;
};

export type DiscoverySchedule = {
  enabled: boolean;
  mode: "lite" | "standard";
  nextRunAt: string | null;
};

export type PipelineSnapshot = {
  run: DiscoveryRun | null;
  schedule: DiscoverySchedule;
  autoPipeline: boolean;
};

export type AutomaticSearchState = {
  schedule: DiscoverySchedule;
  autoPipeline: boolean;
};

export class PipelineApiError extends Error {
  constructor(readonly status: number) {
    super(status === 0 ? "pipeline_offline" : `pipeline_${status}`);
    this.name = "PipelineApiError";
  }
}

function record(value: unknown): Record<string, unknown> | null {
  return typeof value === "object" && value !== null && !Array.isArray(value)
    ? value as Record<string, unknown>
    : null;
}

function finiteCount(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
}

function parseRun(value: unknown): DiscoveryRun | null {
  const body = record(value);
  const usage = record(body?.usage);
  if (
    !body || typeof body.id !== "string" || body.id.length === 0 ||
    typeof body.status !== "string" ||
    !(DISCOVERY_RUN_STATUSES as readonly string[]).includes(body.status) ||
    !finiteCount(usage?.network_calls) || !finiteCount(usage?.tokens)
  ) {
    return null;
  }
  return {
    id: body.id,
    status: body.status as DiscoveryRunStatus,
    networkCalls: usage.network_calls,
    tokens: usage.tokens,
  };
}

function parseSchedule(value: unknown): DiscoverySchedule | null {
  const body = record(value);
  if (
    !body || typeof body.enabled !== "boolean" ||
    (body.mode !== "lite" && body.mode !== "standard") ||
    !(body.next_run_at === null || typeof body.next_run_at === "string")
  ) {
    return null;
  }
  return { enabled: body.enabled, mode: body.mode, nextRunAt: body.next_run_at };
}

async function request(path: string, init: RequestInit = {}): Promise<unknown> {
  let response: Response;
  try {
    const headers = new Headers(init.headers);
    if (init.body !== undefined) headers.set("content-type", "application/json");
    response = await fetch(`${API_BASE}${path}`, {
      cache: "no-store",
      ...init,
      headers,
    });
  } catch (error) {
    if (error instanceof Error && error.name === "AbortError") throw error;
    throw new PipelineApiError(0);
  }
  let body: unknown = null;
  try {
    body = await response.json();
  } catch {
    body = null;
  }
  if (!response.ok) throw new PipelineApiError(response.status);
  return body;
}

export async function getPipelineSnapshot(signal?: AbortSignal): Promise<PipelineSnapshot> {
  const [historyBody, scheduleBody, settingsBody] = await Promise.all([
    request("/discovery/runs?page=1&page_size=5", { signal }),
    request("/discovery/schedule", { signal }),
    request("/settings", { signal }),
  ]);
  const history = record(historyBody);
  const settings = record(settingsBody);
  const schedule = parseSchedule(scheduleBody);
  if (!history || !Array.isArray(history.items) || !schedule || typeof settings?.auto_pipeline !== "boolean") {
    throw new PipelineApiError(502);
  }
  const runs = history.items.map(parseRun);
  if (runs.some((run) => run === null)) throw new PipelineApiError(502);
  const validRuns = runs as DiscoveryRun[];
  const run = validRuns.find((candidate) => ["queued", "active", "paused"].includes(candidate.status))
    ?? validRuns[0]
    ?? null;
  return { run, schedule, autoPipeline: settings.auto_pipeline };
}

export async function startDiscovery(signal?: AbortSignal): Promise<DiscoveryRun> {
  const body = await request("/discovery/runs", {
    method: "POST",
    body: JSON.stringify({ mode: "lite" }),
    signal,
  });
  const run = parseRun(body);
  if (!run) throw new PipelineApiError(502);
  return run;
}

export async function executeDiscovery(id: string, signal?: AbortSignal): Promise<DiscoveryRun> {
  const body = record(await request("/discovery/runs/" + encodeURIComponent(id) + "/execute", {
    method: "POST",
    signal,
  }));
  const run = parseRun(body?.run);
  if (!run || run.id !== id) throw new PipelineApiError(502);
  return run;
}

export async function controlDiscovery(
  id: string,
  action: "pause" | "resume" | "stop",
  signal?: AbortSignal,
): Promise<DiscoveryRun> {
  const body = await request(`/discovery/runs/${encodeURIComponent(id)}/${action}`, {
    method: "POST",
    body: JSON.stringify({}),
    signal,
  });
  const run = parseRun(body);
  if (!run || run.id !== id) throw new PipelineApiError(502);
  return run;
}

export async function setAutomaticSearch(
  enabled: boolean,
  signal?: AbortSignal,
): Promise<AutomaticSearchState> {
  const settingsBody = await request("/settings", {
    method: "PUT",
    body: JSON.stringify({ auto_pipeline: enabled }),
    signal,
  });
  const settings = record(settingsBody);
  if (settings?.auto_pipeline !== enabled) throw new PipelineApiError(502);
  const body = await request("/discovery/schedule", enabled
    ? {
        method: "PUT",
        body: JSON.stringify({
          enabled: true,
          mode: "lite",
          next_run_at: new Date().toISOString(),
        }),
        signal,
      }
    : { method: "DELETE", signal });
  const schedule = parseSchedule(body);
  if (!schedule || schedule.enabled !== enabled) throw new PipelineApiError(502);
  return { schedule, autoPipeline: enabled };
}
