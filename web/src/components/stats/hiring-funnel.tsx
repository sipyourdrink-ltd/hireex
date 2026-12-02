"use client";

import { useQuery } from "@tanstack/react-query";
import * as React from "react";

import { RecencySparkline } from "@/components/stats/recency-sparkline";
import { ScoreBucketChart } from "@/components/stats/score-bucket-chart";
import { StatCard } from "@/components/stats/stat-card";
import { getJobStats, type JobStats, type JobStatsParams } from "@/lib/api";
import { cn } from "@/lib/utils";

interface HiringFunnelProps {
  /** Render only the four funnel stat cards (used on Applied/Skipped). */
  compact?: boolean;
  className?: string;
  /** Optional stats filter payload. When omitted (default), the funnel
   *  mirrors /jobs' default view; on /jobs we propagate the active
   *  ``useJobsFilters`` state so the figures match the visible table.
   *  URL-state changes are debounced 200 ms to avoid burst refetching. */
  filters?: JobStatsParams;
}

const EMPTY: JobStats = {
  total: 0,
  scored: 0,
  applied: 0,
  skipped: 0,
  active: 0,
  found_today: 0,
  scored_today: 0,
  applied_today: 0,
  avg_unified: null,
  avg_match: null,
  avg_role_fit: null,
  by_bucket: { applied: 0, next: 0, maybe: 0, skip: 0 },
  by_day: [],
  dedup_hit_rate: 0,
  tokens_saved_est: 0,
};

/** Format a token count as a short human-readable number
 *  (e.g. 8412 -> "8.4K", 1_200_000 -> "1.2M"). */
function fmtTokens(n: number): string {
  if (n < 1000) return String(n);
  if (n < 1_000_000) return `${(n / 1000).toFixed(1)}K`;
  return `${(n / 1_000_000).toFixed(1)}M`;
}

/** Format an optional 0-100 average to 1 decimal place, or "—" when null. */
function fmt1(v: number | null | undefined): string {
  if (v == null || Number.isNaN(v)) return "—";
  return v.toFixed(1);
}

/** Format a 0-10 axis average as "X.X / 10". */
function fmtAxis(v: number | null | undefined): string {
  if (v == null || Number.isNaN(v)) return "—";
  return `${v.toFixed(1)} / 10`;
}

/**
 * Composes the four stat cards + bucket histogram + recency sparkline.
 * On Applied/Skipped pages, pass ``compact`` to render only the funnel row.
 */
export function HiringFunnel({ compact = false, className, filters }: HiringFunnelProps) {
  // Debounce filter changes so dragging a slider / typing in search doesn't
  // issue 10 /jobs/stats requests per second. Stable JSON is fine here —
  // callers on /jobs pass a plain object built from the jobs filter hook.
  const debouncedFilters = useDebouncedFilters(filters, 200);

  const { data, isLoading } = useQuery({
    queryKey: ["jobs", "stats", debouncedFilters ?? null],
    queryFn: () => getJobStats(debouncedFilters),
    // Server caches at 10 s; match that on the client so a mount after a
    // fresh rescore reflects the new counts without waiting on a manual
    // refetch.
    staleTime: 10_000,
    refetchInterval: 30_000,
  });

  const s = data ?? EMPTY;
  const sparkCounts = last7(s.by_day);

  const loading = isLoading ? "…" : undefined;
  const n = (v: number) => (loading ? loading : v.toLocaleString());

  return (
    <div className={cn("grid gap-3", className)}>
      {/* Funnel row — triage counts (5 cards). */}
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 md:grid-cols-5">
        <StatCard
          label="Total"
          value={n(s.total)}
          spark={sparkCounts}
        />
        <StatCard
          label="Active"
          value={n(s.active)}
          accent="text-amber-600 dark:text-amber-400"
        />
        <StatCard
          label="Scored"
          value={n(s.scored)}
          accent="text-sky-600 dark:text-sky-400"
        />
        <StatCard
          label="Applied"
          value={n(s.applied)}
          accent="text-emerald-600 dark:text-emerald-400"
        />
        <StatCard
          label="Skipped"
          value={n(s.skipped)}
          accent="text-rose-600 dark:text-rose-400"
        />
      </div>

      {/* Momentum + quality row — today's ingest / score-day plus axis
          averages (5 cards). Rendered only on the non-compact dashboard
          so the Applied/Skipped pages keep their slim funnel header. */}
      {!compact && (
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 md:grid-cols-5">
          <StatCard
            label="Found today"
            value={n(s.found_today)}
            accent="text-indigo-600 dark:text-indigo-400"
          />
          <StatCard
            label="Scored today"
            value={n(s.scored_today)}
            accent="text-indigo-600 dark:text-indigo-400"
          />
          <StatCard
            label="Avg score"
            value={loading ?? fmt1(s.avg_unified)}
          />
          <StatCard
            label="Avg match"
            value={loading ?? fmt1(s.avg_match)}
          />
          <StatCard
            label="Avg role fit"
            value={loading ?? fmtAxis(s.avg_role_fit)}
          />
        </div>
      )}

      {/* Semantic-dedup telemetry line (T-414). Intentionally rendered
          as a subdued text row rather than a stat card — the funnel
          already maxes out at ten cards. Hidden entirely when the
          pipeline has never fired. */}
      {!compact && (s.dedup_hit_rate ?? 0) > 0 && (
        <p className="text-xs text-muted-foreground">
          Dedup: {((s.dedup_hit_rate ?? 0) * 100).toFixed(1)}% hits ·{" "}
          ~{fmtTokens(s.tokens_saved_est ?? 0)} tokens saved (7d)
        </p>
      )}

      {!compact && (
        <div className="grid gap-3 md:grid-cols-2">
          <ScoreBucketChart buckets={s.by_bucket} />
          <RecencySparkline data={s.by_day} />
        </div>
      )}
    </div>
  );
}

/** Pull the last 7 day-counts for the inline stat-card sparkline. */
function last7(days: { date: string; count: number }[]): number[] {
  if (days.length === 0) return [0, 0];
  return days.slice(-7).map((d) => d.count);
}

/** Returns a copy of ``value`` that only updates after ``delay`` ms of
 *  stability. Works on the shallow-stringified form of the filter payload
 *  so passing a freshly-built object every render still debounces. */
function useDebouncedFilters(
  value: JobStatsParams | undefined,
  delay: number,
): JobStatsParams | undefined {
  // Stringify to detect semantic change even when the caller allocates a new
  // object reference on every render.
  const key = value ? JSON.stringify(value) : "";
  const [debouncedKey, setDebouncedKey] = React.useState(key);
  const [debouncedValue, setDebouncedValue] = React.useState(value);

  React.useEffect(() => {
    if (key === debouncedKey) return;
    const id = setTimeout(() => {
      setDebouncedKey(key);
      setDebouncedValue(value);
    }, delay);
    return () => clearTimeout(id);
  }, [key, debouncedKey, value, delay]);

  return debouncedValue;
}
