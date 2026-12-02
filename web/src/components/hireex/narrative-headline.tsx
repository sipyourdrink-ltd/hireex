"use client";

/**
 * NarrativeHeadline — the "today's story" block that replaces the old
 * 5-card StatsStrip at the top of the homepage.
 *
 * Rendered shape:
 *   Jobs worth your time today: 14  ↑ 3 vs yesterday
 *     ↳ You've scored 87 postings; 14 made the "worth a look" bar
 *       (score >= 70)
 *     ↳ Next: review the top 5 → [ Open first ]
 *
 * The numbers come from the ``headline`` block of
 * ``GET /stats/aggregate``; the "Open first" CTA deep-links into the
 * /jobs triage view filtered to ``min_score=70 AND user_action is null``
 * so the operator moves from observation to action in one click.
 *
 * BI storytelling arc: **movement → cause → next action**. Every line
 * does one thing.
 */

import Link from "next/link";
import { ArrowRight } from "lucide-react";

import type { StatsHeadline } from "@/lib/api";
import { cn } from "@/lib/utils";

/** Local shimmer-style skeleton bar. Keeps the component standalone —
 *  there is no shadcn Skeleton primitive in this tree yet; the app uses
 *  hand-rolled shimmer divs (see ``table-skeleton.tsx``). */
function SkelBar({ className }: { className?: string }) {
  return (
    <div
      aria-hidden
      className={cn("shimmer h-4 rounded bg-muted/60", className)}
    />
  );
}

export interface NarrativeHeadlineProps {
  /** The ``headline`` sub-object from /stats/aggregate. */
  headline: StatsHeadline | undefined;
  /** Whether the query is fetching for the first time (initial skeleton). */
  isLoading: boolean;
  /** Optional className on the outer block. */
  className?: string;
  /** Destination for the "Open first" CTA. Defaults to /?min_score=70. */
  ctaHref?: string;
}

const FMT = new Intl.NumberFormat(undefined, { maximumFractionDigits: 0 });

export function NarrativeHeadline({
  headline,
  isLoading,
  className,
  ctaHref = "/?min_score=70&action=none",
}: NarrativeHeadlineProps) {
  if (isLoading) {
    return (
      <section
        className={cn(
          "flex flex-col gap-3 rounded-lg border border-border bg-card p-5",
          className,
        )}
      >
        <SkelBar className="h-8 w-2/3" />
        <SkelBar className="h-4 w-5/6" />
        <SkelBar className="h-8 w-48" />
      </section>
    );
  }
  if (!headline) return null;

  const { worth_today, delta_vs_yesterday, scored_today, threshold } = headline;
  const deltaText =
    delta_vs_yesterday === 0
      ? "same as yesterday"
      : delta_vs_yesterday > 0
        ? `↑ ${FMT.format(delta_vs_yesterday)} vs yesterday`
        : `↓ ${FMT.format(Math.abs(delta_vs_yesterday))} vs yesterday`;
  const deltaTone =
    delta_vs_yesterday > 0
      ? "text-[color:var(--tier-applied)]"
      : delta_vs_yesterday < 0
        ? "text-destructive"
        : "text-muted-foreground";

  // Headline wording: "no worth-your-time rows today" is a separate
  // narrative (drives to "fix the threshold?"), not the same as "none
  // yet, pipeline idle" — but we can't distinguish without run-state.
  // Choose the kinder phrasing when the delta is 0 AND worth is 0.
  const showEmpty = worth_today === 0 && delta_vs_yesterday === 0;

  return (
    <section
      className={cn(
        "flex flex-col gap-3 rounded-lg border border-border bg-card p-5 sm:p-6",
        className,
      )}
      aria-labelledby="narrative-headline"
    >
      <div className="space-y-1">
        <p
          id="narrative-headline"
          className="flex flex-wrap items-baseline gap-x-3 gap-y-1 font-display text-2xl font-normal tracking-tight sm:text-3xl"
        >
          <span className="text-muted-foreground">
            Jobs worth your time today:
          </span>{" "}
          <span className="tabular-nums text-foreground">
            {FMT.format(worth_today)}
          </span>
          <span
            className={cn(
              "font-mono text-sm font-medium uppercase tracking-[0.1em]",
              deltaTone,
            )}
            aria-live="polite"
          >
            {deltaText}
          </span>
        </p>
        {showEmpty ? (
          <p className="text-sm text-muted-foreground">
            Nothing's crossed the {threshold}-point bar yet today. Start
            the pipeline or widen the score threshold to see more.
          </p>
        ) : (
          <p className="text-sm text-muted-foreground">
            You've scored <span className="tabular-nums text-foreground">{FMT.format(scored_today)}</span>{" "}
            postings; <span className="tabular-nums text-foreground">{FMT.format(worth_today)}</span>{" "}
            made the &ldquo;worth a look&rdquo; bar (score ≥ {threshold}).
          </p>
        )}
      </div>
      {!showEmpty && (
        <div className="flex flex-wrap items-center gap-3 pt-1">
          <span className="text-sm font-medium text-foreground">
            Next:
          </span>
          <span className="text-sm text-muted-foreground">
            review the top {Math.min(5, worth_today)} that crossed the bar.
          </span>
          <Link
            href={ctaHref}
            className="inline-flex items-center gap-1 rounded-md bg-foreground px-3 py-1.5 text-sm font-medium text-background transition-colors hover:bg-foreground/90"
            aria-label="Open the first worth-your-time posting"
          >
            Open first
            <ArrowRight className="size-3.5" aria-hidden />
          </Link>
        </div>
      )}
    </section>
  );
}
