// MT-25 Lever 4 — Match Index pill.
//
// Renders the user's rolling Match Index (0-100) as a header pill,
// next to the WalletPill. The value is fetched from GET /me/match_index
// and updates optimistically on every Apply / re-score mutation via the
// `onApply` / `onRescore` callbacks the triage list passes down.
//
// Visible to all tiers — the pill is intentionally ungated so Free users
// see their score and the upgrade anchor is a separate surface.
//
// MT-926: mounts UpgradeAnchor for Free users with MI < 50 inside a
// popover, and fires a `match_index_pill_view` analytics event on first
// render.

"use client";

import * as React from "react";
import { useQuery } from "@tanstack/react-query";

import { cn } from "@/lib/utils";
import { track } from "@/lib/analytics";
import { usePlan } from "@/lib/plan";
import { UpgradeAnchor } from "@/components/upsell/UpgradeAnchor";

/** Threshold below which Free users see the upgrade anchor in the popover. */
const MI_UPGRADE_THRESHOLD = 50;

interface MatchIndexPayload {
  value: number;
}

async function fetchMatchIndex(): Promise<MatchIndexPayload | null> {
  const res = await fetch("/api/me/match_index", {
    credentials: "include",
    cache: "no-store",
  });
  if (!res.ok) return null;
  return (await res.json()) as MatchIndexPayload;
}

export interface MatchIndexPillProps {
  /** Class names to forward to the pill root. */
  className?: string;
}

/**
 * Header pill that displays the user's current Match Index (0-100).
 *
 * The index is a rolling 14-day weighted average of the user's top-10
 * scored jobs, normalised 0-100. A higher score means the job market
 * is aligning more closely with the user's profile.
 *
 * The query is refetched whenever the component re-mounts and on
 * every 2-minute interval; the parent (app shell) may also call
 * `queryClient.invalidateQueries(["match_index"])` after Apply /
 * re-score to get an optimistic refresh.
 *
 * MT-926: fires `match_index_pill_view` once on first mount (after data
 * resolves). Free users with MI < 50 see an UpgradeAnchor in a
 * lightweight popover-style tooltip.
 */
export function MatchIndexPill({ className }: MatchIndexPillProps) {
  const { data } = useQuery<MatchIndexPayload | null>({
    queryKey: ["match_index"],
    queryFn: fetchMatchIndex,
    staleTime: 120_000,
    refetchOnWindowFocus: false,
  });
  const { plan } = usePlan();
  const [popoverOpen, setPopoverOpen] = React.useState(false);
  const trackedRef = React.useRef(false);

  // MT-926: fire analytics once per mount after data resolves.
  React.useEffect(() => {
    if (data == null || trackedRef.current) return;
    trackedRef.current = true;
    track({
      name: "match_index_pill_view",
      props: { value: data.value, plan },
    });
  }, [data, plan]);

  if (data == null) return null;

  const value = data.value;
  // Colour: < 50 neutral, 50-74 amber, 75+ green via Tailwind semantic tokens.
  const accent =
    value >= 75
      ? "text-green-600 dark:text-green-400"
      : value >= 50
        ? "text-amber-600 dark:text-amber-400"
        : "text-muted-foreground";

  const showAnchor = plan === "free" && value < MI_UPGRADE_THRESHOLD;

  return (
    <div className={cn("relative inline-flex items-center", className)}>
      <button
        type="button"
        onClick={() => showAnchor && setPopoverOpen((o) => !o)}
        onBlur={() => setPopoverOpen(false)}
        className={cn(
          "inline-flex items-center gap-1 rounded-full border",
          "border-border bg-background px-3 py-1 text-xs font-medium",
          showAnchor && "cursor-pointer hover:bg-accent",
        )}
        title="Match Index — rolling 14-day alignment score (0-100)"
        aria-label={`Match Index: ${value} out of 100`}
        aria-expanded={showAnchor ? popoverOpen : undefined}
        aria-haspopup={showAnchor ? "true" : undefined}
      >
        <span className="text-muted-foreground">MI</span>
        <span className={cn("font-semibold tabular-nums", accent)}>{value}</span>
      </button>
      {showAnchor && popoverOpen && (
        <div
          className={cn(
            "absolute start-0 top-full z-50 mt-1 w-64",
            "rounded-lg border border-border bg-popover p-3 shadow-md",
          )}
          // Keep open while user moves mouse into the popover.
          onMouseDown={(e) => e.preventDefault()}
        >
          <UpgradeAnchor
            scenario="match_index_free_to_plus"
            suggestedPlan="plus"
            mode="tooltip"
          />
        </div>
      )}
    </div>
  );
}
