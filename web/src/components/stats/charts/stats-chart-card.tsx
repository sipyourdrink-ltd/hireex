"use client";

/**
 * StatsChartCard — shared frame for the seven charts on /stats and the
 * narrative-block companions on the homepage.
 *
 * Encodes the BI storytelling rubric named in the ticket: every chart
 * carries
 *   • **title**          — a decision question ("How healthy is the
 *                          scoring mix this month?"), not a label
 *                          ("Score distribution").
 *   • **subtitle**       — the behaviour the data supports.
 *   • **annotation**     — the most-recent data point called out in
 *                          plain English so the reader doesn't have to
 *                          squint at the axis.
 *   • **date range**     — an explicit "Apr 1 – Apr 24" strip so the
 *                          chart never floats rootless.
 *   • **empty state**    — dedicated prose path when the series is
 *                          empty or the backend hasn't wired the metric.
 *
 * Also surfaces an optional ``onRangeChange`` window toggle so charts
 * that honour the page-level window selector can re-request data.
 */

import type { ReactNode } from "react";

import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { cn } from "@/lib/utils";
import type { StatsWindow } from "@/lib/api";

export interface StatsChartCardProps {
  /** Decision question framing. Kept short — wraps to two lines max. */
  title: string;
  /** One-sentence explanation of the decision this chart supports. */
  subtitle: string;
  /** Human-readable "last point" annotation. Rendered above the chart. */
  annotation?: string;
  /** "Apr 1 – Apr 24 · 30d" strip, usually derived from ``range``. */
  dateRange?: string;
  /** Optional window selector. Shown top-right when the chart honours it. */
  window?: StatsWindow;
  /** Callback when the user flips the window toggle. */
  onRangeChange?: (window: StatsWindow) => void;
  /** Rendered inside the chart body. Recharts ResponsiveContainer et al. */
  children: ReactNode;
  /** Rendered in place of ``children`` when the series is empty. */
  empty?: ReactNode;
  /** When true, show the empty state instead of ``children``. */
  isEmpty?: boolean;
  /** Fallback height for the chart surface. Recharts needs a fixed px. */
  height?: number;
  /** Extra className on the outer card (column span / grid placement). */
  className?: string;
}

const WINDOWS: readonly { value: StatsWindow; label: string }[] = [
  { value: "today", label: "Today" },
  { value: "7d", label: "7d" },
  { value: "30d", label: "30d" },
  { value: "lifetime", label: "All" },
] as const;

export function StatsChartCard({
  title,
  subtitle,
  annotation,
  dateRange,
  window,
  onRangeChange,
  children,
  empty,
  isEmpty,
  height = 220,
  className,
}: StatsChartCardProps) {
  return (
    <Card className={cn("gap-3 py-4", className)}>
      <CardHeader className="gap-2 px-5">
        <div className="flex flex-wrap items-start justify-between gap-x-3 gap-y-1">
          <div className="min-w-0 flex-1 space-y-1">
            <CardTitle className="font-display text-lg leading-snug tracking-tight">
              {title}
            </CardTitle>
            <p className="text-sm text-muted-foreground">{subtitle}</p>
          </div>
          {window && onRangeChange ? (
            <div
              className="flex shrink-0 items-center gap-0.5 rounded-md border border-border bg-muted/40 p-0.5"
              role="tablist"
              aria-label="Time window"
            >
              {WINDOWS.map((w) => (
                <button
                  key={w.value}
                  type="button"
                  role="tab"
                  aria-selected={w.value === window}
                  onClick={() => onRangeChange(w.value)}
                  className={cn(
                    "rounded-sm px-2 py-0.5 font-mono text-[11px] uppercase tracking-[0.08em] transition-colors",
                    w.value === window
                      ? "bg-background text-foreground shadow-sm"
                      : "text-muted-foreground hover:text-foreground",
                  )}
                >
                  {w.label}
                </button>
              ))}
            </div>
          ) : null}
        </div>
        {(annotation || dateRange) && (
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1 border-t border-border/50 pt-2 text-xs">
            {annotation ? (
              <span className="text-foreground/90">{annotation}</span>
            ) : null}
            {dateRange ? (
              <span
                className="font-mono uppercase tracking-[0.08em] text-muted-foreground"
                aria-label={`Date range ${dateRange}`}
              >
                {dateRange}
              </span>
            ) : null}
          </div>
        )}
      </CardHeader>
      <CardContent className="px-2">
        {isEmpty ? (
          <div
            className="flex items-center justify-center rounded-md border border-dashed border-border/70 text-center text-sm text-muted-foreground"
            style={{ height }}
          >
            {empty ?? <EmptyDefault />}
          </div>
        ) : (
          <div style={{ height }} className="w-full">
            {children}
          </div>
        )}
      </CardContent>
    </Card>
  );
}

function EmptyDefault() {
  return (
    <span className="px-4">
      No data for this window yet — give the pipeline a moment.
    </span>
  );
}
