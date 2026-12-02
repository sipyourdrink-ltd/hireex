"use client";

/**
 * Applied-to-scored conversion trend — single-series line over 30 days.
 *
 * Decision this chart supports: "am I getting better at picking?" Rising
 * line = the rows that land in the inbox are increasingly the ones the
 * operator applies to. Flat line = either the threshold or the scoring
 * weights need a rethink. Empty days are dropped on the backend side
 * (NULL conversion); the line segment spans the gap rather than reading
 * as zero so the operator doesn't over-read a missing-data day.
 */

import {
  CartesianGrid,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";

import { StatsChartCard } from "@/components/stats/charts/stats-chart-card";
import type { ConversionPoint } from "@/lib/api";

interface ConversionTrendProps {
  data: ConversionPoint[];
}

function shortDate(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return `${d.toLocaleString(undefined, { month: "short" })} ${d.getDate()}`;
}

function computeAnnotation(data: ConversionPoint[]): string | undefined {
  const withValue = data.filter((d) => d.conversion != null);
  if (withValue.length === 0) {
    return "Not enough activity yet — conversion needs at least one scored + one applied day.";
  }
  const last = withValue.at(-1);
  if (!last || last.conversion == null) return undefined;
  const pct = (last.conversion * 100).toFixed(1);
  return `${shortDate(last.date)}: ${last.applied} of ${last.scored} scored rows applied (${pct}%).`;
}

export function ConversionTrend({ data }: ConversionTrendProps) {
  const isEmpty = !data.some((d) => d.conversion != null);
  const last = data.at(-1);
  const first = data[0];
  const dateRange =
    first && last
      ? `${shortDate(first.date)} – ${shortDate(last.date)} · ${data.length}d`
      : undefined;
  // Recharts can't skip NULLs mid-line unless we convert to undefined.
  const prepared = data.map((d) => ({
    ...d,
    conversion_pct:
      d.conversion == null ? null : Math.round(d.conversion * 1000) / 10,
  }));
  return (
    <StatsChartCard
      title="Am I getting better at picking?"
      subtitle="Applied ÷ scored, per day. A rising curve means inbox rows increasingly convert to applications."
      annotation={computeAnnotation(data)}
      dateRange={dateRange}
      isEmpty={isEmpty}
      empty="Conversion unlocks once you mark rows Applied in this window."
      height={220}
    >
      <ResponsiveContainer width="100%" height="100%">
        <LineChart
          data={prepared}
          margin={{ top: 8, right: 12, left: 0, bottom: 0 }}
        >
          <CartesianGrid
            stroke="var(--border)"
            strokeDasharray="3 3"
            vertical={false}
          />
          <XAxis
            dataKey="date"
            tickFormatter={shortDate}
            tick={{ fontSize: 10, fill: "var(--muted-foreground)" }}
            stroke="var(--border)"
            interval="preserveStartEnd"
            minTickGap={24}
          />
          <YAxis
            tickFormatter={(v: number) => `${v}%`}
            tick={{ fontSize: 10, fill: "var(--muted-foreground)" }}
            stroke="var(--border)"
            width={40}
            domain={[0, (dataMax: number) => Math.max(20, Math.ceil(dataMax))]}
          />
          <Tooltip
            cursor={{ stroke: "var(--foreground)", strokeOpacity: 0.25 }}
            contentStyle={{
              background: "var(--popover)",
              border: "1px solid var(--border)",
              borderRadius: 6,
              fontSize: 12,
            }}
            labelFormatter={(v) => shortDate(String(v))}
            formatter={(value) => {
              if (value == null) return ["—", "conversion"];
              const num =
                typeof value === "number" ? value : Number(value);
              return [`${num}%`, "conversion"];
            }}
          />
          <Line
            type="monotone"
            dataKey="conversion_pct"
            stroke="var(--chart-2)"
            strokeWidth={2}
            dot={{ r: 2, fill: "var(--chart-2)" }}
            activeDot={{ r: 4 }}
            connectNulls={false}
            name="Conversion"
          />
        </LineChart>
      </ResponsiveContainer>
    </StatsChartCard>
  );
}
