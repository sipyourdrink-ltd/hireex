/* MT-300 + MT-302 — Card-stream surface for the daily-shortlist.
 *
 * Replaces the densely-packed DataTable on ``/triage`` when Advanced
 * is OFF. One card per role, three primary affordances:
 *   - Apply (commit, primary) — bypasses the drawer entirely.
 *   - Skip (commit, ghost) — same.
 *   - Why? (open the drawer) — the explicit "explain yourself" path.
 *
 * Tap the card body or the tier ring also opens the drawer (the
 * "Why?" gesture per MT-302). The Apply / Skip buttons stop click
 * propagation so they never accidentally open the drawer.
 */
"use client";

import * as React from "react";
import { ExternalLink } from "lucide-react";

import { Button } from "@/components/ui/button";
import { TierRing, tierForScore } from "@/components/hireex/tier-ring";
import { TriageRowMetaStrip } from "@/components/triage/triage-row-list";
import type { Job } from "@/lib/api";
import { cn } from "@/lib/utils";

/** One-line confidence tagline keyed to the tier band. Mirrors the
 *  drawer's ``fitTagline`` so the card and the drawer agree. */
export function streamTagline(score: number): string {
  if (score >= 85) return "Strong match.";
  if (score >= 70) return "Solid match.";
  if (score >= 55) return "Long shot — but pitch it.";
  return "Reach role — apply only if you love it.";
}

/** Strip HTML and clip to ``n`` characters so we can preview the
 *  reasoning summary without dangerously rendering server prose. */
function previewLine(raw: string | null | undefined, n = 120): string {
  if (!raw) return "";
  const stripped = raw
    .replace(/<[^>]*>/g, "")
    .replace(/\s+/g, " ")
    .trim();
  if (stripped.length <= n) return stripped;
  return stripped.slice(0, n - 1).trimEnd() + "…";
}

export interface JobStreamCardProps {
  job: Job;
  onApply: (job: Job) => void;
  onSkip: (job: Job) => void;
  onWhy: (job: Job) => void;
  /** Whether the row was already acted on (applied / skipped / etc).
   *  Acted-on cards render at half opacity with a strikethrough title
   *  so the user can scan the day's progress without losing context. */
  actedOn?: boolean;
  /** When ``true``, render a one-shot pulse keyed to the apply / offer
   *  celebration (MT-106). The pulse is a subtle scale + ring fade and
   *  honours ``prefers-reduced-motion`` via the underlying CSS. */
  justChanged?: boolean;
  className?: string;
}

/** Single card inside the stream. The component is presentational only —
 *  state mutations live in the page client. */
export function JobStreamCard({
  job,
  onApply,
  onSkip,
  onWhy,
  actedOn = false,
  justChanged = false,
  className,
}: JobStreamCardProps): React.ReactElement {
  // Staleness fix (2026-04-30): the JD card prefers the
  // freshness-adjusted score so the visible badge matches the
  // ordering the digest endpoint sorts on. ``final_score_adjusted``
  // is computed-on-read by the API (see
  // ``core.scoring.formulas.calculate_unified_score`` and the
  // ``_FRESHNESS_BONUS_SQL`` overlay in ``api/routes/jobs.py``) and
  // can be missing on legacy responses, in which case we fall back
  // to ``match_score`` so the card still renders.
  const score = Math.round(
    job.final_score_adjusted ?? job.match_score ?? 0,
  );
  const tier = tierForScore(score);
  const tagline = streamTagline(score);
  const summary = previewLine(job.reasoning, 140);

  // Wrap commits so the click handler can stop event propagation
  // before delegating to the parent. The card body is itself a
  // button-as-div so the bubble-through opens the drawer.
  const stop = (handler: () => void) => (e: React.MouseEvent) => {
    e.stopPropagation();
    handler();
  };

  return (
    <article
      data-tier={tier}
      data-acted={actedOn ? "true" : "false"}
      role="button"
      tabIndex={0}
      aria-label={`Open reasoning for ${job.role_title}`}
      onClick={() => onWhy(job)}
      onKeyDown={(event) => {
        if (event.key === "Enter" || event.key === " ") {
          event.preventDefault();
          onWhy(job);
        }
      }}
      className={cn(
        "group relative flex cursor-pointer flex-col gap-3 rounded-2xl border border-border bg-card p-5",
        "transition hover:border-foreground/20",
        "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
        actedOn && "opacity-60",
        justChanged && "ring-2 ring-[color:var(--tier-applied)]",
        className,
      )}
    >
      <header className="flex items-start gap-4">
        <button
          type="button"
          onClick={stop(() => onWhy(job))}
          aria-label={`Show breakdown for ${job.role_title}`}
          className="shrink-0 rounded-full focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        >
          <TierRing score={score} size={64} />
        </button>
        <div className="min-w-0 flex-1">
          <h3
            className={cn(
              "font-display text-2xl leading-tight tracking-tight text-foreground",
              actedOn && "line-through",
            )}
          >
            {job.role_title}
          </h3>
          <p className="mt-1 truncate font-mono text-[10px] uppercase tracking-[0.14em] text-muted-foreground">
            {job.company_title}
            {job.role_location ? ` · ${job.role_location}` : ""}
          </p>
          {/* MT-801 — posted-ago / source pill / work_type chip surfaced
              in both densities so opening the drawer is a confirmation
              step, not a "where's the data" step. */}
          <div className="mt-1.5">
            <TriageRowMetaStrip job={job} />
          </div>
        </div>
      </header>

      <p className="text-sm leading-relaxed text-foreground">
        <span className="font-medium">{tagline}</span>
        {summary ? <span className="text-muted-foreground"> {summary}</span> : null}
      </p>

      <footer className="flex flex-wrap items-center gap-2">
        <Button
          size="lg"
          onClick={stop(() => onApply(job))}
          data-action="apply"
          className="flex-1 sm:flex-initial sm:min-w-[140px]"
        >
          Apply
        </Button>
        <Button
          size="lg"
          variant="ghost"
          onClick={stop(() => onSkip(job))}
          data-action="skip"
          className="flex-1 sm:flex-initial sm:min-w-[100px]"
        >
          Skip
        </Button>
        <Button
          size="lg"
          variant="ghost"
          onClick={stop(() => onWhy(job))}
          data-action="why"
          className="flex-1 sm:flex-initial"
        >
          Why?
        </Button>
        {job.url ? (
          <a
            href={job.url}
            target="_blank"
            rel="noopener noreferrer"
            onClick={(e) => e.stopPropagation()}
            className={cn(
              "ml-auto inline-flex items-center gap-1 rounded-md px-2 py-1 text-xs",
              "text-muted-foreground transition hover:bg-muted hover:text-foreground",
            )}
            aria-label="Open job posting in new tab"
          >
            JD <ExternalLink className="size-3" />
          </a>
        ) : null}
      </footer>
    </article>
  );
}

export interface JobStreamListProps {
  jobs: Job[];
  onApply: (job: Job) => void;
  onSkip: (job: Job) => void;
  onWhy: (job: Job) => void;
  /** Used by the page client to highlight a row that just transitioned
   *  to ``applied`` / ``offer`` (the celebration pulse). */
  justChangedId?: number | null;
}

/** Vertical card stream. Renders the same ``Job[]`` as the table; the
 *  caller controls pagination via the surrounding ``<PaginationControls>``. */
export function JobStreamList({
  jobs,
  onApply,
  onSkip,
  onWhy,
  justChangedId,
}: JobStreamListProps): React.ReactElement {
  return (
    <ul role="list" className="flex flex-col gap-3">
      {jobs.map((job) => {
        const actedOn = Boolean(job.user_action) && job.user_action !== "next";
        return (
          <li key={job.id}>
            <JobStreamCard
              job={job}
              onApply={onApply}
              onSkip={onSkip}
              onWhy={onWhy}
              actedOn={actedOn}
              justChanged={justChangedId === job.id}
            />
          </li>
        );
      })}
    </ul>
  );
}
