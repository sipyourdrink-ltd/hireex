"use client";

/**
 * Hiring funnel — horizontal bar chart of Fetched → ... → Offer with the
 * conversion % between adjacent steps.
 *
 * Decision this chart supports: "where is the bleed?" Huge drop from
 * Scored to Inbox means the 70-threshold is rejecting otherwise-good
 * rows; huge drop from Inbox to Applied means the operator is sitting
 * on the queue; huge drop Applied → Interview means the CV / company
 * signal isn't landing.
 *
 * Built with <ResponsiveContainer> + <BarChart layout="vertical">
 * rather than Recharts' ``<Funnel>`` because the ticket wants step
 * conversions next to the bar, which is simpler to render as a custom
 * label on a vertical BarChart than to shoe-horn into the Funnel shape
 * component.
 */

import {
  Bar,
  BarChart,
  LabelList,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";

import { StatsChartCard } from "@/components/stats/charts/stats-chart-card";
import type { FunnelStep, StatsWindow } from "@/lib/api";

interface FunnelChartProps {
  data: FunnelStep[];
  window: StatsWindow;
  onRangeChange: (window: StatsWindow) => void;
  dateRange?: string;
}

type DecoratedStep = FunnelStep & {
  /** "conv from previous step" % — null on the first row. */
  conversion: number | null;
  /** Precomputed label for right-edge display: "820  100%" / "42  85%". */
  label: string;
};

function decorate(data: FunnelStep[]): DecoratedStep[] {
  let prev: number | null = null;
  return data.map((s) => {
    const conversion =
      prev === null || prev === 0 ? null : s.count / prev;
    prev = s.count;
    const pct =
      conversion === null ? "" : `  ${Math.round(conversion * 100)}%`;
    return {
      ...s,
      conversion,
      label: `${s.count.toLocaleString()}${pct}`,
    };
  });
}

function computeAnnotation(steps: DecoratedStep[]): string | undefined {
  if (!steps.length) return undefined;
  const scored = steps.find((s) => s.step === "Scored")?.count ?? 0;
  const applied = steps.find((s) => s.step === "Applied")?.count ?? 0;
  if (scored === 0) return "Nothing scored in this window yet.";
  const pct = Math.round((applied / scored) * 100);
  return `${applied} of ${scored} scored rows became applications (${pct}% overall conversion).`;
}

export function FunnelChart({
  data,
  window,
  onRangeChange,
  dateRange,
}: FunnelChartProps) {
  const decorated = decorate(data);
  const isEmpty = decorated.every((d) => d.count === 0);
  return (
    <StatsChartCard
      title="Where is the bleed?"
      subtitle="From the moment a posting is fetched to when you take an offer. Drops = attrition."
      annotation={computeAnnotation(decorated)}
      dateRange={dateRange}
      window={window}
      onRangeChange={onRangeChange}
      isEmpty={isEmpty}
      empty="No activity in this window yet."
      height={300}
    >
      <ResponsiveContainer width="100%" height="100%">
        <BarChart
          layout="vertical"
          data={decorated}
          margin={{ top: 4, right: 96, left: 16, bottom: 0 }}
        >
          <XAxis
            type="number"
            tick={{ fontSize: 10, fill: "var(--muted-foreground)" }}
            stroke="var(--border)"
          />
          <YAxis
            dataKey="step"
            type="category"
            tick={{ fontSize: 11, fill: "var(--foreground)" }}
            stroke="var(--border)"
            width={84}
          />
          <Tooltip
            cursor={{ fill: "var(--accent)", opacity: 0.4 }}
            contentStyle={{
              background: "var(--popover)",
              border: "1px solid var(--border)",
              borderRadius: 6,
              fontSize: 12,
            }}
            formatter={(value: number, _name, entry) => {
              const conv = (entry?.payload as DecoratedStep | undefined)
                ?.conversion;
              if (conv == null) return [value.toLocaleString(), "count"];
              return [
                `${value.toLocaleString()} (${Math.round(conv * 100)}%)`,
                "count",
              ];
            }}
          />
          <Bar
            dataKey="count"
            fill="var(--chart-2)"
            radius={[0, 3, 3, 0]}
            background={{ fill: "var(--muted)", opacity: 0.3 }}
          >
            <LabelList
              dataKey="label"
              position="right"
              style={{
                fill: "var(--foreground)",
                fontSize: 11,
                fontFamily: "var(--font-mono, monospace)",
              }}
            />
          </Bar>
        </BarChart>
      </ResponsiveContainer>
    </StatsChartCard>
  );
}
