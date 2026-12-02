"use client";

/**
 * TierRingHoverSummary — compact hover card around a `<TierRing>` in
 * the triage table.
 *
 * The triage list surfaces only the score ring plus a few axis numbers
 * per row; opening the drawer to read the "why" is three clicks too
 * many when scanning a page of 50 rows. This wrapper keeps the ring
 * purely visual but adds a ≤ 260 × 160 hover card (company, tier
 * pill, top-2 axes as mini bars, first-sentence reason) so the
 * operator can triage-at-a-glance without leaving the table.
 *
 * T-501 invariants:
 *   • The ring is still clickable; row-level onClick bubbles through
 *     the pointer-events-none bubble so the ScoreDrawer still opens.
 *   • Hover summary opens on hover, focus-within, AND touch long-press
 *     (400 ms) via the shared FastTooltip primitive.
 *   • No extra Radix or shadcn Tooltip — stays on the bespoke,
 *     low-latency CSS contract.
 *
 * Hit-area constraint: the hover card must open only when the cursor
 * is over the ring circle — not over the "TOP TIER" caption below it
 * and not over the bounding-box corners around the disc. We therefore
 * (1) render the caption as a sibling *outside* the FastTooltip host,
 * and (2) force the tooltip host to `rounded-full` so pointer hit
 * testing respects the disc shape. The child `<TierRing>` has its
 * internal label suppressed via `hideLabel` so nothing duplicates.
 */

import * as React from "react";

import { FastTooltip } from "@/components/ui/fast-tooltip";
import { cn } from "@/lib/utils";
import { useEntitlement } from "@/lib/entitlements";
import type { Job } from "@/lib/api";

import { tierForScore } from "./tier-ring";

/** Per-tier label + CSS var for the small pill rendered inside the
 *  hover card header. Mirrors `TIERS` in tier-ring.tsx so edits stay
 *  in lock-step with the ring colours. */
const TIER_BADGE: Record<
  ReturnType<typeof tierForScore>,
  { label: string; varName: string }
> = {
  applied: { label: "top tier", varName: "--tier-applied" },
  next:    { label: "next",     varName: "--tier-next"    },
  maybe:   { label: "maybe",    varName: "--tier-maybe"   },
  skip:    { label: "skip",     varName: "--tier-skip"    },
};

/** HTML-to-plain-text extractor for the first-sentence reason. We only
 *  run on short strings (the tooltip clips at 140 chars anyway) so a
 *  regex pass is enough — no need for a full DOM parse. */
function stripHtml(input: string): string {
  return input
    .replace(/<[^>]*>/g, "")
    .replace(/&nbsp;/g, " ")
    .replace(/&amp;/g, "&")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">")
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'")
    .replace(/\s+/g, " ")
    .trim();
}

/** First sentence of the reason, clipped at ``maxChars`` characters.
 *  A sentence is terminated by ``.``/``!``/``?`` followed by whitespace
 *  or end of string. If no terminator is found we just clip the whole
 *  thing. */
function firstSentence(raw: string, maxChars = 140): string {
  const plain = stripHtml(raw);
  if (!plain) return "";
  const match = plain.match(/^[^.!?]+[.!?](?=\s|$)/);
  const sentence = (match?.[0] ?? plain).trim();
  if (sentence.length <= maxChars) return sentence;
  return sentence.slice(0, maxChars - 1).trimEnd() + "…";
}

/** Pick the two highest-scoring axes between role_fit and stack_match
 *  (plus any future axis the triage table decides to rank against).
 *  Per ticket: "top-2 axes (role_fit + stack_match)". */
function topTwoAxes(row: Job): { key: "role_fit" | "stack_match"; value: number }[] {
  const candidates = [
    { key: "role_fit" as const,    value: row.role_fit    ?? 0 },
    { key: "stack_match" as const, value: row.stack_match ?? 0 },
  ];
  // Stable sort-desc so the bigger axis lands first; the ticket calls
  // out these two specifically, so we do not pull in ai_depth /
  // salary_potential / growth even if they're larger.
  candidates.sort((a, b) => b.value - a.value);
  return candidates;
}

const AXIS_LABELS: Record<"role_fit" | "stack_match", string> = {
  role_fit:    "Role",
  stack_match: "Stack",
};

interface TierRingHoverSummaryProps {
  /** Full row, so we can read score + axes + reasoning in one hop. */
  row: Job;
  /** The visible trigger — typically `<TierRing score={…} />`. */
  children: React.ReactNode;
  /** Optional override for the wrapper className. */
  className?: string;
}

export function TierRingHoverSummary({
  row,
  children,
  className,
}: TierRingHoverSummaryProps) {
  const reactId = React.useId();
  const tooltipId = `tier-ring-summary-${reactId.replace(/:/g, "")}`;

  // The ring itself already displays the numeric score; the badge
  // just surfaces the tier label colour-coded like the ring. Clamp for
  // safety before looking up the tier so out-of-range scores still
  // land in a valid bucket.
  const score = Math.max(0, Math.min(100, Math.round(row.match_score ?? 0)));
  const tier = tierForScore(score);
  const badge = TIER_BADGE[tier];
  // MT-51: nerd-only mini-bars; regular users get title + tier + reason
  // so the hover stays consumer-friendly.
  const showAxes = useEntitlement("nerd_pack");
  const axes = topTwoAxes(row);
  const reason = firstSentence(row.reasoning ?? "");
  const title = row.role_title || "Untitled role";
  const company = row.company_title || "";

  const body = (
    <div
      // The ticket caps the card at 260 × 160 so it reads in one
      // glance without hiding the row underneath. The 2-col grid only
      // kicks in from sm+ per ticket ("2-column grid at ≥sm; stacks at
      // <sm"); the axes section is the only thing that benefits from
      // two-col, the rest stacks vertically regardless.
      className="grid max-w-[260px] gap-2 text-[11px] leading-snug"
    >
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0">
          <div className="truncate font-medium text-foreground">{title}</div>
          {company ? (
            <div className="truncate font-mono text-[10px] uppercase tracking-[0.1em] text-muted-foreground">
              {company}
            </div>
          ) : null}
        </div>
        <span
          className="shrink-0 rounded-full border px-1.5 py-0.5 font-mono text-[9px] uppercase tracking-[0.1em]"
          style={{
            color: `var(${badge.varName})`,
            borderColor: `color-mix(in oklab, var(${badge.varName}) 60%, transparent)`,
            backgroundColor: `color-mix(in oklab, var(${badge.varName}) 12%, transparent)`,
          }}
        >
          {badge.label}
        </span>
      </div>
      {showAxes ? (
        <div className="grid grid-cols-1 gap-1 sm:grid-cols-2 sm:gap-x-3">
          {axes.map((axis) => (
            <AxisMiniBar
              key={axis.key}
              label={AXIS_LABELS[axis.key]}
              value={axis.value}
            />
          ))}
        </div>
      ) : null}
      {reason ? (
        <p className="text-[11px] leading-snug text-muted-foreground">
          {reason}
        </p>
      ) : null}
    </div>
  );

  // Force the ring child to suppress its internal label; we render the
  // caption below as a sibling outside the hover host so it cannot
  // trigger the tooltip and does not widen the anchor box. When the
  // child isn't a React element (defensive), pass it through.
  const ringChild = React.isValidElement(children)
    ? React.cloneElement(
        children as React.ReactElement<{ hideLabel?: boolean }>,
        { hideLabel: true },
      )
    : children;

  return (
    <div
      className={cn(
        "inline-flex flex-col items-center gap-1 leading-none",
        className,
      )}
    >
      <FastTooltip
        id={tooltipId}
        content={body}
        side="bottom"
        align="left"
        as="div"
        // `inline-flex` collapses the host to the ring's 48×48 box so
        // the bubble anchors to the ring's left edge (twMerge resolves
        // the `flex` → `inline-flex` conflict). `rounded-full` makes
        // pointer hit-testing respect the disc shape: the four corners
        // of the bounding box no longer open the card.
        className="inline-flex rounded-full"
        bubbleClassName="min-w-[220px]"
      >
        {ringChild}
      </FastTooltip>
      <span className="font-mono text-[10px] uppercase tracking-[0.12em] text-muted-foreground">
        {badge.label}
      </span>
    </div>
  );
}

function AxisMiniBar({ label, value }: { label: string; value: number }) {
  // Axes are 0-10 on the API surface; clamp for safety.
  const clamped = Math.max(0, Math.min(10, value));
  const pct = Math.round((clamped / 10) * 100);
  const tone =
    clamped >= 8.5 ? "var(--tier-applied)" :
    clamped >= 7   ? "var(--tier-next)"    :
    clamped >= 5   ? "var(--tier-maybe)"   :
                     "var(--tier-skip)";
  return (
    <div className="flex items-center gap-2">
      <span className="w-10 shrink-0 font-mono text-[9px] uppercase tracking-[0.1em] text-muted-foreground">
        {label}
      </span>
      <div className="relative h-1 min-w-0 flex-1 overflow-hidden rounded-full bg-muted">
        <div
          className="absolute inset-y-0 left-0 rounded-full"
          style={{ width: `${pct}%`, backgroundColor: tone }}
        />
      </div>
      <span className="w-6 shrink-0 text-end font-mono text-[10px] tabular-nums text-foreground">
        {clamped.toFixed(1)}
      </span>
    </div>
  );
}
