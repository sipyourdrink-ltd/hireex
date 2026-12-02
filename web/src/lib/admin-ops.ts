/* MT-871 — Admin Ops API surface (TanStack Query).
 *
 * Hooks for ``/admin/ops/*`` (the MVP ops runner panel). Hits the same
 * Next-side proxy under ``/api/admin/*`` as every other admin call, so
 * the FastAPI ``Depends(require_admin)`` mount is what actually gates
 * access — the proxy is just a same-origin tunnel.
 *
 * Read-only this round: jobs catalogue + last-N runs + fire-and-forget
 * trigger. Cron editing (PATCH /admin/ops/jobs/{name}) lives in a
 * follow-up ticket.
 */
"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";

const PROXY_PREFIX = "/api/admin";

function _shape(prefix: string, statusCode: number): string {
  if (statusCode === 401) return `${prefix}: not signed in.`;
  if (statusCode === 403) return `${prefix}: admin access required.`;
  if (statusCode === 404) return `${prefix}: not found.`;
  if (statusCode === 409) return `${prefix}: conflict (CLI-only job).`;
  if (statusCode === 429) return `${prefix}: rate limit hit, retry later.`;
  if (statusCode >= 500) return `${prefix}: server error (${statusCode}).`;
  return `${prefix}: request failed (${statusCode}).`;
}

async function jget<T>(path: string): Promise<T> {
  const res = await fetch(`${PROXY_PREFIX}${path}`, {
    cache: "no-store",
    credentials: "include",
  });
  if (!res.ok) throw new Error(_shape(`admin GET ${path}`, res.status));
  return (await res.json()) as T;
}

async function jpost<T>(path: string): Promise<T> {
  const res = await fetch(`${PROXY_PREFIX}${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: "{}",
    credentials: "include",
  });
  if (!res.ok) throw new Error(_shape(`admin POST ${path}`, res.status));
  return (await res.json()) as T;
}

// ---------------------------------------------------------------------
// Types — mirror the Pydantic schemas in api/routes/admin/ops.py.
// ---------------------------------------------------------------------
export type OpsJob = {
  name: string;
  cron: string;
  body: string;
  // MT-973: backend-defaults-to-empty if missing so old API replicas
  // don't break the panel during deploys.
  description?: string;
  if_stops?: string;
};

export type OpsRun = {
  id: number;
  name: string;
  started_at: string;
  finished_at: string | null;
  ok: boolean | null;
  rows_touched: number;
  error: string | null;
};

export type OpsTriggerResponse = {
  name: string;
  triggered: boolean;
  detail: string;
};

// ---------------------------------------------------------------------
// Hooks.
// ---------------------------------------------------------------------
/** Catalogue of in-process maintenance jobs (cron + body symbol). */
export function useOpsJobs() {
  return useQuery<OpsJob[]>({
    queryKey: ["admin", "ops", "jobs"],
    queryFn: () => jget<OpsJob[]>(`/ops/jobs`),
    // The catalogue is fixed at process boot — refetch is cheap, so a
    // 60s stale window is plenty.
    staleTime: 60_000,
  });
}

/** Last ``limit`` runs across every job (or one if ``name`` is set). */
export function useOpsRuns(opts: { limit?: number; name?: string } = {}) {
  const { limit = 10, name } = opts;
  const qs = new URLSearchParams();
  qs.set("limit", String(limit));
  if (name) qs.set("name", name);
  return useQuery<OpsRun[]>({
    queryKey: ["admin", "ops", "runs", limit, name ?? ""],
    queryFn: () => jget<OpsRun[]>(`/ops/runs?${qs.toString()}`),
    // Runs land asynchronously after a trigger — auto-refresh so the
    // operator sees the audit row appear without manual reload.
    staleTime: 5_000,
    refetchInterval: 15_000,
  });
}

/** Manual fire-and-forget kick of one job body. */
export function useTriggerJob() {
  const qc = useQueryClient();
  return useMutation<OpsTriggerResponse, Error, { name: string }>({
    mutationFn: ({ name }) => jpost<OpsTriggerResponse>(`/ops/jobs/${name}/trigger`),
    onSuccess: (data) => {
      toast.success(`Triggered ${data.name} — watch the runs panel.`);
      qc.invalidateQueries({ queryKey: ["admin", "ops", "runs"] }).catch(() => {});
    },
    onError: (err) => {
      toast.error(err.message);
    },
  });
}
