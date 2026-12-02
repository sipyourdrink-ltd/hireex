"use client";

/**
 * StatsPageClient — hosts the seven Recharts panels for the /stats
 * surface. One TanStack Query drives every chart; the window selector
 * rewrites the query key so switching tabs triggers a fresh fetch
 * (short staleTime shields the same DB from burst re-entries).
 *
 * Layout strategy:
 *
 *   ┌─────────────────────────────────────────────────────────────┐
 *   │ Score distribution        │ Funnel                          │
 *   ├───────────────────────────┼─────────────────────────────────┤
 *   │ Tier mix over time        │ Conversion trend                │
 *   ├───────────────────────────┴─────────────────────────────────┤
 *   │ Hour-of-day arrivals heatmap (full width)                   │
 *   ├─────────────────────────────────────────────────────────────┤
 *   │ Scoring-axis averages (five sub-charts inside one card)     │
 *   ├─────────────────────────────────────────────────────────────┤
 *   │ Cost over time (or "Not tracked yet" empty state)           │
 *   └─────────────────────────────────────────────────────────────┘
 */

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { AxisDistributions } from "@/components/stats/charts/axis-distributions";
import { ConversionTrend } from "@/components/stats/charts/conversion-trend";
import { CostTrend } from "@/components/stats/charts/cost-trend";
import { FunnelChart } from "@/components/stats/charts/funnel-chart";
import { HourHeatmap } from "@/components/stats/charts/hour-heatmap";
import { ScoreHistogram } from "@/components/stats/charts/score-histogram";
import { TierMixOverTime } from "@/components/stats/charts/tier-mix-over-time";
import { getStatsAggregate, type StatsWindow } from "@/lib/api";
import { cn } from "@/lib/utils";

const WINDOWS: { value: StatsWindow; label: string }[] = [
  { value: "today", label: "Today" },
  { value: "7d", label: "Last 7 days" },
  { value: "30d", label: "Last 30 days" },
  { value: "lifetime", label: "Lifetime" },
];

function formatRangeStrip(
  window: StatsWindow,
  from: string | null,
  to: string,
): string {
  const fmt = (iso: string) => {
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return iso;
    return d.toLocaleDateString(undefined, {
      month: "short",
      day: "numeric",
    });
  };
  if (!from) return `Lifetime · through ${fmt(to)}`;
  return `${fmt(from)} – ${fmt(to)} · ${window}`;
}

export function StatsPageClient() {
  const [window, setWindow] = useState<StatsWindow>("30d");

  const aggQuery = useQuery({
    queryKey: ["stats", "aggregate", window],
    queryFn: () => getStatsAggregate(window),
    staleTime: 30_000,
    refetchInterval: 60_000,
  });

  const data = aggQuery.data;
  const isLoading = aggQuery.isLoading;
  const dateRange = data
    ? formatRangeStrip(window, data.range_from, data.range_to)
    : undefined;

  return (
    <div className="flex flex-col gap-6">
      <header className="flex flex-wrap items-end justify-between gap-4">
        <div className="space-y-1">
          <h1 className="font-display text-3xl font-normal tracking-tight sm:text-4xl">
            Stats
          </h1>
          <p className="max-w-2xl text-sm text-muted-foreground">
            The pipeline&rsquo;s health in seven panels. Each chart asks
            one question; the annotation tells you the answer for the
            most-recent data point so you don&rsquo;t have to squint.
          </p>
        </div>
        {/* Global window selector — mirrors the per-chart selector so a
            single click reframes every panel the window applies to. */}
        <div
          role="tablist"
          aria-label="Stats window"
          className="flex flex-wrap gap-1 rounded-md border border-border bg-muted/40 p-1"
        >
          {WINDOWS.map((w) => (
            <button
              key={w.value}
              type="button"
              role="tab"
              aria-selected={w.value === window}
              onClick={() => setWindow(w.value)}
              className={cn(
                "rounded-sm px-3 py-1.5 text-sm transition-colors",
                w.value === window
                  ? "bg-background text-foreground shadow-sm"
                  : "text-muted-foreground hover:text-foreground",
              )}
            >
              {w.label}
            </button>
          ))}
        </div>
      </header>

      {aggQuery.isError && (
        <div
          role="alert"
          className="rounded-md border border-destructive/40 bg-destructive/10 p-4 text-sm text-destructive"
        >
          Couldn&rsquo;t load stats:{" "}
          {aggQuery.error instanceof Error
            ? aggQuery.error.message
            : "unknown error"}
          . It&rsquo;s still working. Try again in a minute.
        </div>
      )}

      {/* Row 1: histogram + funnel — the two "where is the data" charts. */}
      <div className="grid gap-4 lg:grid-cols-2">
        <ScoreHistogram
          data={data?.score_hist ?? []}
          window={window}
          onRangeChange={setWindow}
          dateRange={dateRange}
        />
        <FunnelChart
          data={data?.funnel ?? []}
          window={window}
          onRangeChange={setWindow}
          dateRange={dateRange}
        />
      </div>

      {/* Row 2: tier mix + conversion trend — the two "is the trend
          right" charts. Both are 30d anchored regardless of the window
          selector so the story stays consistent when the operator
          flips between today / 7d. */}
      <div className="grid gap-4 lg:grid-cols-2">
        <TierMixOverTime data={data?.tier_over_time ?? []} />
        <ConversionTrend data={data?.conversion_trend ?? []} />
      </div>

      {/* Row 3: hour heatmap — wide, dense, supports a cron decision. */}
      <HourHeatmap
        data={data?.hour_heatmap ?? []}
        window={window}
        onRangeChange={setWindow}
        dateRange={dateRange}
      />

      {/* Row 4: axis distributions — five strips inside one card. */}
      <AxisDistributions
        data={data?.axis_distributions ?? {}}
        window={window}
        onRangeChange={setWindow}
        dateRange={dateRange}
      />

      {/* Row 5: cost trend — rendered last because it's the optional
          telemetry. Empty state carries its own explanatory prose. */}
      <CostTrend data={data?.cost_trend ?? []} />

      {isLoading && !data && (
        <div
          role="status"
          className="pointer-events-none fixed bottom-4 right-4 rounded-md border border-border bg-popover px-3 py-2 text-sm text-muted-foreground shadow-md"
        >
          Loading stats…
        </div>
      )}
    </div>
  );
}
