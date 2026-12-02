/* At-a-glance counter strip above the LogViewer.
 *
 * Two render modes picked via feature detection:
 *
 *  - Metrics mode (T-505): driven by `/procs/{name}/metrics`. Session-
 *    scope counters + a second "operational" row (tokens/sec, retries,
 *    errors, avg latency). When the proc is idle but counters are non-
 *    zero, the sub-line renders "Last session" instead of "awaiting".
 *
 *  - Legacy mode: regex-parsed cycle summaries from the SSE log stream.
 *    Kept so `/ingest` (and any other unmigrated proc) still renders.
 */
"use client";

import * as React from "react";

import { StatCard } from "@/components/stats/stat-card";
import type { CycleCounts, LogStats } from "@/hooks/use-log-stats";
import type { ProcMetrics } from "@/lib/api";

interface LegacyStripProps {
  mode?: "legacy";
  stats: LogStats;
  className?: string;
}

interface MetricsStripProps {
  mode: "metrics";
  metrics: ProcMetrics;
  /** True when the proc is currently running; toggles "Last session" label. */
  running: boolean;
  className?: string;
}

type StatStripProps = LegacyStripProps | MetricsStripProps;

interface CardDef {
  label: string;
  value: number;
  key: keyof CycleCounts | "cycles";
  accent?: string;
}

function lastCycleDelta(
  last: CycleCounts | null,
  prev: CycleCounts | null,
  key: keyof CycleCounts,
): number | null {
  if (!last) return null;
  return last[key] - (prev ? prev[key] : 0);
}

function formatDeltaLine(
  stats: LogStats,
  key: keyof CycleCounts | "cycles",
): string {
  if (key === "cycles") {
    return stats.lastCycleAt ? `last at ${stats.lastCycleAt}` : "no cycles yet";
  }
  if (!stats.last) return "awaiting first cycle";
  const d = lastCycleDelta(stats.last, stats.prev, key);
  const n = stats.last[key];
  if (d === null) return `last cycle ${n}`;
  const sign = d > 0 ? "+" : "";
  return `last cycle ${n} (${sign}${d})`;
}

function formatMetricsSub(
  metrics: ProcMetrics,
  running: boolean,
  key: keyof ProcMetrics["counters"],
): string {
  // Session-scope: cards always reflect the current-or-last session.
  // When the proc is idle but counters are non-zero, the strip already
  // shows the final values — hint it with a "Last session" sub-line
  // so operators don't mistake it for the live total.
  const hasData = metrics.started_at != null || anyCounterSet(metrics);
  if (!hasData) return "awaiting first cycle";
  if (!running && hasData) return "Last session";
  // Live session: echo the label so the strip reads as a snapshot, not
  // a delta. We intentionally avoid per-tick deltas here — the operator
  // wants totals since proc start, which is what the hash stores.
  return `session total · ${key}`;
}

function anyCounterSet(metrics: ProcMetrics): boolean {
  const c = metrics.counters;
  return (
    c.fetched > 0 ||
    c.scored > 0 ||
    c.duplicates > 0 ||
    c.off_topic > 0 ||
    c.failed > 0 ||
    c.cycles > 0
  );
}

/** Compact one-decimal formatter for tokens/sec; integers stay integer. */
function formatRate(n: number): string {
  if (n === 0) return "0";
  if (n >= 100) return n.toFixed(0);
  return n.toFixed(1);
}

function formatLatency(ms: number): string {
  if (ms === 0) return "0 ms";
  if (ms < 1000) return `${ms} ms`;
  return `${(ms / 1000).toFixed(ms < 10_000 ? 2 : 1)} s`;
}

export function StatStrip(props: StatStripProps) {
  if (props.mode === "metrics") {
    return <MetricsStrip {...props} />;
  }
  return <LegacyStrip stats={props.stats} className={props.className} />;
}

function LegacyStrip({
  stats,
  className,
}: {
  stats: LogStats;
  className?: string;
}) {
  const cards: CardDef[] = [
    { label: "Fetched", value: stats.totalFetched, key: "fetched" },
    {
      label: "Scored",
      value: stats.totalSaved,
      key: "saved",
      accent: "text-emerald-600 dark:text-emerald-400",
    },
    {
      label: "Duplicates",
      value: stats.totalDup,
      key: "dup",
      accent: "text-violet-600 dark:text-violet-400",
    },
    { label: "Off-topic", value: stats.totalOffTopic, key: "offTopic" },
    {
      label: "Failed",
      value: stats.totalFailed,
      key: "failed",
      accent:
        stats.totalFailed > 0 ? "text-rose-600 dark:text-rose-400" : undefined,
    },
    { label: "Cycles", value: stats.cycles, key: "cycles" },
  ];

  return (
    <div
      className={[
        "flex flex-wrap gap-3 md:grid md:grid-cols-3 lg:grid-cols-6",
        className,
      ]
        .filter(Boolean)
        .join(" ")}
    >
      {cards.map((c) => (
        <StatCardWithSub
          key={c.label}
          label={c.label}
          value={c.value}
          accent={c.accent}
          sub={formatDeltaLine(stats, c.key)}
        />
      ))}
    </div>
  );
}

function MetricsStrip({
  metrics,
  running,
  className,
}: {
  metrics: ProcMetrics;
  running: boolean;
  className?: string;
}) {
  const c = metrics.counters;
  const op = metrics.operational;
  const mutedSub = !running && !anyCounterSet(metrics);

  const counterCards: {
    label: string;
    value: number;
    key: keyof ProcMetrics["counters"];
    accent?: string;
  }[] = [
    { label: "Fetched", value: c.fetched, key: "fetched" },
    {
      label: "Scored",
      value: c.scored,
      key: "scored",
      accent: "text-emerald-600 dark:text-emerald-400",
    },
    {
      label: "Duplicates",
      value: c.duplicates,
      key: "duplicates",
      accent: "text-violet-600 dark:text-violet-400",
    },
    { label: "Off-topic", value: c.off_topic, key: "off_topic" },
    {
      label: "Failed",
      value: c.failed,
      key: "failed",
      accent: c.failed > 0 ? "text-rose-600 dark:text-rose-400" : undefined,
    },
    { label: "Cycles", value: c.cycles, key: "cycles" },
  ];

  return (
    <div
      className={[
        "flex flex-col gap-3",
        className,
      ]
        .filter(Boolean)
        .join(" ")}
    >
      {/* Legacy-shape row: six counter cards. Order matches the pre-
          T-505 strip so the page doesn't visually shift for operators
          used to the old layout. */}
      <div className="flex flex-wrap gap-3 md:grid md:grid-cols-3 lg:grid-cols-6">
        {counterCards.map((card) => (
          <StatCardWithSub
            key={card.label}
            label={card.label}
            value={card.value}
            accent={card.accent}
            sub={formatMetricsSub(metrics, running, card.key)}
            muted={mutedSub}
          />
        ))}
      </div>
      {/* Operational row: session-scope "what is it doing right now".
          Five cards stay on one row on lg (2 cols on md, flex-wrap on
          narrow viewports). */}
      <div className="flex flex-wrap gap-3 md:grid md:grid-cols-3 lg:grid-cols-5">
        <StatCardWithSub
          label="Tokens (session)"
          value={op.tokens_total}
          sub={running ? "since start" : "Last session"}
          muted={mutedSub}
        />
        <StatCardWithSub
          label="Tokens/sec (60s)"
          value={formatRate(op.tokens_per_sec_60s)}
          sub={running ? "rolling 60s" : "Last session"}
          muted={mutedSub}
        />
        <StatCardWithSub
          label="Retries"
          value={op.retries}
          accent={
            op.retries > 0 ? "text-amber-600 dark:text-amber-400" : undefined
          }
          sub={running ? "session total" : "Last session"}
          muted={mutedSub}
        />
        <StatCardWithSub
          label="Errors"
          value={op.errors}
          accent={
            op.errors > 0 ? "text-rose-600 dark:text-rose-400" : undefined
          }
          sub={running ? "session total" : "Last session"}
          muted={mutedSub}
        />
        <StatCardWithSub
          label="Avg latency"
          value={formatLatency(op.avg_row_latency_ms_60s)}
          sub={running ? "rolling avg" : "Last session"}
          muted={mutedSub}
        />
      </div>
    </div>
  );
}

/** Thin wrapper that renders a sub-line below the StatCard. We reuse
 *  StatCard for the big number; the sub-line is our own because the
 *  stock delta says "from yesterday" which isn't what we want here. */
function StatCardWithSub({
  label,
  value,
  accent,
  sub,
  muted,
}: {
  label: string;
  value: number | string;
  accent?: string;
  sub: string;
  muted?: boolean;
}) {
  return (
    <div className="flex min-w-[140px] flex-col">
      <StatCard label={label} value={value} accent={accent} />
      <div
        className={[
          "mt-1 px-4 text-[11px] tabular-nums",
          muted ? "text-muted-foreground/70" : "text-muted-foreground",
        ].join(" ")}
      >
        {sub}
      </div>
    </div>
  );
}
