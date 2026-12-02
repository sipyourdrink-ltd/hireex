"use client";

/**
 * Tier mix over time — 30-day stacked area of applied / next / maybe /
 * skip counts per day.
 *
 * Decision this chart supports: "is the mix getting better or worse?"
 * A widening applied + next band = the scorer (or the upstream sources)
 * are finding more worth-your-time rows; a ballooning skip band = you
 * are wasting LLM budget on noise. Annotation surfaces the last-day
 * mix in plain English.
 */

import {
  Area,
  AreaChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";

import { StatsChartCard } from "@/components/stats/charts/stats-chart-card";
import type { TierOverTimePoint } from "@/lib/api";

interface TierMixOverTimeProps {
  data: TierOverTimePoint[];
}

function shortDate(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return `${d.toLocaleString(undefined, { month: "short" })} ${d.getDate()}`;
}

function computeAnnotation(data: TierOverTimePoint[]): string | undefined {
  if (!data.length) return undefined;
  const last = data[data.length - 1];
  const total = last.applied + last.next + last.maybe + last.skip;
  if (total === 0) return `No scored rows on ${shortDate(last.date)}.`;
  const worth = last.applied + last.next;
  const share = Math.round((worth / total) * 100);
  return `${shortDate(last.date)}: ${worth} of ${total} rows (${share}%) crossed the worth-your-time bar.`;
}

export function TierMixOverTime({ data }: TierMixOverTimeProps) {
  const isEmpty = data.length === 0;
  const last = data.at(-1);
  const first = data[0];
  const dateRange =
    first && last
      ? `${shortDate(first.date)} – ${shortDate(last.date)} · ${data.length}d`
      : undefined;
  return (
    <StatsChartCard
      title="Is the mix getting better or worse?"
      subtitle="Applied, Next, Maybe and Skip stacked by day. Watch the top two bands — they're the only ones worth your time."
      annotation={computeAnnotation(data)}
      dateRange={dateRange}
      isEmpty={isEmpty}
      empty="Nothing scored in the last 30 days."
      height={260}
    >
      <ResponsiveContainer width="100%" height="100%">
        <AreaChart
          data={data}
          margin={{ top: 8, right: 12, left: 0, bottom: 0 }}
        >
          <XAxis
            dataKey="date"
            tickFormatter={shortDate}
            tick={{ fontSize: 10, fill: "var(--muted-foreground)" }}
            stroke="var(--border)"
            interval="preserveStartEnd"
            minTickGap={24}
          />
          <YAxis
            allowDecimals={false}
            tick={{ fontSize: 10, fill: "var(--muted-foreground)" }}
            stroke="var(--border)"
            width={32}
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
          />
          <Area
            type="monotone"
            dataKey="applied"
            stackId="tier"
            fill="var(--tier-applied)"
            stroke="var(--tier-applied)"
            fillOpacity={0.85}
            name="Applied"
          />
          <Area
            type="monotone"
            dataKey="next"
            stackId="tier"
            fill="var(--tier-next)"
            stroke="var(--tier-next)"
            fillOpacity={0.75}
            name="Next"
          />
          <Area
            type="monotone"
            dataKey="maybe"
            stackId="tier"
            fill="var(--tier-maybe)"
            stroke="var(--tier-maybe)"
            fillOpacity={0.6}
            name="Maybe"
          />
          <Area
            type="monotone"
            dataKey="skip"
            stackId="tier"
            fill="var(--tier-skip)"
            stroke="var(--tier-skip)"
            fillOpacity={0.45}
            name="Skip"
          />
        </AreaChart>
      </ResponsiveContainer>
    </StatsChartCard>
  );
}
