import { cn } from "cn";

import { tierForScore, type TierKey } from "@/components/ui/tier-ring";
import type { Locale } from "@/i18n";
import { displayJobScore, jobsLabels } from "@/lib/jobs-refinement";

export type ScoreBand = TierKey | "unscored";

export function scoreBand(score: number | null | undefined): ScoreBand {
  const value = displayJobScore(score);
  return value === null ? "unscored" : tierForScore(value);
}

/** Match uses a segmented reading in lists. It is independent of posting age. */
export function ScoreBadge({
  score,
  locale,
  className,
}: {
  score: number | null | undefined;
  locale: Locale;
  className?: string;
}) {
  const value = displayJobScore(score);
  return (
    <span data-slot="score-badge" data-band={scoreBand(value)} className={cn("jobs-rating", className)}>
      {value === null ? jobsLabels(locale).unscored : (
        <>
          <span className="jobs-rating-track" aria-hidden="true">
            <span style={{ inlineSize: `${value}%` }} />
          </span>
          <bdi dir="ltr">{value}%</bdi>
        </>
      )}
    </span>
  );
}
