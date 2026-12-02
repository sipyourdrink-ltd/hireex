"use client";

/**
 * Scoring-axis averages — five compact distribution strips, one per axis
 * (role_fit, stack_match, ai_depth, salary_potential, growth).
 *
 * Decision this chart supports: "is any axis collapsing the unified
 * score?" A flat distribution around 5/10 = that axis isn't pulling
 * weight; a bimodal distribution = the scorer is disagreeing with
 * itself between adjacent batches.
 */

import { Bar, BarChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";

import { StatsChartCard } from "@/components/stats/charts/stats-chart-card";
import type { AxisDistributionBin, StatsWindow } from "@/lib/api";

interface AxisDistributionsProps {
  data: Record<string, AxisDistributionBin[]>;
  window: StatsWindow;
  onRangeChange: (window: StatsWindow) => void;
  dateRange?: string;
}

const AXIS_LABELS: Record<string, string> = {
  role_fit: "Role fit",
  stack_match: "Stack match",
  ai_depth: "AI depth",
  salary_potential: "Salary",
  growth: "Growth",
};

const AXIS_ORDER = [
  "role_fit",
  "stack_match",
  "ai_depth",
  "salary_potential",
  "growth",
];

/** Densify an axis to [0..10] so the strip is always 11 bars wide. */
function densify(bins: AxisDistributionBin[]): AxisDistributionBin[] {
  const by = new Map(bins.map((b) => [b.bucket, b.count]));
  return Array.from({ length: 11 }, (_, bucket) => ({
    bucket,
    count: by.get(bucket) ?? 0,
  }));
}

/** Compute a mean for the annotation — sum(bucket * count) / sum(count). */
function axisMean(bins: AxisDistributionBin[]): number | null {
  const total = bins.reduce((s, b) => s + b.count, 0);
  if (total === 0) return null;
  const weighted = bins.reduce((s, b) => s + b.bucket * b.count, 0);
  return Math.round((weighted / total) * 10) / 10;
}

function computeAnnotation(
  data: Record<string, AxisDistributionBin[]>,
): string | undefined {
  const means = AXIS_ORDER.map((axis) => ({
    axis,
    mean: axisMean(data[axis] ?? []),
  })).filter((m): m is { axis: string; mean: number } => m.mean != null);
  if (means.length === 0) return undefined;
  const weakest = means.reduce((w, cur) => (cur.mean < w.mean ? cur : w));
  return `Weakest axis: ${AXIS_LABELS[weakest.axis]} (mean ${weakest.mean}/10). That's the one dragging unified_score down the most.`;
}

export function AxisDistributions({
  data,
  window,
  onRangeChange,
  dateRange,
}: AxisDistributionsProps) {
  const isEmpty = AXIS_ORDER.every(
    (axis) => (data[axis] ?? []).every((b) => b.count === 0),
  );
  return (
    <StatsChartCard
      title="Which axis is collapsing the score?"
      subtitle="Per-axis {0..10} distributions. A rightward-leaning bar chart = the axis is pulling its weight."
      annotation={computeAnnotation(data)}
      dateRange={dateRange}
      window={window}
      onRangeChange={onRangeChange}
      isEmpty={isEmpty}
      empty="No scored rows in this window yet."
      height={300}
    >
      <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-5">
        {AXIS_ORDER.map((axis) => {
          const bins = densify(data[axis] ?? []);
          const mean = axisMean(bins);
          return (
            <div
              key={axis}
              className="flex min-h-0 flex-col gap-1 rounded-md border border-border/60 bg-muted/20 p-2"
            >
              <div className="flex items-baseline justify-between font-mono text-[10px] uppercase tracking-[0.08em]">
                <span className="text-muted-foreground">
                  {AXIS_LABELS[axis]}
                </span>
                <span className="tabular-nums text-foreground">
                  {mean == null ? "—" : `μ ${mean}`}
                </span>
              </div>
              <div className="h-32 flex-1">
                <ResponsiveContainer width="100%" height="100%">
                  <BarChart
                    data={bins}
                    margin={{ top: 4, right: 2, left: 0, bottom: 0 }}
                  >
                    <XAxis
                      dataKey="bucket"
                      tick={{ fontSize: 9, fill: "var(--muted-foreground)" }}
                      stroke="var(--border)"
                      interval={1}
                    />
                    <YAxis hide />
                    <Tooltip
                      cursor={{ fill: "var(--accent)", opacity: 0.4 }}
                      contentStyle={{
                        background: "var(--popover)",
                        border: "1px solid var(--border)",
                        borderRadius: 6,
                        fontSize: 11,
                      }}
                      formatter={(v: number) => [v, "rows"]}
                      labelFormatter={(b: number) => `bucket ${b}`}
                    />
                    <Bar
                      dataKey="count"
                      fill="var(--chart-3)"
                      radius={[2, 2, 0, 0]}
                    />
                  </BarChart>
                </ResponsiveContainer>
              </div>
            </div>
          );
        })}
      </div>
    </StatsChartCard>
  );
}
