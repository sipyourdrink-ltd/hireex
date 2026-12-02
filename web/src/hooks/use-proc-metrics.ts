/* T-505: structured proc-metrics poller.
 *
 * Polls `/procs/{name}/metrics` every 2s. Metrics are session-scoped —
 * counters reset on every proc start — so the hook feeds both the live
 * "running" view and the post-mortem "Last session" view the same way.
 * Unmigrated procs (backend missing the endpoint) return null so
 * ProcPage can feature-detect and fall back to the regex-parsed
 * `useLogStats` path. */
"use client";

import { useQuery } from "@tanstack/react-query";

import { ApiError, getProcMetrics, type ProcMetrics, type ProcName } from "@/lib/api";

export interface UseProcMetricsResult {
  /** Latest metrics snapshot, or null when the backend has no endpoint. */
  data: ProcMetrics | null;
  /** True while the first poll is in flight (no cached value yet). */
  isPending: boolean;
  /** Stable true once we know this proc is migrated. False on 404. */
  isAvailable: boolean;
}

export function useProcMetrics(name: ProcName): UseProcMetricsResult {
  // `enabled: true` always; we let the 404 surface once and cache null
  // so a pure log-only proc never pays for repeated 404s beyond the
  // refetch interval. The returned `isAvailable` flag is the feature-
  // detection signal ProcPage uses to pick the metrics-first render.
  const q = useQuery<ProcMetrics | null>({
    queryKey: ["procs", name, "metrics"],
    queryFn: async () => {
      try {
        return await getProcMetrics(name);
      } catch (e) {
        if (e instanceof ApiError && e.status === 404) return null;
        throw e;
      }
    },
    refetchInterval: 2000,
    staleTime: 1500,
    // Keep the previous value during a refetch so the numbers don't
    // flash "0" between polls.
    refetchOnWindowFocus: false,
  });
  // Null explicitly means "backend returned 404" — not migrated.
  const isAvailable = q.data !== null && q.data !== undefined;
  return {
    data: (q.data ?? null) as ProcMetrics | null,
    isPending: q.isPending,
    isAvailable,
  };
}
