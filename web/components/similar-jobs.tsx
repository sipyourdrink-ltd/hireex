"use client";

import * as React from "react";

import { Button } from "@/components/ui/button";
import { cn } from "cn";

import { TierRing } from "@/components/ui/tier-ring";
import { jobText, JOB_MESSAGE_KEYS } from "@/components/job-drawer";
import type { Locale } from "@/i18n";
import type { JobPostingDTO } from "@/lib/jobs-api";
import { SourceCredit } from "@/components/source-credit";

/**
 * Similar jobs panel ported from the original `similar-jobs.tsx`. It shows
 * up to 5 related postings from the existing `pool` (our `details.similar`).
 * Each item is TierRing (size=32) + title + company + "Open" button.
 */
export function SimilarJobs({
  job,
  pool,
  onOpen,
  locale,
}: {
  job: JobPostingDTO;
  pool: JobPostingDTO[];
  onOpen: (job: JobPostingDTO) => void;
  locale: Locale;
}) {
  const related = pool.filter((candidate) => candidate.id !== job.id).slice(0, 5);

  if (related.length === 0) return null;

  return (
    <section
      data-testid="similar-jobs"
      aria-label={jobText(locale, JOB_MESSAGE_KEYS.drawerSimilar)}
      className="rounded-md border border-border bg-muted/20 px-3 py-2"
    >
      <h4 className="mb-1.5 text-xs font-medium uppercase tracking-wide text-muted-foreground">
        {jobText(locale, JOB_MESSAGE_KEYS.drawerSimilar)}
      </h4>
      <ul className="grid gap-1.5">
        {related.map((similar) => (
          <li
            key={similar.id}
            className="flex items-center justify-between gap-2 text-sm"
          >
            <div className="flex min-w-0 items-center gap-2">
              {similar.score !== null ? (
                <TierRing locale={locale} score={similar.score} size={32} stroke={2} hideLabel />
              ) : null}
              <span className="truncate">
                <span className="font-medium">{similar.title}</span>
                <span className="text-muted-foreground"> · {similar.company} · </span>
                <SourceCredit source={similar.source} url={similar.url} />
              </span>
            </div>
            <Button variant="ghost"
              type="button"
              data-similar-job={similar.id}
              onClick={() => onOpen(similar)}
              className={cn(
                "min-h-11 min-w-11 shrink-0 rounded-md px-2 text-xs text-primary hover:underline",
              )}
            >
              {jobText(locale, "triage.actionOpen")}
            </Button>
          </li>
        ))}
      </ul>
    </section>
  );
}
