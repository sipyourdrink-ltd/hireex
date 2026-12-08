"use client";

import { cn } from "cn";

import type { JobPostingDTO } from "@/lib/jobs-api";

interface DupBadgeProps {
  job: Pick<JobPostingDTO, "duplicate">;
  /** Called with the referenced posting id when the badge is clicked. */
  onOpen?: (id: string) => void;
  className?: string;
}

/**
 * Compact pill rendered when a posting duplicates another. Shows the cosine
 * similarity; clicking opens the referenced posting. Kept visually quiet —
 * dedup is metadata, not a triage verdict.
 */
export function DupBadge({ job, onOpen, className }: DupBadgeProps) {
  if (!job.duplicate) return null;

  const targetId = job.duplicate.duplicate_of;
  const sim = typeof job.duplicate.similarity === "number" ? job.duplicate.similarity : null;
  const simPct = sim != null ? Math.round(sim * 100) : null;
  const title =
    sim != null ? `similar to ${targetId} (cosine ${sim.toFixed(2)})` : `similar to ${targetId}`;

  return (
    <button
      type="button"
      data-testid="dup-badge"
      data-touch-target="44"
      data-duplicate-of={targetId}
      title={title}
      aria-label={title}
      onClick={(event) => {
        event.stopPropagation();
        onOpen?.(targetId);
      }}
      className={cn(
        "min-h-11 min-w-11 inline-flex items-center gap-1 rounded-full border border-border px-1.5 py-0.5",
        "text-[10px] tabular-nums text-muted-foreground hover:bg-accent hover:text-foreground",
        className,
      )}
    >
      <span aria-hidden="true" className="inline-block size-1.5 rounded-full bg-amber-500 dark:bg-amber-400" />
      <span>{simPct != null ? `${simPct}% similar` : "similar"}</span>
    </button>
  );
}
