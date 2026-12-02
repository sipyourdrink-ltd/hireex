import { Badge } from "@/components/ui/badge";

import type { JobAction } from "@/lib/api";

type UserAction = JobAction | null | undefined;

// Desaturated action palette — low-saturation surfaces with deep text
// instead of loud saturated fills. Mirrors the score-badge treatment.
const CONFIG: Record<JobAction, { label: string; className: string }> = {
  applied: {
    label: "Applied",
    className:
      "bg-sky-50 text-sky-800 border border-sky-200/60 dark:bg-sky-950/40 dark:text-sky-300 dark:border-sky-800/40",
  },
  skipped: {
    label: "Skipped",
    className:
      "bg-zinc-100 text-zinc-700 border border-zinc-200/60 dark:bg-zinc-800/60 dark:text-zinc-300 dark:border-zinc-700/40",
  },
  next: {
    // Label: "Queued" is the user-visible name for the active triage queue —
    // "Next" read as ambiguous ("next what?") in the v1 audit. The API /
    // URL token stays "next" so existing links / bookmarks don't break.
    label: "Queued",
    className:
      "bg-amber-50 text-amber-800 border border-amber-200/60 dark:bg-amber-950/40 dark:text-amber-300 dark:border-amber-800/40",
  },
  interview: {
    label: "Interview",
    className:
      "bg-indigo-50 text-indigo-800 border border-indigo-200/60 dark:bg-indigo-950/40 dark:text-indigo-300 dark:border-indigo-800/40",
  },
  offer: {
    label: "Offer",
    className:
      "bg-emerald-50 text-emerald-800 border border-emerald-200/60 dark:bg-emerald-950/40 dark:text-emerald-300 dark:border-emerald-800/40",
  },
  rejected: {
    label: "Rejected",
    className:
      "bg-rose-50 text-rose-800 border border-rose-200/60 dark:bg-rose-950/40 dark:text-rose-300 dark:border-rose-800/40",
  },
};

export function UserActionBadge({
  action,
  justChanged,
}: {
  action: UserAction;
  /** When true, adds data-just-changed so the pulse-once keyframe runs
   *  for ~900ms. The parent is responsible for toggling this flag back
   *  to false so the animation can re-fire on a subsequent change. */
  justChanged?: boolean;
}) {
  if (!action) return <Badge variant="outline">—</Badge>;
  const cfg = CONFIG[action];
  return (
    <span
      data-just-changed={justChanged ? "true" : undefined}
      className={`inline-block rounded-md px-2 py-0.5 text-xs font-medium ${cfg.className}`}
    >
      {cfg.label}
    </span>
  );
}
