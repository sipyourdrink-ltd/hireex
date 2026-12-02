/* MT-308 — Mobile swipe deck for the daily-shortlist.
 *
 * Replaces ``<JobCardList>`` on ``/triage`` for ``<sm`` viewports.
 * One card visible at a time; swipe right to Apply, swipe left to
 * Skip, tap to open the drawer ("Why?"). Apple-canonical input
 * pattern for a daily-decision surface (Tinder, Hinge, Headspace,
 * Calm).
 *
 * Built on ``framer-motion`` (already a dep). Honours
 * ``prefers-reduced-motion``: drag still works, but the fly-off
 * animation collapses to a 0-distance fade. Explicit Apply / Skip
 * buttons remain for users who can't swipe.
 *
 * Other mobile surfaces (``/applied``, ``/skipped``) keep
 * ``<JobCardList>`` — those are review surfaces, not decision
 * surfaces, and the swipe gesture would just confuse.
 */
"use client";

import * as React from "react";
import { motion, useMotionValue, useTransform } from "framer-motion";
import { Check, Eye, X } from "lucide-react";

import { Button } from "@/components/ui/button";
import { TierRing, tierForScore } from "@/components/hireex/tier-ring";
import type { Job } from "@/lib/api";
import { cn } from "@/lib/utils";
import { streamTagline } from "@/components/jobs/job-stream-card";

const SWIPE_DISTANCE_PX = 80;
const SWIPE_VELOCITY_PX_S = 600;

function previewLine(raw: string | null | undefined, n = 140): string {
  if (!raw) return "";
  const stripped = raw
    .replace(/<[^>]*>/g, "")
    .replace(/\s+/g, " ")
    .trim();
  if (stripped.length <= n) return stripped;
  return stripped.slice(0, n - 1).trimEnd() + "…";
}

function prefersReducedMotion(): boolean {
  if (typeof window === "undefined") return false;
  try {
    return window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  } catch {
    return false;
  }
}

export interface JobSwipeDeckProps {
  jobs: Job[];
  onApply: (job: Job) => void;
  onSkip: (job: Job) => void;
  onWhy: (job: Job) => void;
}

/** Top-level deck: tracks the current index and renders the active
 *  card. Past cards stay mounted briefly so the fly-off animation can
 *  finish; we render only the topmost one in the actual DOM stack to
 *  keep the swipe target unambiguous. */
export function JobSwipeDeck({
  jobs,
  onApply,
  onSkip,
  onWhy,
}: JobSwipeDeckProps): React.ReactElement {
  const [index, setIndex] = React.useState(0);
  // Reset the cursor when the underlying queue refills (e.g. after the
  // user committed to all cards and a new fetch landed).
  React.useEffect(() => {
    setIndex(0);
  }, [jobs.length === 0 ? 0 : jobs[0]?.id]);

  const advance = React.useCallback(() => {
    setIndex((i) => i + 1);
  }, []);

  const handleApply = React.useCallback(
    (job: Job) => {
      onApply(job);
      advance();
    },
    [onApply, advance],
  );
  const handleSkip = React.useCallback(
    (job: Job) => {
      onSkip(job);
      advance();
    },
    [onSkip, advance],
  );

  if (jobs.length === 0) {
    return (
      <div className="flex flex-col items-center gap-3 rounded-2xl border border-border bg-muted/20 p-8 text-center">
        <p className="text-sm text-muted-foreground">No roles right now.</p>
      </div>
    );
  }

  if (index >= jobs.length) {
    return (
      <div className="flex flex-col items-center gap-3 rounded-2xl border border-border bg-muted/20 p-8 text-center">
        <p className="text-sm font-medium">You triaged the whole batch.</p>
        <p className="text-xs text-muted-foreground">
          New roles tomorrow at 06:00.
        </p>
      </div>
    );
  }

  const job = jobs[index];
  const remaining = jobs.length - index;

  return (
    <div className="relative">
      <p className="mb-2 font-mono text-[10px] uppercase tracking-[0.14em] text-muted-foreground">
        Card {index + 1} of {jobs.length} · {remaining} left
      </p>
      <SwipeCard
        key={job.id}
        job={job}
        onApply={() => handleApply(job)}
        onSkip={() => handleSkip(job)}
        onWhy={() => onWhy(job)}
      />
    </div>
  );
}

interface SwipeCardProps {
  job: Job;
  onApply: () => void;
  onSkip: () => void;
  onWhy: () => void;
}

/** Single deck card. Owns its own motion value and the drag gesture
 *  decision threshold; commits flow up to the deck through the
 *  passed-in handlers. */
function SwipeCard({
  job,
  onApply,
  onSkip,
  onWhy,
}: SwipeCardProps): React.ReactElement {
  const x = useMotionValue(0);
  const rotate = useTransform(x, [-200, 0, 200], [-12, 0, 12]);
  const applyOpacity = useTransform(x, [40, 120], [0, 1]);
  const skipOpacity = useTransform(x, [-120, -40], [1, 0]);
  const reducedMotion = React.useMemo(() => prefersReducedMotion(), []);

  // Staleness fix (2026-04-30): same prefer-adjusted rule as the
  // JD card / triage row so the swipe deck doesn't disagree with the
  // sort order of the digest backing it.
  const score = Math.round(
    job.final_score_adjusted ?? job.match_score ?? 0,
  );
  const tier = tierForScore(score);
  const tagline = streamTagline(score);
  const summary = previewLine(job.reasoning, 140);

  const stop = (handler: () => void) => (e: React.MouseEvent) => {
    e.stopPropagation();
    handler();
  };

  return (
    <motion.article
      data-testid="job-swipe-card"
      data-tier={tier}
      drag="x"
      dragConstraints={{ left: 0, right: 0 }}
      dragElastic={0.5}
      style={{ x, rotate }}
      onDragEnd={(_, info) => {
        const { offset, velocity } = info;
        if (offset.x > SWIPE_DISTANCE_PX || velocity.x > SWIPE_VELOCITY_PX_S) {
          onApply();
          return;
        }
        if (offset.x < -SWIPE_DISTANCE_PX || velocity.x < -SWIPE_VELOCITY_PX_S) {
          onSkip();
          return;
        }
        // Below threshold — snap back. Framer's spring on the position
        // is automatic when ``dragConstraints`` is set.
      }}
      transition={
        reducedMotion ? { duration: 0 } : { type: "spring", stiffness: 320, damping: 28 }
      }
      className={cn(
        "relative flex select-none flex-col gap-3 rounded-2xl border border-border",
        "bg-card p-5 shadow-sm",
      )}
    >
      <motion.div
        aria-hidden
        style={{ opacity: applyOpacity }}
        className="pointer-events-none absolute right-4 top-4 inline-flex items-center gap-1 rounded-full border border-[color:var(--tier-applied)] bg-[color-mix(in_oklab,var(--tier-applied)_18%,transparent)] px-2 py-1 font-mono text-xs uppercase tracking-[0.1em] text-[color:var(--tier-applied)]"
      >
        <Check className="size-3" /> Apply
      </motion.div>
      <motion.div
        aria-hidden
        style={{ opacity: skipOpacity }}
        className="pointer-events-none absolute left-4 top-4 inline-flex items-center gap-1 rounded-full border border-destructive bg-destructive/10 px-2 py-1 font-mono text-xs uppercase tracking-[0.1em] text-destructive"
      >
        <X className="size-3" /> Skip
      </motion.div>

      <header className="flex items-start gap-4">
        <button
          type="button"
          onClick={stop(onWhy)}
          aria-label={`Show breakdown for ${job.role_title}`}
          className="shrink-0 rounded-full focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        >
          <TierRing score={score} size={72} />
        </button>
        <div className="min-w-0 flex-1">
          <h3 className="font-display text-2xl leading-tight tracking-tight">
            {job.role_title}
          </h3>
          <p className="mt-1 truncate font-mono text-[10px] uppercase tracking-[0.14em] text-muted-foreground">
            {job.company_title}
            {job.role_location ? ` · ${job.role_location}` : ""}
          </p>
        </div>
      </header>

      <p className="text-sm leading-relaxed text-foreground">
        <span className="font-medium">{tagline}</span>
        {summary ? <span className="text-muted-foreground"> {summary}</span> : null}
      </p>

      <footer className="grid grid-cols-3 items-stretch gap-2">
        <Button
          size="lg"
          variant="ghost"
          onClick={stop(onSkip)}
          aria-label="Skip this role"
        >
          <X className="mr-1 size-4" /> Skip
        </Button>
        <Button
          size="lg"
          variant="ghost"
          onClick={stop(onWhy)}
          aria-label="Open the reasoning drawer"
        >
          <Eye className="mr-1 size-4" /> Why
        </Button>
        <Button
          size="lg"
          onClick={stop(onApply)}
          aria-label="Apply for this role"
        >
          <Check className="mr-1 size-4" /> Apply
        </Button>
      </footer>
    </motion.article>
  );
}

export default JobSwipeDeck;
