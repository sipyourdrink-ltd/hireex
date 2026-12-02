"use client";

/**
 * Score distribution histogram — ten 10-wide bins across 0-100.
 *
 * Decision this chart supports: "is the scorer grading to spec, or is
 * every posting landing in the 40-60 band?" A bell curve centred on
 * 55-65 = healthy; left-skew = the scorer is dumping rows; right-skew =
 * the scorer is love-bombing. Annotation surfaces the current modal bin.
 */

import { Bar, BarChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";

import { StatsChartCard } from "@/components/stats/charts/stats-chart-card";
import type { ScoreBin, StatsWindow } from "@/lib/api";

interface ScoreHistogramProps {
  data: ScoreBin[];
  window: StatsWindow;
  onRangeChange: (window: StatsWindow) => void;
  dateRange?: string;
}

/** Resolve the modal bin for the annotation — "most rows land at 60-69". */
function computeAnnotation(data: ScoreBin[]): string | undefined {
  if (!data.length) return undefined;
  const total = data.reduce((s, b) => s + b.count, 0);
  if (total === 0) return undefined;
  const modal = data.reduce((best, cur) =>
    cur.count > best.count ? cur : best,
  );
  const share = Math.round((modal.count / total) * 100);
  return `Most rows land in the ${modal.bin} band (${share}% of ${total} scored).`;
}

export function ScoreHistogram({
  data,
  window,
  onRangeChange,
  dateRange,
}: ScoreHistogramProps) {
  const isEmpty = !data.some((b) => b.count > 0);
  return (
    <StatsChartCard
      title="Is the scorer grading to spec?"
      subtitle="Distribution of unified_score across 10-point bins. A healthy curve centres on 60-75."
      annotation={computeAnnotation(data)}
      dateRange={dateRange}
      window={window}
      onRangeChange={onRangeChange}
      isEmpty={isEmpty}
      empty="No scored rows in this window yet."
    >
      <ResponsiveContainer width="100%" height="100%">
        <BarChart
          data={data}
          margin={{ top: 4, right: 12, left: 0, bottom: 0 }}
        >
          <XAxis
            dataKey="bin"
            tick={{ fontSize: 10, fill: "var(--muted-foreground)" }}
            stroke="var(--border)"
          />
          <YAxis
            allowDecimals={false}
            tick={{ fontSize: 10, fill: "var(--muted-foreground)" }}
            stroke="var(--border)"
            width={32}
          />
          <Tooltip
            cursor={{ fill: "var(--accent)", opacity: 0.4 }}
            contentStyle={{
              background: "var(--popover)",
              border: "1px solid var(--border)",
              borderRadius: 6,
              fontSize: 12,
            }}
            labelStyle={{ color: "var(--foreground)" }}
          />
          <Bar dataKey="count" fill="var(--chart-1)" radius={[3, 3, 0, 0]} />
        </BarChart>
      </ResponsiveContainer>
    </StatsChartCard>
  );
}
