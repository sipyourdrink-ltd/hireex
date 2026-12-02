"use client";

/**
 * Scoring cost over time — daily USD line.
 *
 * Decision this chart supports: "am I burning budget on noise?" Flat
 * cost + rising scored rows = the dedup layer is earning its keep;
 * rising cost + flat scored rows = something is re-scoring
 * unnecessarily. When the backend telemetry hasn't landed (T-505), the
 * chart renders a dedicated empty state — part of the "don't break if
 * optional feature is missing" invariant.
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
import type { CostPoint } from "@/lib/api";

interface CostTrendProps {
  data: CostPoint[];
}

function shortDate(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return `${d.toLocaleString(undefined, { month: "short" })} ${d.getDate()}`;
}

function computeAnnotation(data: CostPoint[]): string | undefined {
  if (!data.length) return undefined;
  const total = data.reduce((s, c) => s + c.usd, 0);
  const last = data.at(-1);
  if (!last) return undefined;
  return `${shortDate(last.date)}: $${last.usd.toFixed(2)} today · $${total.toFixed(2)} across this window.`;
}

export function CostTrend({ data }: CostTrendProps) {
  const isEmpty = data.length === 0;
  const last = data.at(-1);
  const first = data[0];
  const dateRange =
    first && last
      ? `${shortDate(first.date)} – ${shortDate(last.date)} · ${data.length}d`
      : undefined;
  return (
    <StatsChartCard
      title="Am I burning budget on noise?"
      subtitle="Daily scoring cost in USD. Flat cost + rising scored rows = the dedup layer is earning its keep."
      annotation={computeAnnotation(data)}
      dateRange={dateRange}
      isEmpty={isEmpty}
      empty={
        <div className="space-y-1">
          <p className="font-medium text-foreground">Coming soon.</p>
          <p className="text-xs text-muted-foreground">
            We&rsquo;ll show this once your first scoring run finishes.
          </p>
        </div>
      }
      height={220}
    >
      <ResponsiveContainer width="100%" height="100%">
        <LineChart
          data={data}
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
            tickFormatter={(v: number) => `$${v.toFixed(2)}`}
            tick={{ fontSize: 10, fill: "var(--muted-foreground)" }}
            stroke="var(--border)"
            width={56}
          />
          <Tooltip
            cursor={{ stroke: "var(--foreground)", strokeOpacity: 0.25 }}
            contentStyle={{
              background: "var(--popover)",
              border: "1px solid var(--border)",
              borderRadius: 6,
              fontSize: 12,
            }}
            labelFormatter={(v: string) => shortDate(v)}
            formatter={(v: number) => [`$${v.toFixed(2)}`, "cost"]}
          />
          <Line
            type="monotone"
            dataKey="usd"
            stroke="var(--chart-4)"
            strokeWidth={2}
            dot={{ r: 2, fill: "var(--chart-4)" }}
            activeDot={{ r: 4 }}
            name="USD"
          />
        </LineChart>
      </ResponsiveContainer>
    </StatsChartCard>
  );
}
