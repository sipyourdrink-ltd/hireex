"use client";

/**
 * StatsStrip — five-KPI rail on the dashboard, under the "good morning"
 * greeting.
 *
 * Each Stat carries a ``hint`` string that documents what the number
 * actually means. The cell surfaces it as a native ``title=`` tooltip on
 * the whole cell plus a discreet ``?`` glyph next to the label so the
 * operator sees an affordance — mystery figures like "−441" next to
 * "scored today" or "≥70" as a unit need an explanation within reach.
 *
 * The strip is purely presentational; wire it to TanStack Query at the
 * call-site (see _components/build-stats.ts for the JobStats mapping).
 */

import { HelpCircle } from "lucide-react";

import { FastTooltipBubble } from "@/components/ui/fast-tooltip";
import { cn } from "@/lib/utils";

// Tooltip primitive moved to `@/components/ui/fast-tooltip`. Each
// ``StatCell`` is already a ``group`` host (the whole cell is the
// tooltip trigger, not just the ? glyph), so we import the bubble-only
// ``FastTooltipBubble`` slot and keep the existing CSS contract —
// `group-hover` / `group-focus-within`, 100 ms opacity transition,
// `role="tooltip"` + `aria-describedby` wired on the cell.

export interface Stat {
  id: string;
  label: string;
  /** pre-formatted string so the parent controls $ / % / thousands separators */
  value: string;
  /** optional delta — render as +12 / −3 */
  delta?: number;
  /** optional unit suffix rendered in muted ink: "jobs", "%", "$" */
  unit?: string;
  /** olive / terracotta / mustard / ink — default ink */
  tone?: "ink" | "applied" | "next" | "maybe";
  /** one-sentence explanation surfaced on hover as a tooltip. Rendered
   *  on both the label's help glyph and the delta chip. */
  hint?: string;
  /** optional dedicated tooltip for the delta chip (e.g. what the
   *  Δ compares against). Falls back to ``hint`` when omitted. */
  deltaHint?: string;
  /** optional tooltip for the unit suffix (e.g. "≥70" -> "score threshold"). */
  unitHint?: string;
}

export interface StatsStripProps {
  stats: Stat[];
  className?: string;
}

export function StatsStrip({ stats, className }: StatsStripProps) {
  return (
    <div
      className={cn(
        "grid gap-px overflow-hidden rounded-lg border border-border bg-border",
        // 2 cols on phones, 3 from md (tablets ~768px), 5 from lg (desktops).
        "grid-cols-2 md:grid-cols-3 lg:grid-cols-5",
        className,
      )}
    >
      {stats.map((s) => (
        <StatCell key={s.id} {...s} />
      ))}
    </div>
  );
}

function StatCell({
  label,
  value,
  delta,
  unit,
  tone = "ink",
  hint,
  deltaHint,
  unitHint,
}: Stat) {
  const toneColor =
    tone === "applied" ? "text-[color:var(--tier-applied)]" :
    tone === "next"    ? "text-[color:var(--tier-next)]"    :
    tone === "maybe"   ? "text-[color:var(--tier-maybe)]"   :
                         "text-foreground";

  const tipId = `stat-tip-${label.replace(/\s+/g, "-").toLowerCase()}`;
  return (
    <div
      // MT-968: this cell hosts a ``FastTooltipBubble`` whose CSS now keys
      // off the named ``group/fasttooltip`` scope (see fast-tooltip.tsx).
      // Promote this wrapper to the same named group so cell-hover keeps
      // revealing the bubble. The HelpCircle's ``group-hover:`` class is
      // also rewritten to the named scope so the icon brightens on the
      // SAME hover signal that opens the bubble — without that change the
      // icon would brighten only when nested inside another unrelated
      // ``.group``, which on the user-facing /score grid never happens.
      className="group/fasttooltip relative flex min-h-[72px] flex-col bg-card px-4 py-3 sm:px-5 sm:py-4"
      aria-describedby={hint ? tipId : undefined}
    >
      <div className="flex items-center gap-1.5 font-mono text-[10px] uppercase tracking-[0.14em] text-muted-foreground">
        <span>{label}</span>
        {hint ? (
          <HelpCircle
            aria-hidden
            className="size-3 opacity-40 transition-opacity group-hover/fasttooltip:opacity-80 group-focus-within/fasttooltip:opacity-80"
            tabIndex={0}
          />
        ) : null}
      </div>
      <div className="mt-2 flex flex-wrap items-baseline gap-x-1.5 gap-y-1">
        <span
          className={cn(
            "font-mono text-2xl font-medium tabular-nums tracking-tight sm:text-3xl",
            toneColor,
          )}
        >
          {value}
        </span>
        {unit && (
          <span className="font-mono text-sm text-muted-foreground">
            {unit}
          </span>
        )}
        {typeof delta === "number" && delta !== 0 && (
          <DeltaChip delta={delta} />
        )}
      </div>
      {hint ? <FastTooltipBubble id={tipId}>{hint}</FastTooltipBubble> : null}
    </div>
  );
}

function DeltaChip({ delta }: { delta: number }) {
  const pos = delta > 0;
  return (
    <span
      className={cn(
        "ml-1 rounded-full px-1.5 py-0.5 font-mono text-[10px] font-medium tabular-nums",
        pos
          ? "bg-[color:var(--tier-applied)]/10 text-[color:var(--tier-applied)]"
          : "bg-destructive/10 text-destructive",
      )}
      aria-label={`${pos ? "up" : "down"} ${Math.abs(delta)} versus yesterday`}
    >
      {pos ? "+" : "−"}{Math.abs(delta)}
    </span>
  );
}
