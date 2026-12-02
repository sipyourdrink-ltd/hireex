"use client";

import * as React from "react";

import { Card, CardContent, CardTitle } from "@/components/ui/card";
import type { JobBucketCounts } from "@/lib/api";
import { cn } from "@/lib/utils";

interface ScoreBucketChartProps {
  buckets: JobBucketCounts;
  className?: string;
}

type BucketRow = {
  key: keyof JobBucketCounts;
  label: string;
  range: string;
  // Tailwind class for the filled bar segment.
  bar: string;
};

// Order: highest-score band first so the chart reads top-down like the
// pipeline. Chart fills use the neutral --chart-N ramp (defined in
// globals.css) — deliberately distinct from the state badges so a
// histogram bar can never be misread as "applied = emerald".
const ROWS: BucketRow[] = [
  { key: "applied", label: "Applied-band", range: ">= 86", bar: "bg-[var(--chart-1)]" },
  { key: "next", label: "Next", range: "70-85", bar: "bg-[var(--chart-2)]" },
  { key: "maybe", label: "Maybe", range: "50-69", bar: "bg-[var(--chart-3)]" },
  { key: "skip", label: "Skip", range: "< 50", bar: "bg-[var(--chart-4)]" },
];

/** Horizontal bar chart of job counts per score bucket. Compact Card wrapper. */
export function ScoreBucketChart({ buckets, className }: ScoreBucketChartProps) {
  const max = Math.max(buckets.applied, buckets.next, buckets.maybe, buckets.skip, 1);
  return (
    <Card className={cn("py-4 gap-2", className)}>
      <CardContent className="space-y-2.5">
        <CardTitle className="text-sm">Score distribution</CardTitle>
        <div className="space-y-1.5">
          {ROWS.map((row) => {
            const count = buckets[row.key];
            const pct = (count / max) * 100;
            return (
              <div key={row.key} className="grid grid-cols-[7rem_1fr_3rem] items-center gap-2">
                <div className="flex items-baseline justify-between text-xs">
                  <span className="font-medium">{row.label}</span>
                  <span className="text-muted-foreground tabular-nums">{row.range}</span>
                </div>
                <div className="h-2 w-full overflow-hidden rounded-full bg-muted">
                  <div
                    className={cn("h-full rounded-full transition-[width] duration-300", row.bar)}
                    style={{ width: `${pct}%` }}
                  />
                </div>
                <div className="text-right text-xs font-medium tabular-nums">{count}</div>
              </div>
            );
          })}
        </div>
      </CardContent>
    </Card>
  );
}
