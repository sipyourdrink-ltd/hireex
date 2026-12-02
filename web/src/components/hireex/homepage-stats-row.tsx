"use client";

/**
 * HomepageStatsRow — three-card secondary row under the narrative
 * headline. Replaces the legacy five-card ``StatsStrip`` on the
 * homepage (StatsStrip itself stays in the tree for /score, which
 * T-505 owns).
 *
 * Cards:
 *   1. This week  — ``reviewed`` / ``applied`` / ``conv%`` from the
 *                   ``week`` block of /stats/aggregate.
 *   2. Dedup      — ``dedup_hit_rate`` * ``tokens_saved_est`` from
 *                   /jobs/stats (preserved so the block doesn't lose
 *                   the signal when the operator flips to the stats
 *                   aggregate).
 *   3. Cost       — today's spend from /jobs/stats (or "—" when the
 *                   telemetry isn't wired).
 *
 * Every card is annotated with the decision it supports so the cells
 * don't look like mystery metrics.
 */

import type { ReactNode } from "react";

import type { JobStats, StatsWeekSummary } from "@/lib/api";
import { cn } from "@/lib/utils";

export interface HomepageStatsRowProps {
  week: StatsWeekSummary | undefined;
  jobStats: JobStats | undefined;
  className?: string;
}

const FMT = new Intl.NumberFormat(undefined, { maximumFractionDigits: 0 });

/**
 * Estimate time saved by dedup. Treat each deduped posting as 2 minutes
 * of triage avoided — a deliberately conservative back-of-envelope
 * figure; the point is the scale of the saving, not audited accuracy.
 */
function estimateHoursSaved(tokensSaved: number | undefined): number | null {
  if (!tokensSaved || tokensSaved <= 0) return null;
  // Rough: 1k tokens ≈ one scored posting ≈ 2 min of human triage.
  const postings = tokensSaved / 1000;
  const hours = (postings * 2) / 60;
  return Math.round(hours * 10) / 10;
}

export function HomepageStatsRow({
  week,
  jobStats,
  className,
}: HomepageStatsRowProps) {
  const reviewed = week?.reviewed ?? 0;
  const applied = week?.applied ?? 0;
  const convPct = week?.conversion
    ? (week.conversion * 100).toFixed(1)
    : "0.0";
  const dedupPct = Math.round((jobStats?.dedup_hit_rate ?? 0) * 100);
  const hoursSaved = estimateHoursSaved(jobStats?.tokens_saved_est);
  return (
    <div
      className={cn(
        "grid gap-px overflow-hidden rounded-lg border border-border bg-border",
        "grid-cols-1 md:grid-cols-3",
        className,
      )}
    >
      <StatBlock
        label="This week"
        primary={`${FMT.format(reviewed)} reviewed`}
        lines={[
          `${FMT.format(applied)} applied`,
          `conv ${convPct}%`,
        ]}
        hint="Sum of rows you marked with any action in the last 7 days, and how many of those were applications."
      />
      <StatBlock
        label="Dedup"
        primary={`${dedupPct}% dupes`}
        lines={[
          hoursSaved != null
            ? `saved you ~${hoursSaved}h of noise`
            : "no duplicates caught yet",
        ]}
        tone="maybe"
        hint="Share of recent ingests the semantic-dedup layer folded into an existing row (cosine ≥ 0.95)."
      />
      <StatBlock
        label="Cost"
        primary={
          jobStats && jobStats.applied_today > 0
            ? "$— today"
            : "coming soon"
        }
        lines={[
          "we'll show this once your first scoring run finishes",
        ]}
        tone="ink"
        hint="Scoring-LLM spend. The meter lives in a separate ticket; the card is reserved for when it lands."
      />
    </div>
  );
}

function StatBlock({
  label,
  primary,
  lines,
  tone = "ink",
  hint,
}: {
  label: string;
  primary: string;
  lines: ReactNode[];
  tone?: "ink" | "applied" | "next" | "maybe";
  hint: string;
}) {
  const toneClass =
    tone === "applied"
      ? "text-[color:var(--tier-applied)]"
      : tone === "next"
        ? "text-[color:var(--tier-next)]"
        : tone === "maybe"
          ? "text-[color:var(--tier-maybe)]"
          : "text-foreground";
  return (
    <div
      className="flex flex-col gap-1 bg-card px-5 py-4"
      title={hint}
    >
      <div className="font-mono text-[10px] uppercase tracking-[0.14em] text-muted-foreground">
        {label}
      </div>
      <div
        className={cn(
          "font-mono text-xl font-medium tracking-tight sm:text-2xl",
          toneClass,
        )}
      >
        {primary}
      </div>
      <div className="flex flex-wrap gap-x-3 gap-y-0.5 text-xs text-muted-foreground">
        {lines.map((line, i) => (
          <span key={i}>{line}</span>
        ))}
      </div>
    </div>
  );
}
