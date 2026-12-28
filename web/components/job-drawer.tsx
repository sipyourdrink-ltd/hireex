"use client";

import * as React from "react";
import { jobsLabels, displayJobScore } from "@/lib/jobs-refinement";
import { AiLabel } from "@/components/ai-label";
import aiCopy from "@/messages/lanes/ai-label.json";
import { ScoreBadge } from "@/components/score-badge";
import { jobsCopy } from "@/lib/job-controls-copy";
import { DEMO_CATALOG } from "@/lib/demo-jobs";
import Link from "next/link";
import { Button } from "@/components/ui/button";
import type { ProfileReadiness } from "@/lib/profile-readiness";
import { ChevronUp, ChevronDown, Check, ClipboardCopy, ExternalLink, NotebookPen, XIcon } from "lucide-react";

import { t, localePath, type Locale, type MessageKey } from "@/i18n";
import {
  JobsRequestError,
  type JobAction,
  type JobEvaluation,
  type JobPostingDTO,
  type ReviewedJobState,
} from "@/lib/jobs-api";
import { cn } from "@/lib/utils";
import { JOB_ACTIONS } from "@/lib/job-filters";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogTitle,
} from "@/components/ui/dialog";
import { TierRing, tierLabel } from "@/components/ui/tier-ring";
import { ScoreBreakdown } from "@/components/score-breakdown";
import { SimilarJobs } from "@/components/similar-jobs";
import { ReplySuggestion } from "@/components/reply-suggestion";
import {
  DropdownMenu,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuContent,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { useExperience } from "@/lib/use-experience";
import { RequirementEvidence } from "@/components/requirement-evidence";
import { PublicJobEvidence } from "@/components/public-job-evidence";
import { DecisionPanel } from "@/components/job-decision";
import type { JobFilter } from "@/lib/job-filters";
import drawerCopy from "@/messages/lanes/drawer.json";
import { SourceCredit, linkRel, postingLink, sourceName } from "@/components/source-credit";

/**
 * Fit and provenance detail for one posting. It deliberately lives outside
 * `JobPostingDTO`: the list endpoint does not carry per-criterion scores,
 * evidence or similar postings, so the drawer is given them explicitly.
 */
export interface JobDrawerDetails {
  criteria: JobCriterion[];
  evidence: JobEvidence[];
  /** Omitted when the backend does not provide similar postings. */
  similar?: JobPostingDTO[];
  tailoring_hint: string | null;
  /** Adjusted score from the real evaluation, when one exists. */
  score?: number;
  evaluated_at?: string;
  raw_score?: number | null;
  model_fit?: number | null;
  freshness?: number | null;
  missing_requirements?: string[];
  reasoning?: string | null;
  /** v2 breakdown data, when the backend delivered a formula-version-2 row. */
  v2?: ScoreV2Details | null;
}

export type ScoreAssessment = {
  match_score: number;
  penalty: number;
  risk: number;
  friction: number;
  role_fit: number;
  stack_match: number;
  ai_depth: number;
  salary_potential: number;
  growth: number;
};

export interface ScoreV2Details {
  formula_version?: number;
  score?: number;
  assessment?: ScoreAssessment | null;
  haircut_multiplier?: number | null;
  age_multiplier?: number | null;
  tier?: string | null;
  recommendation?: string | null;
 determination?: never;
}

export type ScoreEvidence = JobEvidence;

export interface JobCriterion {
  requirement_id?: string | null;
  kind?: "requirement" | "preference" | null;
  key: string;
  label: string;
  /** Per-criterion points are only present when the backend supplies them. */
  score?: number;
  weight?: number;
  /** `null` means the criterion is unknown or was not evaluated. */
  met: boolean | null;
  evidence_ids: string[];
  note?: string | null;
}

export interface JobEvidence {
  id: string;
  source?: "posting" | "profile";
  label: string;
  quote: string;
  section: string | null;
}

export interface JobDrawerProps {
  readOnly?: boolean;
  publicCheck?: import("@/lib/jobs-api").PublicJobCard | null;
  ownerId?: string;
  originalFilter?: JobFilter;
  locale: Locale;
  /** Ref to the element that should receive focus when the drawer closes. */
  returnFocus?: React.RefObject<HTMLElement | null> | null;
  /** The modal may stay open without an item while its detail loads. */
  open?: boolean;
  job: JobPostingDTO | null;
  details: JobDrawerDetails | null;
  busy?: boolean;
  previousJobId: string | null;
  nextJobId: string | null;
  onOpenJobChange: (id: string | null) => void;
  onRowAction: (action: JobAction, job: JobPostingDTO, expected?: ReviewedJobState) => void;
  /** Similar postings may fall outside the current filter. */
  onOpenSimilarJob?: (id: string) => void;
  /** Request a real score for the open posting. */
  onScore?: (jobId: string) => void;
  scoreBusy?: boolean;
  profileReadiness?: ProfileReadiness;
  onProfileRetry?: () => void;
  onEvidenceChanged?: () => void;
  /** Resolved, honest failure text from the scoring endpoint. */
  scoreError?: string | null;
  initialTab?: "summary" | "match";
  onEditNote?: (job: JobPostingDTO, trigger: HTMLButtonElement) => void;
  feedback?: React.ReactNode;
}

export { JOB_ACTIONS };

/**
 * Single-key shortcuts for the status bar. Archive and Block from the design
 * demo have no backend action in this app, so they are not offered here.
 */
const ACTION_SHORTCUTS: Partial<Record<JobAction, string>> = {
  applied: "a",
  skipped: "s",
  saved: "n",
  interview: "i",
  offer: "o",
  rejected: "r",
  open: "u",
};

const ACTION_SHORTCUT_BY_KEY: Record<string, JobAction> = Object.fromEntries(
  Object.entries(ACTION_SHORTCUTS).map(([action, key]) => [key, action as JobAction]),
);

/**
 * Hard-filter signal ported from the original `DEALBREAKER_COPY` pattern
 * (`score-drawer.tsx` in the upstream Hireex app). The OSS backend does not
 * send a structured `dealbreaker_reason` enum, so `missing_requirements`
 * is the dealbreaker source: a non-empty list means the JD asked for
 * something the profile does not have.
 */
export function isDealbreaker(details: JobDrawerDetails | null): boolean {
  return Boolean(
    details?.missing_requirements && details.missing_requirements.length > 0,
  );
}

export function dealbreakerCopy(details: JobDrawerDetails | null): string | null {
  if (!isDealbreaker(details)) {
    return null;
  }
  const missing = details?.missing_requirements ?? [];
  return `This role asks for ${missing.join(", ")} — outside your declared experience.`;
}

export const DEALBREAKER_FALLBACK =
  "We don't surface this listing because the JD has a policy that conflicts with your profile (e.g. missing requirements).";

/** Title + rounded score + top 3 criteria (by points, when present). */
export function copySummary(
  job: JobPostingDTO,
  details: JobDrawerDetails | null,
  displayScore: number | null,
  locale: Locale = "en",
): string {
  const link = postingLink(job.source, job.url);
  const heading = [`${job.title} — ${job.company}`, link ? `${sourceName(job.source)}: ${link}` : sourceName(job.source)];
  const lines: string[] = [];
  if (displayScore !== null && Number.isFinite(displayScore)) {
    lines.push(`${jobsCopy(locale).score}: ${Math.round(displayScore)}%`);
  }
  const scored = (details?.criteria ?? [])
    .filter((criterion) => typeof criterion.score === "number" && Number.isFinite(criterion.score))
    .slice()
    .sort((a, b) => (b.score as number) - (a.score as number))
    .slice(0, 3);
  if (scored.length > 0) {
    lines.push(`${jobsCopy(locale).criteria}:`);
    for (const criterion of scored) {
      lines.push(`- ${criterion.label}: ${criterion.score}`);
    }
  }
  if (lines.length > 0) {
    lines.push(aiCopy[locale].scores);
  }
  return [...heading, ...lines].join("\n");
}

/**
 * Every message key this component family uses. The strings live in the
 * project catalogs (`messages/{en,ru,he}.json`); this list is the integration
 * contract for the coordinator and is the only key registry here.
 */
export const JOB_MESSAGE_KEYS = {
  columnsRole: "jobs.columns.role",
  columnsCompany: "jobs.columns.company",
  columnsSource: "jobs.columns.source",
  columnsLocation: "jobs.columns.location",
  columnsPosted: "jobs.columns.posted",
  columnsScore: "jobs.columns.score",
  columnsStatus: "jobs.columns.status",
  columnsActions: "jobs.columns.actions",
  columnsLabel: "jobs.columns.label",
  resizeColumn: "jobs.resizeColumn",
  actionOpen: "jobs.actions.open",
  actionSaved: "jobs.actions.saved",
  actionApplied: "jobs.actions.applied",
  actionInterview: "jobs.actions.interview",
  actionOffer: "jobs.actions.offer",
  actionRejected: "jobs.actions.rejected",
  actionSkipped: "jobs.actions.skipped",
  selectRow: "jobs.select.row",
  selectAll: "jobs.select.all",
  selectMatching: "jobs.select.matching",
  clearMatching: "jobs.clearMatching",
  bulkSelected: "jobs.bulk.selected",
  densityLabel: "jobs.density.label",
  densityComfortable: "jobs.density.comfortable",
  densityCompact: "jobs.density.compact",
  tableCaption: "jobs.table.caption",
  openJob: "jobs.table.openJob",
  original: "jobs.source.original",
  drawerPrevious: "jobs.drawer.previous",
  drawerNext: "jobs.drawer.next",
  drawerClose: "jobs.drawer.close",
  drawerCriteria: "jobs.drawer.criteria",
  drawerEvidence: "jobs.drawer.evidence",
  drawerMissingEvidence: "jobs.drawer.missingEvidence",
  drawerSimilar: "jobs.drawer.similar",
  drawerNoSimilar: "jobs.drawer.noSimilar",
  drawerDuplicate: "jobs.drawer.duplicate",
  drawerDuplicateOf: "jobs.drawer.duplicateOf",
  drawerUnscored: "jobs.drawer.unscored",
  drawerTailoring: "jobs.drawer.tailoring",
  drawerFit: "jobs.drawer.fit",
  drawerWeight: "jobs.drawer.weight",
  drawerDescription: "jobs.drawer.description",
  drawerDealbreakerTitle: "jobs.drawer.dealbreaker_title",
  drawerDealbreakerCopy: "jobs.drawer.dealbreaker_copy",
  drawerCopySummary: "jobs.drawer.copy_summary",
  drawerCopySummaryDone: "jobs.drawer.copy_summary_done",
  drawerCopySummaryFailed: "jobs.drawer.copy_summary_failed",
  drawerShortcuts: "jobs.drawer.shortcuts",
  pageTitle: "jobs.page.title",
  pageLede: "jobs.page.lede",
  pageLoading: "jobs.page.loading",
  pageEmpty: "jobs.page.empty",
  pageError: "jobs.page.error",
  offline: "jobs.page.offline",
  retry: "jobs.page.retry",
  searchLabel: "jobs.filters.searchLabel",
  searchAction: "jobs.filters.search",
  resetFilters: "jobs.filters.reset",
  actionFilter: "jobs.filters.actionLabel",
  anyAction: "jobs.filters.anyAction",
  workTypeFilter: "jobs.filters.workTypeLabel",
  anyWorkType: "jobs.filters.anyWorkType",
  workTypeOnsite: "jobs.workType.onsite",
  workTypeHybrid: "jobs.workType.hybrid",
  workTypeRemote: "jobs.workType.remote",
  viewLabel: "jobs.view.label",
  viewTable: "jobs.view.table",
  viewCards: "jobs.view.cards",
  viewCompact: "jobs.view.compact",
  pagination: "jobs.page.pagination",
  previousPage: "jobs.page.previous",
  nextPage: "jobs.page.next",
  pageSummary: "jobs.page.summary",
  undo: "jobs.page.undo",
  undoDone: "jobs.page.undoDone",
  undoConflict: "jobs.page.undoConflict",
  actionDone: "jobs.page.actionDone",
  criterionMet: "jobs.criterion.met",
  criterionNotMet: "jobs.criterion.notMet",
  selectionError: "jobs.page.selectionError",
  detailsUnavailable: "jobs.drawer.detailsUnavailable",
  drawerBusy: "jobs.drawer.busy",
  pageRefreshing: "jobs.page.refreshing",
  statusOpen: "jobs.status.open",
  statusSaved: "jobs.status.saved",
  statusApplied: "jobs.status.applied",
  statusInterview: "jobs.status.interview",
  statusOffer: "jobs.status.offer",
  statusRejected: "jobs.status.rejected",
  statusSkipped: "jobs.status.skipped",
  detailError: "jobs.page.detailError",
  criterionUnknown: "jobs.criterion.unknown",
  scoreAction: "jobs.score.action",
  scoreRescore: "jobs.score.rescore",
  scoreBusy: "jobs.score.busy",
  scoreRaw: "jobs.score.raw",
  scoreFreshness: "jobs.score.freshness",
  scoreMissing: "jobs.score.missing",
  scoreReasoning: "jobs.score.reasoning",
  scoreSourcePosting: "jobs.score.source.posting",
  scoreSourceProfile: "jobs.score.source.profile",
  scoreErrorModel: "jobs.score.error.model",
  scoreErrorProfile: "jobs.score.error.profile",
  scoreErrorProvider: "jobs.score.error.provider",
  scoreErrorMalformed: "jobs.score.error.malformed",
  scoreErrorNotFound: "jobs.score.error.notFound",
  scoreErrorNetwork: "jobs.score.error.network",
  scoreErrorGeneric: "jobs.score.error.generic",
} as const;

export type JobMessageKey = (typeof JOB_MESSAGE_KEYS)[keyof typeof JOB_MESSAGE_KEYS];

/** Resolve one jobs message through the project catalog. */
export function jobText(
  locale: Locale,
  key: JobMessageKey | MessageKey,
  values: Record<string, string | number> = {},
): string {
  return t(locale, key as MessageKey, values);
}

function formatDate(locale: Locale, value: string | null): string {
  if (!value) {
    return "—";
  }
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) {
    return "—";
  }
  try {
    return new Intl.DateTimeFormat(
      locale === "he" ? "he-IL" : locale === "ru" ? "ru-RU" : "en-GB",
      { year: "numeric", month: "short", day: "numeric" },
    ).format(date);
  } catch {
    return value.slice(0, 10);
  }
}

const DESKTOP_QUERY = "(min-width: 768px)";

function subscribeDesktop(onStoreChange: () => void) {
  if (typeof window === "undefined" || !window.matchMedia) {
    return () => undefined;
  }
  const query = window.matchMedia(DESKTOP_QUERY);
  query.addEventListener?.("change", onStoreChange);
  return () => query.removeEventListener?.("change", onStoreChange);
}

function desktopSnapshot() {
  if (typeof window === "undefined" || !window.matchMedia) {
    return true;
  }
  return window.matchMedia(DESKTOP_QUERY).matches;
}

export function useDesktopViewport() {
  return React.useSyncExternalStore(subscribeDesktop, desktopSnapshot, () => true);
}

/** Shared 44 px touch-target classes for mobile controls. */
export const TOUCH_TARGET_CLASS = "min-h-11 min-w-11";

/**
 * Map a persisted backend evaluation onto the drawer's detail slots. Nothing
 * is fabricated: per-criterion points and similar postings stay absent until
 * the backend provides them.
 */
export function evaluationToDrawerDetails(
  locale: Locale,
  evaluation: JobEvaluation,
): JobDrawerDetails {
  return {
    criteria: evaluation.criteria.map((criterion, index) => ({
      key: `${criterion.name}-${index}`,
      label: criterion.name,
      kind: criterion.kind,
      met: criterion.met,
      requirement_id: criterion.requirement_id,
      evidence_ids: criterion.evidence_ids ?? [],
      note: criterion.note,
    })),
    evidence: evaluation.evidence.map((item, index) => ({
      id: `ev-${index + 1}`,
      source: item.source,
      label: jobText(
        locale,
        item.source === "posting"
          ? JOB_MESSAGE_KEYS.scoreSourcePosting
          : JOB_MESSAGE_KEYS.scoreSourceProfile,
      ),
      quote: item.quote,
      section: null,
    })),
    tailoring_hint: evaluation.tailoring || null,
    score: evaluation.score,
    evaluated_at: evaluation.updated_at,
    raw_score: evaluation.raw_score,
    model_fit: evaluation.model_fit,
    freshness: evaluation.freshness,
    missing_requirements: evaluation.missing_requirements,
    reasoning: evaluation.reasoning || null,
    v2:
      evaluation.formula_version === 2 && evaluation.assessment
        ? {
            formula_version: evaluation.formula_version,
            score: evaluation.score,
            assessment: evaluation.assessment as ScoreAssessment,
            haircut_multiplier: evaluation.haircut_multiplier,
            age_multiplier: evaluation.age_multiplier,
            tier: evaluation.tier,
            recommendation: evaluation.recommendation,
          }
        : null,
  };
}

/** Honest, localized text for a scoring failure; never a fabricated score. */
export function scoreErrorText(locale: Locale, error: unknown): string {
  if (error instanceof JobsRequestError) {
    if (error.status === 0) {
      return jobText(locale, JOB_MESSAGE_KEYS.scoreErrorNetwork);
    }
    if (error.status === 404) {
      return jobText(locale, JOB_MESSAGE_KEYS.scoreErrorNotFound);
    }
    if (error.status === 422) {
      const detail = typeof error.detail === "string" ? error.detail : "";
      return jobText(
        locale,
        /profile/i.test(detail)
          ? JOB_MESSAGE_KEYS.scoreErrorProfile
          : JOB_MESSAGE_KEYS.scoreErrorModel,
      );
    }
    if (error.status === 503) {
      return jobText(locale, JOB_MESSAGE_KEYS.scoreErrorProvider);
    }
    if (error.status === 502) {
      return jobText(locale, JOB_MESSAGE_KEYS.scoreErrorMalformed);
    }
  }
  return jobText(locale, JOB_MESSAGE_KEYS.scoreErrorGeneric);
}

function DemoPosting({ job, locale }: { job: JobPostingDTO; locale: Locale }) {
  const paragraphs = job.description.split(/\n\s*\n/);
  return (
    <article className="space-y-5 text-base leading-relaxed">
      <div className="flex flex-wrap items-center gap-2 text-sm">
        {job.work_type && (
          <span className="rounded-md bg-accent px-2 py-1 font-medium text-accent-foreground">
            {jobText(locale, `jobs.workType.${job.work_type}`)}
          </span>
        )}
        <bdi className="text-muted-foreground">{job.attribution}</bdi>
      </div>
      {paragraphs.map((text, index) => (
        <p key={index} dir="auto" className={cn("whitespace-pre-line",
          index === 0 && paragraphs.length > 1 && "text-sm text-muted-foreground",
          text.startsWith("Ask before applying —") && "border-s-2 border-primary ps-4 font-medium",
        )}>
          {text}
        </p>
      ))}
    </article>
  );
}

export function JobDrawer({
  readOnly = false,
  publicCheck,
  locale,
  originalFilter,
  ownerId,
  returnFocus = null,
  open: openProp,
  job,
  details,
  busy = false,
  previousJobId,
  nextJobId,
  onOpenJobChange,
  onRowAction,
  onOpenSimilarJob,
  onScore,
  scoreBusy = false,
  profileReadiness = "loading",
  onProfileRetry,
  onEvidenceChanged,
  scoreError = null,
  initialTab = "summary",
  onEditNote,
  feedback,
}: JobDrawerProps) {
  const evidenceTab = React.useRef<HTMLButtonElement>(null);
  const drawerTitle = React.useRef<HTMLHeadingElement>(null);
  const [evidenceTarget, setEvidenceTarget] = React.useState<string | null>(null);
  const desktop = useDesktopViewport();
  const { mode: experienceMode } = useExperience();
  const showShortcuts = !readOnly && experienceMode === "power";
  const drawerText = (key: keyof (typeof drawerCopy)["en"]) => drawerCopy[locale][key];
  const open = openProp ?? job !== null;
  const demoPosting = readOnly && job?.source === DEMO_CATALOG.source;
  const tabs = demoPosting ? (["posting", "evidence"] as const) : (["summary", "match", "posting", "evidence"] as const);
  const displayScore = displayJobScore(details?.score ?? job?.score);
  const copy = jobsLabels(locale);
  const hasExplanation = Boolean(details?.criteria.length || details?.reasoning ||
    details?.evidence.length || details?.missing_requirements?.length);
  const [copiedId, setCopiedId] = React.useState<string | null>(null);
  const [copyState, setCopyState] = React.useState<"idle" | "copied" | "failed">("idle");

  const profileRegion = React.useRef<HTMLElement>(null);
  const profileFocusPending = React.useRef(false);
  React.useEffect(() => {
    if (!open) { profileFocusPending.current = false; return; }
    if (!profileFocusPending.current || profileReadiness === "loading" || scoreBusy) return;
    const region = profileRegion.current;
    if (!region) { profileFocusPending.current = false; return; }
    const active = document.activeElement;
    if (active !== document.body && !region.contains(active)) {
      profileFocusPending.current = false;
      return;
    }
    const target = region.querySelector<HTMLElement>("a[href], button:not(:disabled)");
    if (target) { profileFocusPending.current = false; target.focus(); }
  }, [open, profileReadiness, scoreBusy, busy]);
  const retryProfile = () => {
    profileFocusPending.current = true;
    profileRegion.current?.focus();
    onProfileRetry?.();
  };

  // Single-key shortcuts: a/s/n/i/o/r/u for status (Archive `e` / Block `b`
  // from the original ScoreDrawer have no backend action here), j/k and
  // Arrow keys to move between postings, Escape to close. Ignored while
  // typing in a field or holding a modifier.
  React.useEffect(() => {
    if (!open || job === null || busy) {
      return;
    }
    const onKeyDown = (event: KeyboardEvent) => {
      if (
        event.defaultPrevented ||
        event.metaKey ||
        event.ctrlKey ||
        event.altKey ||
        event.shiftKey
      ) {
        return;
      }
      const target = event.target as HTMLElement | null;
      // Radix owns keys while a menu, note or other modal is above us.
      if (target?.closest?.('[role="menu"]') ||
          (target?.closest?.('[role="dialog"]') && !target.closest('[data-testid="job-drawer"]'))) return;
      const interactive =
        target !== null &&
        (target.isContentEditable ||
          target.closest(
            "button, a, input, select, textarea, [role='button'], [role='link'], [role='checkbox']",
          ) !== null);
      if (interactive && event.key !== "Escape") {
        return;
      }
      if (event.key === "Escape") {
        event.preventDefault();
        onOpenJobChange(null);
        return;
      }
      if (event.key === "ArrowRight" || event.key === "ArrowDown") {
        if (nextJobId) {
          event.preventDefault();
          onOpenJobChange(nextJobId);
        }
        return;
      }
      if (event.key === "ArrowLeft" || event.key === "ArrowUp") {
        if (previousJobId) {
          event.preventDefault();
          onOpenJobChange(previousJobId);
        }
        return;
      }
      const key = event.key.toLowerCase();
      if (key === "j" || key === "k") {
        const targetId = key === "j" ? nextJobId : previousJobId;
        if (targetId) {
          event.preventDefault();
          onOpenJobChange(targetId);
        }
        return;
      }
      const action = ACTION_SHORTCUT_BY_KEY[key];
      if (!readOnly && action) {
        event.preventDefault();
        onRowAction(action, job);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open, job, busy, nextJobId, previousJobId, onOpenJobChange, onRowAction, readOnly]);

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (!next) {
          onOpenJobChange(null);
        }
      }}
    >
      <DialogContent
        className="job-drawer-panel jobs-detail"
        dir={locale === "he" ? "rtl" : "ltr"}
        overlayClassName="job-drawer-overlay"
        showCloseButton={false}
        data-testid="job-drawer"
        data-presentation={desktop ? "side" : "sheet"}
        aria-modal="true"
        aria-busy={busy}
        data-busy={busy ? "true" : "false"}
        onCloseAutoFocus={(event) => {
          event.preventDefault();
          returnFocus?.current?.focus({ preventScroll: true });
        }}
      >
        <DialogDescription className="sr-only">
          {jobText(locale, JOB_MESSAGE_KEYS.drawerDescription)}
        </DialogDescription>

        {busy ? (
          <p
            data-testid="drawer-busy"
            role="status"
            className="border-b border-border px-6 py-2 text-xs text-muted-foreground"
          >
            {jobText(locale, JOB_MESSAGE_KEYS.drawerBusy)}
          </p>
        ) : null}

        <header className="flex shrink-0 items-start gap-3 border-b border-border px-6 pb-5 pt-6">
          <div className="min-w-0 flex-1">
            {job ? (
              <p className="text-sm text-muted-foreground [overflow-wrap:anywhere]">
                <bdi>{job.company}</bdi> · <bdi>{job.location ?? "—"}</bdi> · <bdi>{formatDate(locale, job.posted_at)}</bdi>
                {demoPosting ? null : <> · <SourceCredit source={job.source} url={job.url} /></>}
                {job.closed ? <> · {jobText(locale, "jobs.closedAtSource")}</> : null}
              </p>
            ) : null}
            <DialogTitle ref={drawerTitle} tabIndex={-1} className="mt-1.5 text-balance [overflow-wrap:anywhere] text-2xl font-semibold leading-tight tracking-tight text-foreground">
              <bdi>{job?.title ?? ""}</bdi>
            </DialogTitle>
          </div>
              <div className="flex shrink-0 items-center gap-1">
                {!demoPosting && <Button variant="ghost"
                  type="button"
                  data-testid="drawer-copy-summary"
                  data-touch-target="44"
                  className={cn(
                    TOUCH_TARGET_CLASS,
                    "inline-flex items-center justify-center rounded-md text-muted-foreground transition hover:bg-muted hover:text-foreground",
                  )}
                  aria-label={jobText(locale, JOB_MESSAGE_KEYS.drawerCopySummary)}
                  disabled={!job}
                  onClick={async () => {
                    if (!job) {
                      return;
                    }
                    setCopiedId(job.id);
                    try {
                      await navigator.clipboard.writeText(
                        copySummary(job, details, displayScore, locale),
                      );
                      setCopyState("copied");
                    } catch {
                      setCopyState("failed");
                    }
                  }}
                >
                  {copyState === "copied" && copiedId === job?.id ? <Check className="size-4" aria-hidden /> : <ClipboardCopy className="size-4" aria-hidden />}
                </Button>}
                <Button variant="ghost"
                  type="button"
                  data-testid="drawer-previous"
                  data-touch-target="44"
                  className={cn(
                    TOUCH_TARGET_CLASS,
                    "inline-flex items-center justify-center rounded-md text-muted-foreground transition hover:bg-muted hover:text-foreground",
                  )}
                  aria-label={jobText(locale, JOB_MESSAGE_KEYS.drawerPrevious)}
                  disabled={previousJobId === null}
                  onClick={() => previousJobId && onOpenJobChange(previousJobId)}
                >
                  <ChevronUp aria-hidden="true" />
                </Button>
                <Button variant="ghost"
                  type="button"
                  data-testid="drawer-next"
                  data-touch-target="44"
                  className={cn(
                    TOUCH_TARGET_CLASS,
                    "inline-flex items-center justify-center rounded-md text-muted-foreground transition hover:bg-muted hover:text-foreground",
                  )}
                  aria-label={jobText(locale, JOB_MESSAGE_KEYS.drawerNext)}
                  disabled={nextJobId === null}
                  onClick={() => nextJobId && onOpenJobChange(nextJobId)}
                >
                  <ChevronDown aria-hidden="true" />
                </Button>
                <Button variant="ghost"
                  type="button"
                  data-testid="drawer-close"
                  data-touch-target="44"
                  className={cn(
                    TOUCH_TARGET_CLASS,
                    "inline-flex items-center justify-center rounded-md text-muted-foreground transition hover:bg-muted hover:text-foreground",
                  )}
                  aria-label={jobText(locale, JOB_MESSAGE_KEYS.drawerClose)}
                  onClick={() => onOpenJobChange(null)}
                >
                  <XIcon className="size-4" />
                </Button>
              </div>
        </header>

        {job ? (
          <>
            <Tabs key={demoPosting ? job.id : initialTab} defaultValue={demoPosting ? "posting" : initialTab}
              dir={locale === "he" ? "rtl" : "ltr"} className="min-h-0 flex-1 gap-0 overflow-hidden">
              <TabsList
                variant="line"
                aria-label={jobText(locale, JOB_MESSAGE_KEYS.drawerDescription)}
                className="mx-6 mt-3 w-[calc(100%-3rem)] shrink-0"
              >
                {tabs.map((tab) => (
                  <TabsTrigger key={tab} value={tab} ref={tab === "evidence" ? evidenceTab : undefined} className="min-h-11 sm:min-h-8">
                    {drawerText(`drawer.tabs.${tab}`)}
                  </TabsTrigger>
                ))}
              </TabsList>
            <div className="jobs-detail-body min-h-0 flex-1 overflow-y-auto px-6 py-6">
              <TabsContent value="summary" className="space-y-6">
              <div className="flex items-start gap-6">
                {displayScore !== null ? (
                  <div className="shrink-0 pt-1">
                    <TierRing locale={locale} score={displayScore} size={96} stroke={4} />
                  </div>
                ) : null}
                <div className="flex min-w-0 flex-1 flex-col gap-2">
                  {displayScore === null ? (
                    <p data-testid="drawer-unscored" className="text-sm text-muted-foreground">
                      {jobText(locale, JOB_MESSAGE_KEYS.drawerUnscored)}
                    </p>
                  ) : (
                    <p
                      data-testid="drawer-evaluation"
                      className="text-sm font-medium text-foreground"
                    >
                      {jobText(locale, JOB_MESSAGE_KEYS.drawerFit, {
                        score: Math.round(displayScore),
                      })}
                      <span className="ms-2 text-xs font-normal text-muted-foreground">
                        {tierLabel(displayScore, locale)}
                      </span>
                    </p>
                  )}

                  {details?.raw_score !== undefined && details.raw_score !== null ? (
                    <p data-testid="drawer-raw-score" className="text-xs text-muted-foreground">
                      {jobText(locale, JOB_MESSAGE_KEYS.scoreRaw, {
                        score: Math.round(details.raw_score),
                      })}
                    </p>
                  ) : null}
                  {details?.freshness !== undefined && details.freshness !== null ? (
                    <p data-testid="drawer-freshness" className="text-xs text-muted-foreground">
                      {jobText(locale, JOB_MESSAGE_KEYS.scoreFreshness, {
                        score: Math.round(details.freshness),
                      })}
                    </p>
                  ) : null}
                </div>
              </div>

              {!readOnly && open && !busy && !job.archived && ["open", "saved", "applied", "interview"].includes(job.action) ? (
                <div className="jobs-reply">
                  <ReplySuggestion
                    ownerId={ownerId}
                    key={job.id + ":" + job.action}
                    locale={locale}
                    job={job}
                    onConfirm={(action, selected = job, expected) => {
                      onRowAction(action, selected, expected);
                      onOpenJobChange(null);
                    }}
                  />
                </div>
              ) : null}

              {details === null && job.score !== null ? (
                <p data-testid="drawer-details-unavailable" className="text-sm text-muted-foreground">
                  {jobText(locale, JOB_MESSAGE_KEYS.detailsUnavailable)}
                </p>
              ) : null}

              {isDealbreaker(details) ? (
                <div
                  data-testid="drawer-dealbreaker"
                  role="status"
                  aria-live="polite"
                  className="rounded-lg border border-destructive/40 bg-destructive/10 p-3 text-sm"
                >
                  <p className="font-medium text-destructive">
                    {jobText(locale, JOB_MESSAGE_KEYS.drawerDealbreakerTitle)}
                  </p>
                  <p className="mt-1 text-xs text-muted-foreground">
                    {jobText(locale, JOB_MESSAGE_KEYS.drawerDealbreakerCopy, {
                      missing: (details?.missing_requirements ?? []).join(", "),
                    })}
                  </p>
                </div>
              ) : null}

              {details?.tailoring_hint ? (
                <section className="rounded-lg border border-border bg-card p-4">
                  <SectionLabel>{jobText(locale, JOB_MESSAGE_KEYS.drawerTailoring)}</SectionLabel>
                  <AiLabel locale={locale} />
                  <p className="mt-1.5 text-sm leading-relaxed text-foreground">
                    {details.tailoring_hint}
                  </p>
                </section>
              ) : null}
              {!readOnly && !job.closed && (onScore || scoreError) ? (
                <section
                  ref={profileRegion}
                  tabIndex={-1}
                  aria-label={jobText(locale, JOB_MESSAGE_KEYS.scoreAction)}
                  data-testid="drawer-live-score"
                  className="rounded-lg border border-dashed border-border bg-card/50 p-4"
                >
                  <div className="flex items-center justify-between gap-3">
                    <SectionLabel>{jobText(locale, JOB_MESSAGE_KEYS.scoreAction)}</SectionLabel>
                    {onScore && !busy && profileReadiness === "missing" ? (
                      <Button asChild className="h-auto min-h-11 whitespace-normal">
                        <Link href={localePath(locale, "/onboarding")}>{t(locale, "home.profile.add")}</Link>
                      </Button>
                    ) : onScore && profileReadiness === "unavailable" ? (
                      <Button type="button" variant="outline" disabled={busy || !onProfileRetry} onClick={retryProfile}
                        className="h-auto min-h-11 whitespace-normal">
                        {t(locale, "home.profile.retry")}
                      </Button>
                    ) : onScore ? (
                      <Button
                        type="button" variant="outline"
                        data-testid="drawer-score" data-touch-target="44"
                        className={cn(TOUCH_TARGET_CLASS, "h-auto whitespace-normal")}
                        aria-busy={scoreBusy || profileReadiness === "loading"}
                        disabled={scoreBusy || busy || profileReadiness !== "ready"}
                        onClick={() => {
                          if (job && profileReadiness === "ready") {
                            profileFocusPending.current = true;
                            // Keep focus on a stable node while the action may
                            // be replaced by Add profile or Retry inside Dialog.
                            profileRegion.current?.focus();
                            onScore(job.id);
                          }
                        }}
                      >
                        {profileReadiness === "loading" ? t(locale, "home.profile.loading")
                          : scoreBusy ? jobText(locale, JOB_MESSAGE_KEYS.scoreBusy)
                          : jobText(locale, displayScore === null ? JOB_MESSAGE_KEYS.scoreAction : JOB_MESSAGE_KEYS.scoreRescore)}
                      </Button>
                    ) : null}
                  </div>
                  {scoreError ? (
                    <p
                      data-testid="drawer-score-error"
                      role="alert"
                      className="mt-2 text-sm text-destructive"
                    >
                      {scoreError}
                    </p>
                  ) : null}
                </section>
              ) : null}

              </TabsContent>
              <TabsContent value="match" className="space-y-6">
                <DecisionPanel key={job.id} job={job} details={details} locale={locale} originalFilter={originalFilter} publicCheck={publicCheck}
                  onOpenComparedJob={(id) => {
                    drawerTitle.current?.focus({ preventScroll: true });
                    onOpenJobChange(id);
                  }} />
                <section className="jobs-why" aria-label={copy.explanation}>
                  <div>
                    <ScoreBadge locale={locale} score={displayScore} />
                    {displayScore !== null ? <span>{tierLabel(displayScore, locale)}</span> : null}
                  </div>
                  {details?.freshness != null ? (
                    <p>{jobText(locale, JOB_MESSAGE_KEYS.scoreFreshness, { score: Math.round(details.freshness) })}</p>
                  ) : null}
                  {!busy && displayScore !== null && !hasExplanation ? (
                    <p data-testid="drawer-details-unavailable">
                      {details ? copy.noReason : jobText(locale, JOB_MESSAGE_KEYS.detailsUnavailable)}
                    </p>
                  ) : null}
                </section>
                {details && (details.reasoning || details.criteria.length > 0) ? <AiLabel locale={locale} /> : null}
                {details?.reasoning ? (
                  <section>
                    <SectionLabel>{copy.explanation}</SectionLabel>
                    <p className="mt-2 text-sm leading-relaxed">{details.reasoning}</p>
                  </section>
                ) : null}
                {details && (details.criteria.length > 0 || details.v2 || details.evaluated_at) ? <section aria-label={jobText(locale, JOB_MESSAGE_KEYS.drawerCriteria)}>
                  <SectionLabel>{jobText(locale, JOB_MESSAGE_KEYS.drawerCriteria)}</SectionLabel>
                  <ScoreBreakdown
                    criteria={details.criteria}
                    evaluatedAt={details.evaluated_at}
                    onViewEvidence={(id) => {
                      setEvidenceTarget(id);
                      evidenceTab.current?.click();
                      evidenceTab.current?.focus();
                    }}
                    v2={details.v2 ?? null}
                    evidence={details.evidence}
                    locale={locale}
                  />
                </section> : null}
                {/* The server supplies independent quotes, not a relationship
                    between specific criteria and a candidate's evidence. */}
                {(["posting", "profile"] as const).map((source) => {
                  const label = jobText(locale, source === "posting" ? JOB_MESSAGE_KEYS.scoreSourcePosting : JOB_MESSAGE_KEYS.scoreSourceProfile);
                  const quote = details?.evidence.find((item) => item.label === label && item.quote.trim());
                  return quote ? (
                    <section key={source} className="jobs-source">
                      <SectionLabel>{copy[source]}</SectionLabel>
                      <blockquote dir="auto">{quote.quote}</blockquote>
                    </section>
                  ) : null;
                })}
                {details?.missing_requirements && details.missing_requirements.length > 0 ? (
                  <section
                    data-testid="drawer-missing"
                    aria-label={jobText(locale, JOB_MESSAGE_KEYS.scoreMissing)}
                  >
                    <SectionLabel>{copy.clarify}</SectionLabel>
                    <ul className="mt-2 list-disc space-y-1 ps-5 text-sm">
                      {details.missing_requirements.map((requirement) => (
                        <li key={requirement}>{requirement}</li>
                      ))}
                    </ul>
                  </section>
                ) : null}
              </TabsContent>

              <TabsContent value="posting" className="space-y-6">
                {demoPosting ? <DemoPosting job={job} locale={locale} /> : <>
                <p className="whitespace-pre-line text-sm leading-relaxed text-foreground/90 [overflow-wrap:anywhere]" dir="auto">{job.description}</p>

              {job.duplicate ? (
                <div
                  data-testid="drawer-duplicate"
                  className="rounded-lg border border-border bg-muted/40 p-3 text-sm"
                >
                  <p>
                    {jobText(locale, JOB_MESSAGE_KEYS.drawerDuplicate, {
                      percent: Math.round(job.duplicate.similarity * 100),
                    })}
                  </p>
                  <p className="text-xs text-muted-foreground">
                    {jobText(locale, JOB_MESSAGE_KEYS.drawerDuplicateOf, {
                      id: job.duplicate.duplicate_of,
                    })}
                  </p>
                </div>
              ) : null}
              {details?.similar !== undefined ? (
                details.similar.length > 0 ? (
                  <SimilarJobs
                    job={job}
                    pool={details.similar}
                    locale={locale}
                    onOpen={(similar) => (onOpenSimilarJob ?? onOpenJobChange)(similar.id)}
                  />
                ) : (
                  <section
                    data-testid="drawer-similar"
                    aria-label={jobText(locale, JOB_MESSAGE_KEYS.drawerSimilar)}
                  >
                    <SectionLabel>{jobText(locale, JOB_MESSAGE_KEYS.drawerSimilar)}</SectionLabel>
                    <p className="mt-2 text-sm">
                      {jobText(locale, JOB_MESSAGE_KEYS.drawerNoSimilar)}
                    </p>
                  </section>
                )
              ) : null}

              <section className="rounded-lg border border-border bg-muted/30 p-4">
                <SectionLabel>{jobText(locale, JOB_MESSAGE_KEYS.columnsSource)}</SectionLabel>
                <p className="mt-1.5 break-words text-sm text-muted-foreground">
                  <SourceCredit source={job.source} url={job.url} />
                  {job.attribution && job.attribution !== sourceName(job.source)
                    ? ` · ${job.attribution}`
                    : ""}
                </p>
                {postingLink(job.source, job.url) && <a
                  data-open-original
                  data-touch-target="44"
                  className={cn(TOUCH_TARGET_CLASS, "mt-2 inline-flex items-center text-sm underline")}
                  href={job.url}
                  target="_blank"
                  rel={linkRel(job.url)}
                >
                  <ExternalLink className="size-4" aria-hidden="true" />{jobText(locale, JOB_MESSAGE_KEYS.original)}
                </a>}
              </section>
                </>}
              </TabsContent>

              <TabsContent value="evidence" className="space-y-6">
                {publicCheck && <PublicJobEvidence card={publicCheck} locale={locale} linkSources={!demoPosting} />}
                <RequirementEvidence key={JSON.stringify([ownerId, job.id])} job={job.id} locale={locale} readOnly={readOnly}
                  onChanged={onEvidenceChanged} focusRequirement={evidenceTarget} />
                {details && details.evidence.length > 0 && (
                  <section aria-label={drawerText("drawer.scoreEvidence")}>
                    <SectionLabel>{drawerText("drawer.scoreEvidence")}</SectionLabel>
                    <ul className="mt-2 flex flex-col gap-3">
                      {details.evidence.map((item) => (
                        <li key={item.id} data-testid="drawer-evidence" className="text-sm [overflow-wrap:anywhere]">
                          <p className="text-xs font-medium text-muted-foreground">
                            <bdi>{item.label}</bdi>{item.section && <> · <bdi>{item.section}</bdi></>}
                          </p>
                          <blockquote dir="auto" className="mt-1 border-s-2 border-border ps-3 leading-relaxed">
                            {item.quote}
                          </blockquote>
                        </li>
                      ))}
                    </ul>
                  </section>
                )}
              </TabsContent>
            </div>
            </Tabs>

            <footer className="shrink-0 border-t border-border bg-background px-4 py-3">
              {feedback}
              {copyState !== "idle" && copiedId === job.id ? (
                <p
                  data-testid="drawer-copy-status"
                  role="status"
                  aria-live="polite"
                  className="mb-2 text-xs text-muted-foreground"
                >
                  {copyState === "copied"
                    ? jobText(locale, JOB_MESSAGE_KEYS.drawerCopySummaryDone)
                    : jobText(locale, JOB_MESSAGE_KEYS.drawerCopySummaryFailed)}
                </p>
              ) : null}
              {!readOnly && <div className="flex flex-wrap gap-2">
                {(["saved", "applied", "skipped"] as const).map((action) => {
                  const shortcut = ACTION_SHORTCUTS[action];
                  return (
                    <Button variant={action === "applied" ? "default" : "outline"}
                      key={action}
                      type="button"
                      data-job-action={action}
                      data-touch-target="44"
                      aria-label={jobText(locale, `jobs.actions.${action}`)}
                      aria-pressed={job.action === action}
                      disabled={busy}
                      className={cn(
                        TOUCH_TARGET_CLASS,
                        "inline-flex items-center justify-center gap-1.5 rounded-md border px-2 text-xs font-medium transition active:translate-y-px",
                        action === "applied" &&
                          "border-primary bg-primary text-primary-foreground hover:bg-primary/90",
                        action !== "applied" &&
                          "border-border bg-card text-foreground hover:bg-muted",
                      )}
                      onClick={() => onRowAction(action, job)}
                    >
                      <span>{jobText(locale, `jobs.actions.${action}`)}</span>
                      {showShortcuts && shortcut ? (
                        <Kbd aria-hidden="true">{shortcut}</Kbd>
                      ) : null}
                    </Button>
                  );
                })}
                <DropdownMenu dir={locale === "he" ? "rtl" : "ltr"}>
                  <DropdownMenuTrigger asChild>
                    <Button variant="ghost"
                      type="button"
                      data-touch-target="44"
                      disabled={busy}
                      aria-label={drawerText("drawer.moreActions")}
                      className={cn(TOUCH_TARGET_CLASS, "inline-flex items-center justify-center gap-1 rounded-md border border-border bg-card px-3 text-xs font-medium hover:bg-muted")}
                    >
                      {drawerText("drawer.moreActions")}
                      <ChevronDown aria-hidden="true" className="size-4" />
                    </Button>
                  </DropdownMenuTrigger>
                  <DropdownMenuContent align="end" className="jobs-row-menu">
                    <DropdownMenuRadioGroup value={job.action}>
                    {(["open", "interview", "offer", "rejected"] as const).map((action) => (
                      <DropdownMenuRadioItem
                        key={action}
                        data-job-action={action}
                        value={action}
                        disabled={busy}
                        className={action === "rejected" ? "text-destructive" : undefined}
                        onSelect={() => onRowAction(action, job)}
                      >
                        {jobText(locale, `jobs.actions.${action}`)}
                      </DropdownMenuRadioItem>
                    ))}
                    </DropdownMenuRadioGroup>
                  </DropdownMenuContent>
                </DropdownMenu>
                {onEditNote ? (
                  <Button type="button" variant="ghost" data-testid="jobs-edit-note" disabled={busy}
                    onClick={(event) => onEditNote(job, event.currentTarget)}>
                    <NotebookPen aria-hidden="true" />{jobText(locale, "applications.editNote")}
                  </Button>
                ) : null}
              </div>}
              {showShortcuts ? (
              <div
                data-testid="drawer-shortcuts"
                className="mt-2 hidden items-center gap-x-1 text-[0.68rem] uppercase tracking-[0.12em] text-muted-foreground sm:flex"
                aria-label={`${jobText(locale, JOB_MESSAGE_KEYS.drawerPrevious)} / ${jobText(
                  locale,
                  JOB_MESSAGE_KEYS.drawerNext,
                )}`}
              >
                <Kbd>←</Kbd>
                <span aria-hidden="true">/</span>
                <Kbd>→</Kbd>
                <span aria-hidden="true" className="mx-1">
                  ·
                </span>
                <Kbd>j</Kbd>
                <span aria-hidden="true">/</span>
                <Kbd>k</Kbd>
                <span aria-hidden="true" className="mx-1">
                  ·
                </span>
                <Kbd>a</Kbd>
                <span>{jobText(locale, "jobs.actions.applied")}</span>
                <span aria-hidden="true" className="mx-1">
                  ·
                </span>
                <Kbd>s</Kbd>
                <span>{jobText(locale, "jobs.actions.skipped")}</span>
                <span aria-hidden="true" className="mx-1">
                  ·
                </span>
                <Kbd>n</Kbd>
                <span>{jobText(locale, "jobs.actions.saved")}</span>
                <span aria-hidden="true" className="mx-1">
                  ·
                </span>
                <Kbd>i</Kbd>
                <span>{jobText(locale, "jobs.actions.interview")}</span>
                <span aria-hidden="true" className="mx-1">
                  ·
                </span>
                <Kbd>o</Kbd>
                <span>{jobText(locale, "jobs.actions.offer")}</span>
                <span aria-hidden="true" className="mx-1">
                  ·
                </span>
                <Kbd>r</Kbd>
                <span>{jobText(locale, "jobs.actions.rejected")}</span>
                <span aria-hidden="true" className="mx-1">
                  ·
                </span>
                <Kbd>u</Kbd>
                <span>{jobText(locale, "jobs.actions.open")}</span>
                <span aria-hidden="true" className="mx-1">
                  ·
                </span>
                <Kbd>esc</Kbd>
                <span>{jobText(locale, JOB_MESSAGE_KEYS.drawerClose)}</span>
              </div>
              ) : null}
            </footer>
          </>
        ) : null}
      </DialogContent>
    </Dialog>
  );
}

function SectionLabel({ children }: { children: React.ReactNode }) {
  return (
    <h3 className="text-[0.68rem] font-medium uppercase tracking-[0.16em] text-muted-foreground">
      {children}
    </h3>
  );
}

/** Shortcut chip; fixed min width keeps single letters aligned. */
function Kbd({
  children,
  className,
  ...props
}: React.ComponentPropsWithoutRef<"kbd">) {
  return (
    <kbd
      className={cn(
        "inline-flex min-w-[1.4em] items-center justify-center rounded-[3px] border border-foreground/20 bg-background/70 px-[0.4em] py-[0.08em] font-mono text-[0.78em] text-foreground/75 shadow-[0_1px_0_rgb(0_0_0_/_0.04)]",
        className,
      )}
      {...props}
    >
      {children}
    </kbd>
  );
}
