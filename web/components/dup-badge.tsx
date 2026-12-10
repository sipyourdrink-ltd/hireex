"use client";

import { Button } from "@/components/ui/button";
import type { Locale } from "@/i18n";
import { jobsCopy } from "@/lib/job-controls-copy";
import { cn } from "cn";

import type { JobPostingDTO } from "@/lib/jobs-api";

interface DupBadgeProps {
  locale: Locale;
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
export function DupBadge({ job, onOpen, className, locale }: DupBadgeProps) {
  if (!job.duplicate) return null;

  const targetId = job.duplicate.duplicate_of;
  const sim = typeof job.duplicate.similarity === "number" ? job.duplicate.similarity : null;
  const simPct = sim != null ? Math.round(sim * 100) : null;
  const copy = jobsCopy(locale);
  const title = `${copy.similarTo} ${targetId}` + (sim !== null ? ` (${copy.cosine} ${sim.toFixed(2)})` : "");

  return (
    <Button variant="ghost"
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
      <span>{simPct != null ? `${simPct}% ${copy.similar}` : copy.similar}</span>
    </Button>
  );
}
