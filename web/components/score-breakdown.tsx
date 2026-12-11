"use client";

import * as React from "react";

import { cn } from "@/lib/utils";
import type { Locale } from "@/i18n";
import type {
  JobCriterion,
  ScoreEvidence,
  ScoreV2Details,
} from "@/components/job-drawer";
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
  onViewEvidence,
}: {
  criterion: JobCriterion;
  locale: Locale;
  onViewEvidence?: (id: string) => void;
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
        <span className="min-w-0 flex-1 font-medium text-foreground [overflow-wrap:anywhere]"><bdi>{criterion.label}</bdi></span>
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
      {criterion.requirement_id && criterion.evidence_ids.length > 0 && onViewEvidence && (
        <button type="button" className="ms-7 min-h-11 text-xs underline"
          onClick={() => onViewEvidence(criterion.requirement_id!)}>
          {tx(locale, "scoreFit.evidence.heading")} ({criterion.evidence_ids.length})
        </button>
      )}
    </li>
  );
}

const ASSESSMENT_ROWS: Array<{
  key:
    | "match_score"
    | "penalty"
    | "risk"
    | "friction"
    | "role_fit"
    | "stack_match"
    | "ai_depth"
    | "salary_potential"
    | "growth";
  labelKey: string;
  scale: "100" | "10";
}> = [
  { key: "match_score", labelKey: "scoreFit.v2.matchScore", scale: "100" },
  { key: "penalty", labelKey: "scoreFit.v2.penalty", scale: "100" },
  { key: "risk", labelKey: "scoreFit.v2.risk", scale: "100" },
  { key: "friction", labelKey: "scoreFit.v2.friction", scale: "100" },
  { key: "role_fit", labelKey: "scoreFit.v2.roleFit", scale: "10" },
  { key: "stack_match", labelKey: "scoreFit.v2.stackMatch", scale: "10" },
  { key: "ai_depth", labelKey: "scoreFit.v2.aiDepth", scale: "10" },
  { key: "salary_potential", labelKey: "scoreFit.v2.salaryPotential", scale: "10" },
  { key: "growth", labelKey: "scoreFit.v2.growth", scale: "10" },
];

function formatNumber(value: number): string {
  return String(Number(value.toFixed(4)));
}

function V2Section({ v2, locale }: { v2: ScoreV2Details; locale: Locale }) {
  const assessment = v2.assessment;
  if (!assessment) return null;
  return (
    <section data-testid="score-v2" aria-label={tx(locale, "scoreFit.v2.heading")}>
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
        <h3 className="text-xs font-semibold">{tx(locale, "scoreFit.v2.heading")}</h3>
        {v2.tier ? <span>{tx(locale, "scoreFit.v2.tier", { tier: v2.tier })}</span> : null}
        {v2.recommendation ? (
          <span>{tx(locale, "scoreFit.v2.recommendation", { value: v2.recommendation })}</span>
        ) : null}
        {typeof v2.score === "number" && Number.isFinite(v2.score) ? (
          <span className="tabular-nums">
            {tx(locale, "scoreFit.v2.score", { value: formatNumber(v2.score) })}
          </span>
        ) : null}
      </div>
      <div className="mt-2">
        <h4 className="text-xs font-medium text-muted-foreground">
          {tx(locale, "scoreFit.v2.assessment")}
        </h4>
        <ul className="mt-1 flex flex-col gap-1">
          {ASSESSMENT_ROWS.map((row) => {
            const value = assessment[row.key];
            const display =
              typeof value === "number" && Number.isFinite(value)
                ? tx(locale, row.scale === "100" ? "scoreFit.v2.outOf100" : "scoreFit.v2.outOf10", {
                    value: formatNumber(value),
                  })
                : tx(locale, "scoreFit.noNote");
            return (
              <li key={row.key} data-testid={`score-v2-${row.key}`} className="flex justify-between gap-2 text-xs">
                <span>{tx(locale, row.labelKey)}</span>
                <span className="tabular-nums">{display}</span>
              </li>
            );
          })}
        </ul>
      </div>
      <div className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-xs">
        {typeof v2.haircut_multiplier === "number" && Number.isFinite(v2.haircut_multiplier) ? (
          <span>
            {tx(locale, "scoreFit.v2.haircut")}:{" "}
            {tx(locale, "scoreFit.v2.multiplier", { value: formatNumber(v2.haircut_multiplier) })}
          </span>
        ) : null}
        {typeof v2.age_multiplier === "number" && Number.isFinite(v2.age_multiplier) ? (
          <span>
            {tx(locale, "scoreFit.v2.age")}:{" "}
            {tx(locale, "scoreFit.v2.multiplier", { value: formatNumber(v2.age_multiplier) })}
          </span>
        ) : null}
      </div>
    </section>
  );
}

function EvidenceSection({ evidence, locale }: { evidence: ScoreEvidence[]; locale: Locale }) {
  if (evidence.length === 0) return null;
  return (
    <section aria-label={tx(locale, "scoreFit.evidence.heading")}>
      <h3 className="text-xs font-semibold">{tx(locale, "scoreFit.evidence.heading")}</h3>
      <ul className="mt-1 flex flex-col gap-1">
        {evidence.map((item) => (
          <li key={item.id} className="text-xs">
            <span className="text-muted-foreground">{item.label}: </span>
            <span>{item.quote}</span>
          </li>
        ))}
      </ul>
    </section>
  );
}

const DAY_MS = 86_400_000;

function AssessmentDate({ timestamp, instant, locale }: {
  timestamp: string;
  instant: number;
  locale: Locale;
}) {
  // Use the same UTC calendar for the printed date and age, including across DST.
  const [today, setToday] = React.useState(() => Math.floor(Date.now() / DAY_MS));
  React.useEffect(() => {
    const timer = window.setTimeout(() => setToday(Math.floor(Date.now() / DAY_MS)),
      (today + 1) * DAY_MS - Date.now());
    return () => window.clearTimeout(timer);
  }, [today]);

  const date = new Intl.DateTimeFormat(locale, { dateStyle: "medium", timeZone: "UTC" });
  const relative = new Intl.RelativeTimeFormat(locale, { numeric: "auto" });
  const age = relative.format(Math.floor(instant / DAY_MS) - today, "day");
  return (
    <p className="flex flex-wrap items-baseline gap-x-2 text-sm">
      <span className="font-medium">{tx(locale, "scoreFit.assessed")}</span>
      <time dateTime={timestamp}>{date.format(instant)} <bdi>UTC</bdi></time>
      <span className="text-muted-foreground">· {age}</span>
    </p>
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
 * and summary counts are always visible. When `v2` is present, the v2 overall
 * score, every named assessment input, both multipliers and tier/
 * recommendation are rendered; evidence quotes are shown verbatim and never
 * fabricated. v1 callers omit `v2`/`evidence` and see the legacy view.
 */
export function ScoreBreakdown({
  criteria,
  evaluatedAt,
  onViewEvidence,
  v2,
  evidence,
  className,
  locale = "en",
}: {
  criteria: JobCriterion[];
  evaluatedAt?: string;
  onViewEvidence?: (id: string) => void;
  v2?: ScoreV2Details | null;
  evidence?: ScoreEvidence[];
  className?: string;
  locale?: Locale;
}) {
  const [open, setOpen] = React.useState(false);
  const instant = evaluatedAt ? Date.parse(evaluatedAt) : NaN;
  const date = evaluatedAt && Number.isFinite(instant)
    ? <AssessmentDate timestamp={evaluatedAt} instant={instant} locale={locale} />
    : null;
  if (criteria.length === 0) {
    if (!v2 && !date) return null;
    return <div data-testid="score-breakdown" className={className} dir={locale === "he" ? "rtl" : "ltr"}>
      {date}
      {v2 && <V2Section v2={v2} locale={locale} />}
      {evidence && <EvidenceSection evidence={evidence} locale={locale} />}
    </div>;
  }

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
      {date}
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
        {v2 ? <V2Section v2={v2} locale={locale} /> : null}
        <ul aria-label={tx(locale, "scoreFit.allHeading")} className="mt-2 flex flex-col gap-2">
          {ordered.map((criterion) => (
            <CriterionRow key={criterion.key} criterion={criterion} locale={locale} onViewEvidence={onViewEvidence} />
          ))}
        </ul>
        {evidence ? <EvidenceSection evidence={evidence} locale={locale} /> : null}
      </details>

      <span className="sr-only">{tx(locale, "scoreFit.meterLabel", { met: metCount, total })}</span>
    </div>
  );
}
