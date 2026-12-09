"use client";

import * as React from "react";

import { cn } from "@/lib/utils";
import type { Locale } from "@/i18n";
import type { JobCriterion } from "@/components/job-drawer";
import catalog from "@/messages/lanes/score-fit.json";

type ScoreFitDict = Record<string, string>;
type ScoreFitCatalog = Record<"en" | "ru" | "he", ScoreFitDict>;

const SCORE_FIT = catalog as ScoreFitCatalog;

function tx(locale: Locale, key: string, values: Record<string, string | number> = {}): string {
  const template = SCORE_FIT[locale]?.[key] ?? SCORE_FIT.en[key] ?? key;
  return template.replace(/\{(\w+)\}/g, (_match, name: string) =>
    values[name] === undefined ? `{${name}}` : String(values[name]),
  );
}

function rank(met: boolean | null): number {
  if (met === false) return 0;
  if (met === null) return 1;
  return 2;
}

/** Compact visual: blockers (not met) first, then unknown, then met. */
function sorted(criteria: JobCriterion[]): JobCriterion[] {
  return [...criteria].sort((a, b) => rank(a.met) - rank(b.met));
}

function glyph(met: boolean | null): string {
  if (met === true) return "✓";
  if (met === false) return "✕";
  return "—";
}

function barClassName(met: boolean | null): string {
  if (met === true) return "bg-[var(--state-success-foreground)]";
  if (met === false) return "bg-destructive";
  return "bg-muted-foreground/40";
}

function CriterionRow({
  criterion,
  locale,
}: {
  criterion: JobCriterion;
  locale: Locale;
}) {
  const met = criterion.met;
  const statusKey = met === true ? "scoreFit.met" : met === false ? "scoreFit.notMet" : "scoreFit.unknown";
  const status = tx(locale, statusKey);
  const note = criterion.note?.trim()
    ? criterion.note.trim()
    : criterion.evidence_ids.length === 0
      ? tx(locale, "scoreFit.noEvidence")
      : tx(locale, "scoreFit.noNote");
  const hasScore = typeof criterion.score === "number" && Number.isFinite(criterion.score);
  const hasWeight = typeof criterion.weight === "number" && Number.isFinite(criterion.weight);
  const pointsText = hasScore && hasWeight
    ? tx(locale, "scoreFit.points", { score: criterion.score!, weight: criterion.weight! })
    : hasScore
      ? tx(locale, "scoreFit.scoreOnly", { score: criterion.score! })
      : null;

  return (
    <li
      data-slot="score-criterion"
      data-testid="drawer-criterion"
      data-missing={!criterion.note && criterion.evidence_ids.length === 0 ? "true" : "false"}
      data-criterion={criterion.key}
      data-met={met === null ? "unknown" : String(met)}
      className="text-sm"
    >
      <div className="flex items-center gap-2">
        <span aria-hidden="true" className={cn("inline-flex size-5 shrink-0 items-center justify-center rounded-full text-[11px] font-semibold text-white dark:text-black", barClassName(met))}>
          {glyph(met)}
        </span>
        <span className="min-w-0 flex-1 truncate font-medium text-foreground">{criterion.label}</span>
        <span
          className={cn(
            "shrink-0 text-xs",
            met === false ? "font-medium text-destructive" : "text-muted-foreground",
          )}
        >
          {status}
        </span>
        {pointsText ? (
          <span className="shrink-0 text-xs tabular-nums text-muted-foreground">{pointsText}</span>
        ) : null}
      </div>
      <p className="ms-7 mt-0.5 text-xs text-muted-foreground">{note}</p>
    </li>
  );
}

/**
 * Visual Match breakdown for the Job drawer.
 *
 * Backend `JobCriterion` carries label/note/met (boolean|null) and only
 * sometimes score/weight/evidence_ids. This primitive shows actual
 * met/not-met/unknown counts and their ratio as an accessible meter — it
 * never invents a per-axis score or weight. Every criterion appears once,
 * blockers first inside a native <details> disclosure; only the count meter
 * and summary counts are always visible.
 */
export function ScoreBreakdown({
  criteria,
  className,
  locale = "en",
}: {
  criteria: JobCriterion[];
  className?: string;
  locale?: Locale;
}) {
  const [open, setOpen] = React.useState(false);
  if (criteria.length === 0) return null;

  const metCount = criteria.filter((c) => c.met === true).length;
  const notMetCount = criteria.filter((c) => c.met === false).length;
  const unknownCount = criteria.filter((c) => c.met === null).length;
  const total = criteria.length;
  const ordered = sorted(criteria);
  const summaryText = tx(locale, "scoreFit.summary", { met: metCount, total });
  const dir = locale === "he" ? "rtl" : "ltr";

  return (
    <div
      data-testid="score-breakdown"
      data-locale={locale}
      dir={dir}
      aria-label={tx(locale, "scoreFit.title")}
      className={cn("flex flex-col gap-2", className)}
    >
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <span className="text-sm font-medium tabular-nums">{summaryText}</span>
        <span className="text-xs text-muted-foreground">
          <span>{tx(locale, "scoreFit.metCount", { count: metCount })}</span>
          {" · "}
          <span>{tx(locale, "scoreFit.notMetCount", { count: notMetCount })}</span>
          {" · "}
          <span>{tx(locale, "scoreFit.unknownCount", { count: unknownCount })}</span>
        </span>
      </div>

      <div
        role="meter"
        aria-label={summaryText}
        aria-valuemin={0}
        aria-valuemax={total}
        aria-valuenow={metCount}
        aria-valuetext={summaryText}
        data-slot="score-meter"
        className="flex h-2 w-full overflow-hidden rounded-full bg-muted motion-reduce:transition-none"
      >
        <div
          aria-hidden="true"
          data-slot="score-meter-met"
          style={{ width: `${total > 0 ? (metCount / total) * 100 : 0}%` }}
          className="h-full bg-[var(--state-success-foreground)]"
        />
        <div
          aria-hidden="true"
          data-slot="score-meter-not-met"
          style={{ width: `${total > 0 ? (notMetCount / total) * 100 : 0}%` }}
          className="h-full bg-destructive"
        />
        <div
          aria-hidden="true"
          data-slot="score-meter-unknown"
          style={{ width: `${total > 0 ? (unknownCount / total) * 100 : 0}%` }}
          className="h-full bg-muted-foreground/40"
        />
      </div>

      <details
        data-slot="score-details"
        onToggle={(event) => setOpen((event.target as HTMLDetailsElement).open)}
        className="text-sm"
      >
        <summary
          role="button"
          aria-expanded={open}
          className="inline-flex cursor-pointer items-center gap-1 rounded-sm text-xs font-medium text-foreground underline-offset-4 hover:underline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
        >
          {open ? tx(locale, "scoreFit.hideAll") : tx(locale, "scoreFit.showAll", { total })}
        </summary>
        <ul aria-label={tx(locale, "scoreFit.allHeading")} className="mt-2 flex flex-col gap-2">
          {ordered.map((criterion) => (
            <CriterionRow key={criterion.key} criterion={criterion} locale={locale} />
          ))}
        </ul>
      </details>

      <span className="sr-only">{tx(locale, "scoreFit.meterLabel", { met: metCount, total })}</span>
    </div>
  );
}
