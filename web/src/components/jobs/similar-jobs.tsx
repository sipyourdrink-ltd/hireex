/* Small in-drawer panel surfacing up to 3 rows the semantic-dedup
   pipeline linked to the current job (T-420).
   A row is "related" when either:
     - its `duplicate_of` points at the current job (children), OR
     - the current job's `duplicate_of` points at it (canonical).
   Pure client-side filter over the already-fetched list; no extra
   API call. Hidden entirely when no candidates are found so the
   drawer stays compact on unique rows. */

import { ScoreBadge } from "@/components/jobs/score-badge";
import type { Job } from "@/lib/api";

interface SimilarJobsProps {
  job: Job;
  pool: Job[];
  onOpen: (job: Job) => void;
}

export function SimilarJobs({ job, pool, onOpen }: SimilarJobsProps) {
  const related = pool
    .filter(
      (j) =>
        j.id !== job.id &&
        (j.duplicate_of === job.id || (job.duplicate_of != null && j.id === job.duplicate_of)),
    )
    .slice(0, 3);

  if (related.length === 0) return null;

  return (
    <section className="rounded-md border border-border bg-muted/20 px-3 py-2">
      <h4 className="mb-1.5 text-xs font-medium uppercase tracking-wide text-muted-foreground">
        Similar jobs
      </h4>
      <ul className="grid gap-1.5">
        {related.map((r) => (
          <li
            key={r.id}
            className="flex items-center justify-between gap-2 text-sm"
          >
            <div className="flex items-center gap-2 truncate">
              <ScoreBadge score={r.final_score} job={r} />
              <span className="truncate">
                <span className="font-medium">{r.role_title}</span>
                <span className="text-muted-foreground"> · {r.company_title}</span>
              </span>
            </div>
            <button
              type="button"
              onClick={() => onOpen(r)}
              className="shrink-0 text-xs text-sky-600 hover:underline"
            >
              View
            </button>
          </li>
        ))}
      </ul>
    </section>
  );
}
