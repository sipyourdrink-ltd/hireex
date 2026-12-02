/* Persistent "active profile" pill for the app shell (T-508).
 *
 * Reads the single backend truth-source ``GET /settings/personalization``
 * every 30 s — the same cadence as the in-memory TTL cache on the server,
 * so every second poll returns a cheap cached payload and file changes
 * still surface within the window.
 *
 * Colour coding:
 *   - green  (emerald)  → summary.status === "personalized"
 *   - amber            → summary.status === "partial"
 *   - grey (muted)     → summary.status === "default"
 *   - red              → role_headline === "—" AND status !== "default"
 *     (malformed profile; still link to the Scoring tab so the user can
 *     fix it)
 *
 * Click routes to ``/settings?tab=scoring&focus=personalization``, which
 * the Scoring tab's strip listens for to scroll into view. Text node has
 * ``aria-live="polite"`` so state changes are announced without stealing
 * focus. */
"use client";

import { useQuery } from "@tanstack/react-query";
import Link from "next/link";
import { useMemo } from "react";

import {
  getPersonalization,
  type PersonalizationResponse,
  type PersonalizationSummaryStatus,
} from "@/lib/api";
import { cn } from "@/lib/utils";

export interface ProfileStatusPillProps {
  href?: string;
  className?: string;
}

type PillState = "personalized" | "partial" | "default" | "warn";

const DOT_CLASSES: Readonly<Record<PillState, string>> = {
  personalized: "bg-emerald-500",
  partial: "bg-amber-500",
  default: "bg-muted-foreground/60",
  warn: "bg-rose-500",
} as const;

const RING_CLASSES: Readonly<Record<PillState, string>> = {
  personalized: "border-emerald-500/30 text-foreground",
  partial: "border-amber-500/30 text-foreground",
  default: "border-border text-muted-foreground",
  warn: "border-rose-500/40 text-foreground",
} as const;

function derivePillState(data: PersonalizationResponse | undefined): PillState {
  if (!data) return "default";
  // Malformed profile — the backend returns "—" as the role_headline
  // when it could not parse the TOML. Surface it as a red dot + the
  // "needs attention" copy so the user notices.
  if (
    data.role_headline === "—" &&
    data.summary.status !== "default"
  ) {
    return "warn";
  }
  return data.summary.status as PillState;
}

function deriveStatusWord(state: PillState): string {
  switch (state) {
    case "personalized":
      return "personalized";
    case "partial":
      return "partial";
    case "warn":
      return "needs attention";
    default:
      return "default";
  }
}

function deriveLeftLabel(
  data: PersonalizationResponse | undefined,
  state: PillState,
): string {
  // Malformed → blank em-dash label (backend already gave us "—").
  if (state === "warn") return "—";
  if (!data || !data.role_headline) return "Profile";
  return data.role_headline;
}

export function ProfileStatusPill({
  href = "/settings?tab=scoring&focus=personalization",
  className,
}: ProfileStatusPillProps) {
  const { data } = useQuery({
    queryKey: ["settings", "personalization"],
    queryFn: getPersonalization,
    // Pill polls every 30 s — matches the backend's TTL cache window.
    refetchInterval: 30_000,
    // Keep the stale payload on window focus so the UI doesn't flash
    // between renders.
    staleTime: 15_000,
  });

  const state = useMemo(() => derivePillState(data), [data]);
  const statusWord = deriveStatusWord(state);
  const leftLabel = deriveLeftLabel(data, state);
  const title = `${leftLabel} · ${statusWord}`;

  return (
    <Link
      href={href}
      aria-label={`Profile status: ${title}. Click to open personalization settings.`}
      title={title}
      className={cn(
        "group inline-flex h-8 max-w-[18rem] items-center gap-1.5 rounded-full border bg-background/60 px-2.5",
        "text-xs transition-colors hover:bg-accent focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
        RING_CLASSES[state],
        className,
      )}
      data-profile-state={state}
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
        <span className="truncate font-medium">{leftLabel}</span>
        <span className="shrink-0 text-muted-foreground">
          · {statusWord}
        </span>
      </span>
    </Link>
  );
}
