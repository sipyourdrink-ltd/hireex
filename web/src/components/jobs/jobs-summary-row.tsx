/* At-a-glance aggregate for the rows currently visible after filtering.
 * Recomputes client-side via useMemo whenever the fetched page changes. */
"use client";

import { useMemo } from "react";

import type { Job } from "@/lib/api";

function median(xs: number[]): number | null {
  if (xs.length === 0) return null;
  const sorted = [...xs].sort((a, b) => a - b);
  const mid = Math.floor(sorted.length / 2);
  return sorted.length % 2 === 0
    ? (sorted[mid - 1] + sorted[mid]) / 2
    : sorted[mid];
}

function isRemote(j: Job): boolean {
  return (j.work_type ?? "").toLowerCase().includes("remote");
}

export function JobsSummaryRow({ rows }: { rows: readonly Job[] }) {
  const stats = useMemo(() => {
    if (rows.length === 0) {
      return null;
    }
    const scores: number[] = [];
    const companies = new Set<string>();
    let remote = 0;
    for (const r of rows) {
      const s = r.final_score;
      if (typeof s === "number" && Number.isFinite(s)) scores.push(s);
      if (r.company_title) companies.add(r.company_title);
      if (isRemote(r)) remote += 1;
    }
    const mean =
      scores.length > 0
        ? scores.reduce((acc, n) => acc + n, 0) / scores.length
        : null;
    return {
      count: rows.length,
      mean,
      median: median(scores),
      remotePct: (remote / rows.length) * 100,
      distinctCompanies: companies.size,
    };
  }, [rows]);

  if (!stats) return null;

  const fmt = (n: number | null) => (n == null ? "–" : n.toFixed(1));

  return (
    <div
      role="status"
      aria-live="polite"
      className="sticky bottom-0 z-[1] flex flex-wrap items-center gap-4 border-t border-border bg-background px-3 py-2 text-xs text-muted-foreground"
    >
      <span>
        count <strong className="text-foreground">{stats.count}</strong>
      </span>
      <span>
        mean score <strong className="text-foreground">{fmt(stats.mean)}</strong>
      </span>
      <span>
        median <strong className="text-foreground">{fmt(stats.median)}</strong>
      </span>
      <span>
        % remote{" "}
        <strong className="text-foreground">{stats.remotePct.toFixed(0)}%</strong>
      </span>
      <span>
        companies{" "}
        <strong className="text-foreground">{stats.distinctCompanies}</strong>
      </span>
    </div>
  );
}
