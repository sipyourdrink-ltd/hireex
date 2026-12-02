"use client";

import { cn } from "@/lib/utils";
import type { Job } from "@/lib/api";

interface DupBadgeProps {
  job: Pick<Job, "duplicate_of" | "semantic_sim">;
  /** Called with the target row id when the user clicks the badge.
   *  Consumers typically open the referenced job in the drawer or
   *  navigate the URL so the row re-hydrates. No-op when omitted. */
  onOpen?: (id: number) => void;
  className?: string;
}

/**
 * Compact pill rendered in the optional "Dup" column of the jobs
 * table. Shows a single solid dot + the target row id; hover reveals
 * the cosine similarity in the tooltip. Kept visually quiet on
 * purpose — dedup is metadata, not a triage verdict.
 */
export function DupBadge({ job, onOpen, className }: DupBadgeProps) {
  const targetId = job.duplicate_of;
  if (!targetId) return null;

  const sim = typeof job.semantic_sim === "number" ? job.semantic_sim : null;
  const simPct = sim != null ? Math.round(sim * 100) : null;
  const title =
    sim != null
      ? `similar to #${targetId} (cosine ${sim.toFixed(2)})`
      : `similar to #${targetId}`;

  return (
    <button
      type="button"
      title={title}
      aria-label={title}
      onClick={(e) => {
        // Stop row-click from firing — the dup row is what the user
        // wants, not the current one.
        e.stopPropagation();
        onOpen?.(targetId);
      }}
      className={cn(
        "inline-flex items-center gap-1 rounded-full border border-border px-1.5 py-0.5",
        "text-[10px] tabular-nums text-muted-foreground hover:bg-accent hover:text-foreground",
        className,
      )}
    >
      <span
        aria-hidden="true"
        className="inline-block size-1.5 rounded-full bg-amber-500 dark:bg-amber-400"
      />
      <span>#{targetId}</span>
      {simPct != null && <span className="opacity-70">· {simPct}%</span>}
    </button>
  );
}
