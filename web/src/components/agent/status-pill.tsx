/* Persistent agent-activity pill for the app shell.
 *
 *  Re-uses `useAgentStatus()` so cache invalidations from any mutation
 *  surface here within one refetch cycle (the hook already tightens its
 *  interval to 1 s while running and 5 s while idle). The pill re-renders
 *  on every status change, which — combined with the mutation hooks'
 *  `onSettled` invalidation — lands the new state inside the 5 s SLA.
 *
 *  Colour coding matches the ticket:
 *    🟢  looking  (mode === daemon, running, not paused)
 *    🟡  paused   (mode === daemon, running, paused)
 *    ⚪  off      (not running, no session active)
 *    🔵  hunting  (mode === session, running)
 *
 *  Screen-reader consumers hear the state label via `aria-live="polite"`
 *  so changes are announced without blocking interaction. */
"use client";

import Link from "next/link";
import { useMemo } from "react";

import { useAgentStatus } from "@/hooks/agent/useAgentStatus";
import {
  PILL_LABELS,
  PILL_HINTS,
  type AgentActivityState,
} from "@/lib/agent-ui-strings";
import type { AgentStatus } from "@/lib/agent/types";
import { cn } from "@/lib/utils";

/** Map raw `AgentStatus` to one of the four pill states. */
export function deriveActivityState(
  status: AgentStatus | undefined,
): AgentActivityState {
  if (!status || !status.running) return "off";
  if (status.mode === "session") return "hunting";
  if (status.paused) return "paused";
  return "always";
}

/** Short human time label for a timestamp (HH:MM) or `—` when absent. */
function formatClock(iso: string | null | undefined): string {
  if (!iso) return "—";
  try {
    return new Date(iso).toLocaleTimeString([], {
      hour: "2-digit",
      minute: "2-digit",
    });
  } catch {
    return "—";
  }
}

/** Short relative age for a past timestamp, e.g. "3 h ago". */
function formatAge(iso: string | null | undefined): string {
  if (!iso) return "—";
  const ts = Date.parse(iso);
  if (Number.isNaN(ts)) return "—";
  const deltaSec = Math.max(0, Math.floor((Date.now() - ts) / 1000));
  if (deltaSec < 60) return `${deltaSec}s ago`;
  const min = Math.floor(deltaSec / 60);
  if (min < 60) return `${min} min ago`;
  const hr = Math.floor(min / 60);
  if (hr < 24) return `${hr} h ago`;
  const day = Math.floor(hr / 24);
  return `${day} d ago`;
}

/** Resolve the trailing hint text for a given state + status payload. */
function buildHint(
  state: AgentActivityState,
  status: AgentStatus | undefined,
): string {
  if (state === "off") return PILL_HINTS.off;
  if (state === "always")
    return `started ${formatClock(status?.started_at ?? null)}`;
  if (state === "paused")
    return `last find ${formatAge(status?.last_tick_ts ?? null)}`;
  // hunting — surface last-tick progress when available.
  const report = status?.last_tick_report;
  if (report && report.tasks_completed >= 0) {
    return `${report.tasks_completed} tasks this tick`;
  }
  return PILL_HINTS.hunting;
}

const DOT_CLASSES: Readonly<Record<AgentActivityState, string>> = {
  off: "bg-muted-foreground/60",
  paused: "bg-amber-500",
  always: "bg-emerald-500",
  hunting: "bg-sky-500 animate-pulse",
} as const;

const RING_CLASSES: Readonly<Record<AgentActivityState, string>> = {
  off: "border-border text-muted-foreground",
  paused: "border-amber-500/30 text-foreground",
  always: "border-emerald-500/30 text-foreground",
  hunting: "border-sky-500/40 text-foreground",
} as const;

export interface AgentStatusPillProps {
  /** Destination when the user clicks the pill; defaults to `/agent/controls`. */
  href?: string;
  className?: string;
}

export function AgentStatusPill({
  href = "/agent/controls",
  className,
}: AgentStatusPillProps) {
  const { data: status } = useAgentStatus();
  const state = deriveActivityState(status);
  const label = PILL_LABELS[state];
  const hint = useMemo(() => buildHint(state, status), [state, status]);

  return (
    <Link
      href={href}
      aria-label={`Agent status: ${label} — ${hint}. Click to open agent controls.`}
      title={`Agent ${label} — ${hint}`}
      className={cn(
        "group inline-flex h-8 max-w-[16rem] items-center gap-1.5 rounded-full border bg-background/60 px-2.5",
        "text-xs transition-colors hover:bg-accent focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
        RING_CLASSES[state],
        className,
      )}
      data-agent-state={state}
    >
      <span
        aria-hidden="true"
        className={cn("size-2 shrink-0 rounded-full", DOT_CLASSES[state])}
      />
      <span
        aria-live="polite"
        aria-atomic="true"
        className="flex min-w-0 items-center gap-1 truncate"
      >
        <span className="font-medium">{label}</span>
        <span className="truncate text-muted-foreground">· {hint}</span>
      </span>
    </Link>
  );
}
