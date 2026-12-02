/* MT-801 — Compact virtualised row list for /today.
 *
 * Renders a denser tabular layout when the operator flips the toolbar's
 * density toggle to "compact". Virtualises past 50 rows via TanStack
 * Virtual so a 5,000-deep queue doesn't lock Safari iOS — well within
 * the package's existing 50-row threshold from the ticket.
 *
 * Per row (visible in BOTH densities):
 *   - score ring (32 px in compact, larger in the existing card deck)
 *   - title · company · location
 *   - posted-ago ("2h ago")
 *   - source pill ("greenhouse")
 *   - work_type chip
 *   - inline action group (Apply / Skip / Why?)
 *
 * The card-deck variant for "comfortable" density lives in the existing
 * `JobStreamList` component; this file is the compact-density sibling
 * the page client mounts when the user picks the denser layout.
 */
"use client";

import { useVirtualizer } from "@tanstack/react-virtual";
import { ExternalLink } from "lucide-react";
import { useTranslations } from "next-intl";
import * as React from "react";
import { useRef } from "react";

import { TierRing } from "@/components/hireex/tier-ring";
import { Button } from "@/components/ui/button";
import type { Job } from "@/lib/api";
import { cn } from "@/lib/utils";

/** Threshold above which we mount the virtualizer. Below this we render
 *  the rows directly so the DOM is plain and tests can introspect each
 *  row without the virtualizer's transform-based offsets. */
export const TRIAGE_VIRTUALISE_THRESHOLD = 50;

/** Row height in pixels for the virtualizer's `estimateSize`. The compact
 *  row is one line of metadata + one of actions, so 80 px is a tight
 *  upper bound (rounded to align with the table-row spacing scale). */
const ROW_HEIGHT = 80;

const RTF = new Intl.RelativeTimeFormat(undefined, {
  style: "short",
  numeric: "auto",
});

/** Human-readable "8d ago" / "2h ago". Returns ``"—"`` when the input is
 *  not parseable. */
export function formatPostedAgo(iso: string | null | undefined): string {
  if (!iso) return "—";
  const t = Date.parse(iso);
  if (!Number.isFinite(t)) return "—";
  const seconds = (t - Date.now()) / 1000;
  const abs = Math.abs(seconds);
  if (abs < 60) return RTF.format(Math.round(seconds), "second");
  if (abs < 3600) return RTF.format(Math.round(seconds / 60), "minute");
  if (abs < 86400) return RTF.format(Math.round(seconds / 3600), "hour");
  if (abs < 86400 * 30) return RTF.format(Math.round(seconds / 86400), "day");
  if (abs < 86400 * 365) return RTF.format(Math.round(seconds / (86400 * 30)), "month");
  return RTF.format(Math.round(seconds / (86400 * 365)), "year");
}

function isRowActedOn(job: Job): boolean {
  return Boolean(job.user_action) && job.user_action !== "next";
}

export interface TriageRowListProps {
  jobs: Job[];
  onApply: (job: Job) => void;
  onSkip: (job: Job) => void;
  onWhy: (job: Job) => void;
  /** Highlight a row that just transitioned (apply / offer celebration). */
  justChangedId?: number | null;
  className?: string;
}

/** Compact-density list. Virtualises past `TRIAGE_VIRTUALISE_THRESHOLD`
 *  rows; below the threshold we render the plain DOM so the rest of the
 *  app (keyboard nav, tests) can address each row directly. */
export function TriageRowList({
  jobs,
  onApply,
  onSkip,
  onWhy,
  justChangedId,
  className,
}: TriageRowListProps): React.ReactElement {
  const parentRef = useRef<HTMLDivElement | null>(null);
  const shouldVirtualise = jobs.length > TRIAGE_VIRTUALISE_THRESHOLD;

  const virtualiser = useVirtualizer({
    count: jobs.length,
    getScrollElement: () => parentRef.current,
    estimateSize: () => ROW_HEIGHT,
    overscan: 8,
    enabled: shouldVirtualise,
  });

  if (!shouldVirtualise) {
    return (
      <ul
        role="list"
        className={cn("flex flex-col divide-y divide-border", className)}
      >
        {jobs.map((job) => (
          <li key={job.id}>
            <TriageCompactRow
              job={job}
              onApply={onApply}
              onSkip={onSkip}
              onWhy={onWhy}
              justChanged={justChangedId === job.id}
            />
          </li>
        ))}
      </ul>
    );
  }

  return (
    <div
      ref={parentRef}
      role="list"
      data-testid="triage-virtualised-list"
      className={cn(
        "max-h-[70vh] overflow-y-auto overscroll-contain",
        className,
      )}
    >
      <div
        style={{
          height: `${virtualiser.getTotalSize()}px`,
          width: "100%",
          position: "relative",
        }}
      >
        {virtualiser.getVirtualItems().map((vi) => {
          const job = jobs[vi.index];
          return (
            <div
              key={job.id}
              role="listitem"
              data-index={vi.index}
              ref={virtualiser.measureElement}
              style={{
                position: "absolute",
                top: 0,
                left: 0,
                width: "100%",
                transform: `translateY(${vi.start}px)`,
              }}
              className="border-b border-border"
            >
              <TriageCompactRow
                job={job}
                onApply={onApply}
                onSkip={onSkip}
                onWhy={onWhy}
                justChanged={justChangedId === job.id}
              />
            </div>
          );
        })}
      </div>
    </div>
  );
}

interface TriageCompactRowProps {
  job: Job;
  onApply: (job: Job) => void;
  onSkip: (job: Job) => void;
  onWhy: (job: Job) => void;
  justChanged?: boolean;
}

/** Single compact row. Body is a button-as-div that opens the drawer
 *  via `onWhy`; the inline Apply / Skip / JD controls stop propagation. */
function TriageCompactRow({
  job,
  onApply,
  onSkip,
  onWhy,
  justChanged = false,
}: TriageCompactRowProps): React.ReactElement {
  const t = useTranslations("app.triage_row");
  // Staleness fix (2026-04-30): align the compact triage row with the
  // JD card and digest sort by preferring the freshness-adjusted score
  // (falls back to ``match_score`` on legacy responses).
  const score = Math.round(
    job.final_score_adjusted ?? job.match_score ?? 0,
  );
  const acted = isRowActedOn(job);
  const stop =
    (handler: () => void) => (event: React.MouseEvent | React.KeyboardEvent) => {
      event.stopPropagation();
      handler();
    };
  return (
    <div
      data-acted={acted ? "true" : "false"}
      data-just-changed={justChanged ? "true" : "false"}
      role="button"
      tabIndex={0}
      aria-label={t("open_aria", { title: job.role_title })}
      onClick={() => onWhy(job)}
      onKeyDown={(event) => {
        if (event.key === "Enter" || event.key === " ") {
          event.preventDefault();
          onWhy(job);
        }
      }}
      className={cn(
        "group relative flex items-center gap-3 px-3 py-2 cursor-pointer hover:bg-accent/40",
        "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring",
        acted && "opacity-60",
        justChanged && "ring-1 ring-[color:var(--tier-applied)]",
      )}
    >
      <button
        type="button"
        aria-label={t("score_aria", { score })}
        onClick={stop(() => onWhy(job))}
        className="shrink-0 rounded-full focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
      >
        <TierRing score={score} size={32} />
      </button>
      <div className="min-w-0 flex-1">
        <div className="flex items-baseline gap-2">
          <h3
            className={cn(
              "truncate text-sm font-medium text-foreground",
              acted && "line-through",
            )}
            title={job.role_title}
          >
            {job.role_title}
          </h3>
          <span className="truncate text-xs text-muted-foreground">
            {job.company_title}
            {job.role_location ? ` · ${job.role_location}` : ""}
          </span>
        </div>
        <RowMetaRow job={job} />
      </div>
      <div className="hidden items-center gap-1 sm:flex">
        <Button
          size="sm"
          variant="default"
          onClick={stop(() => onApply(job))}
          data-action="apply"
        >
          {t("apply")}
        </Button>
        <Button
          size="sm"
          variant="ghost"
          onClick={stop(() => onSkip(job))}
          data-action="skip"
        >
          {t("skip")}
        </Button>
        <Button
          size="sm"
          variant="ghost"
          onClick={stop(() => onWhy(job))}
          data-action="why"
        >
          {t("why")}
        </Button>
        {job.url ? (
          <a
            href={job.url}
            target="_blank"
            rel="noopener noreferrer"
            onClick={(e) => e.stopPropagation()}
            className="ms-1 inline-flex items-center gap-1 rounded px-1.5 py-1 text-xs text-muted-foreground hover:bg-muted hover:text-foreground"
            aria-label={t("open_jd_aria")}
          >
            JD <ExternalLink className="size-3" aria-hidden="true" />
          </a>
        ) : null}
      </div>
    </div>
  );
}

/** Per-row metadata strip shared by both densities — visible without
 *  opening the drawer per MT-801 acceptance §4. */
function RowMetaRow({ job }: { job: Job }) {
  const t = useTranslations("app.triage_row");
  const posted = formatPostedAgo(job.posting_date);
  const work = (job.work_type ?? "").toLowerCase();
  const workLabel =
    work === "remote"
      ? t("work_remote")
      : work === "hybrid"
        ? t("work_hybrid")
        : work === "onsite"
          ? t("work_onsite")
          : work
            ? job.work_type
            : null;
  return (
    <div className="mt-0.5 flex flex-wrap items-center gap-1.5 text-[11px] text-muted-foreground">
      <span title={job.posting_date ?? undefined} className="tabular-nums">
        {posted}
      </span>
      {job.source ? (
        <>
          <Dot />
          <span
            className="rounded-full border border-border bg-muted/40 px-1.5 py-px font-mono text-[10px]"
            data-source={job.source}
          >
            {job.source}
          </span>
        </>
      ) : null}
      {workLabel ? (
        <>
          <Dot />
          <span
            className="rounded-full border border-border px-1.5 py-px text-[10px]"
            data-work-type={work}
          >
            {workLabel}
          </span>
        </>
      ) : null}
    </div>
  );
}

function Dot() {
  return <span aria-hidden="true">·</span>;
}

/** Per-row metadata strip exported so the existing card-deck (the
 *  comfortable density) can render the same posted-ago / source /
 *  work_type chips without duplicating the formatter. The card-deck
 *  passes this in via its own JSX block. */
export function TriageRowMetaStrip({ job }: { job: Job }) {
  return <RowMetaRow job={job} />;
}
