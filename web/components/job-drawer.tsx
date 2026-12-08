"use client";

import * as React from "react";
import { Dialog as DialogPrimitive } from "radix-ui";
import { XIcon } from "lucide-react";

import { t, type Locale, type MessageKey } from "@/i18n";
import {
  JobsRequestError,
  type JobAction,
  type JobEvaluation,
  type JobPostingDTO,
} from "@/lib/jobs-api";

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
  raw_score?: number | null;
  freshness?: number | null;
  missing_requirements?: string[];
  reasoning?: string | null;
}

export interface JobCriterion {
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
  label: string;
  quote: string;
  section: string | null;
}

export interface JobDrawerProps {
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
  onRowAction: (action: JobAction, job: JobPostingDTO) => void;
  /** Similar postings may fall outside the current filter. */
  onOpenSimilarJob?: (id: string) => void;
  /** Request a real score for the open posting. */
  onScore?: (jobId: string) => void;
  scoreBusy?: boolean;
  /** Resolved, honest failure text from the scoring endpoint. */
  scoreError?: string | null;
}

export const JOB_ACTIONS: readonly JobAction[] = [
  "open",
  "saved",
  "applied",
  "interview",
  "offer",
  "rejected",
  "skipped",
];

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

function useDesktopViewport() {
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
      met: criterion.met,
      evidence_ids: [],
      note: criterion.note,
    })),
    evidence: evaluation.evidence.map((item, index) => ({
      id: `ev-${index + 1}`,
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
    raw_score: evaluation.raw_score,
    freshness: evaluation.freshness,
    missing_requirements: evaluation.missing_requirements,
    reasoning: evaluation.reasoning || null,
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

export function JobDrawer({
  locale,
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
  scoreError = null,
}: JobDrawerProps) {
  const desktop = useDesktopViewport();
  const open = openProp ?? job !== null;
  const displayScore = details?.score ?? job?.score ?? null;

  return (
    <DialogPrimitive.Root
      open={open}
      onOpenChange={(next) => {
        if (!next) {
          onOpenJobChange(null);
        }
      }}
    >
      <DialogPrimitive.Portal>
        <DialogPrimitive.Overlay className="fixed inset-0 z-50 bg-black/40" />
        <DialogPrimitive.Content
          data-testid="job-drawer"
          data-presentation={desktop ? "side" : "sheet"}
          aria-modal="true"
          aria-busy={busy}
          data-busy={busy ? "true" : "false"}
          onCloseAutoFocus={(event) => {
            event.preventDefault();
            returnFocus?.current?.focus();
          }}
          className={
            desktop
              ? "fixed inset-y-0 end-0 z-50 flex w-full max-w-xl flex-col overflow-y-auto bg-background p-4 shadow-xl outline-none"
              : "fixed inset-x-0 bottom-0 z-50 flex max-h-[85vh] flex-col overflow-y-auto rounded-t-xl bg-background p-4 shadow-xl outline-none"
          }
        >
          {busy ? (
            <p data-testid="drawer-busy" role="status" className="text-xs">
              {jobText(locale, JOB_MESSAGE_KEYS.drawerBusy)}
            </p>
          ) : null}
          <DialogPrimitive.Title className="text-base font-medium">
            {job?.title ?? ""}
          </DialogPrimitive.Title>
          <DialogPrimitive.Description className="sr-only">
            {jobText(locale, JOB_MESSAGE_KEYS.drawerDescription)}
          </DialogPrimitive.Description>

          {job ? (
            <div className="flex min-h-0 flex-1 flex-col gap-4">
              <div className="flex items-start justify-between gap-2">
                <div className="text-sm text-muted-foreground">
                  <p>{job.company}</p>
                  <p>{job.location ?? "—"}</p>
                  <p>
                    {job.source}
                    {job.attribution && job.attribution !== job.source
                      ? ` · ${job.attribution}`
                      : ""}
                  </p>
                  <p>{formatDate(locale, job.posted_at)}</p>
                </div>
                <div className="flex items-center gap-1">
                  <button
                    type="button"
                    data-testid="drawer-previous"
                    data-touch-target="44"
                    className={TOUCH_TARGET_CLASS}
                    aria-label={jobText(locale, JOB_MESSAGE_KEYS.drawerPrevious)}
                    disabled={previousJobId === null}
                    onClick={() => previousJobId && onOpenJobChange(previousJobId)}
                  >
                    ‹
                  </button>
                  <button
                    type="button"
                    data-testid="drawer-next"
                    data-touch-target="44"
                    className={TOUCH_TARGET_CLASS}
                    aria-label={jobText(locale, JOB_MESSAGE_KEYS.drawerNext)}
                    disabled={nextJobId === null}
                    onClick={() => nextJobId && onOpenJobChange(nextJobId)}
                  >
                    ›
                  </button>
                  <button
                    type="button"
                    data-testid="drawer-close"
                    data-touch-target="44"
                    className={TOUCH_TARGET_CLASS}
                    aria-label={jobText(locale, JOB_MESSAGE_KEYS.drawerClose)}
                    onClick={() => onOpenJobChange(null)}
                  >
                    <XIcon />
                  </button>
                </div>
              </div>

              <p className="text-sm">{job.description}</p>

              <div className="flex flex-wrap items-center gap-2">
                {displayScore === null ? (
                  <p data-testid="drawer-unscored" className="text-sm">
                    {jobText(locale, JOB_MESSAGE_KEYS.drawerUnscored)}
                  </p>
                ) : (
                  <p data-testid="drawer-evaluation" className="text-sm font-medium">
                    {jobText(locale, JOB_MESSAGE_KEYS.drawerFit, {
                      score: Math.round(displayScore),
                    })}
                  </p>
                )}
                {onScore ? (
                  <button
                    type="button"
                    data-testid="drawer-score"
                    data-touch-target="44"
                    className={TOUCH_TARGET_CLASS}
                    aria-busy={scoreBusy}
                    disabled={scoreBusy || busy}
                    onClick={() => job && onScore(job.id)}
                  >
                    {scoreBusy
                      ? jobText(locale, JOB_MESSAGE_KEYS.scoreBusy)
                      : jobText(
                          locale,
                          displayScore === null
                            ? JOB_MESSAGE_KEYS.scoreAction
                            : JOB_MESSAGE_KEYS.scoreRescore,
                        )}
                  </button>
                ) : null}
              </div>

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

              {scoreError ? (
                <p data-testid="drawer-score-error" role="alert" className="text-sm">
                  {scoreError}
                </p>
              ) : null}

              {job.duplicate ? (
                <div data-testid="drawer-duplicate" className="flex flex-col gap-1 text-sm">
                  <p>
                    {jobText(locale, JOB_MESSAGE_KEYS.drawerDuplicate, {
                      percent: Math.round(job.duplicate.similarity * 100),
                    })}
                  </p>
                  <p>
                    {jobText(locale, JOB_MESSAGE_KEYS.drawerDuplicateOf, {
                      id: job.duplicate.duplicate_of,
                    })}
                  </p>
                </div>
              ) : null}

              <a
                data-open-original
                data-touch-target="44"
                className={`${TOUCH_TARGET_CLASS} inline-flex items-center underline`}
                href={job.url}
                target="_blank"
                rel="noopener noreferrer"
              >
                {jobText(locale, JOB_MESSAGE_KEYS.original)}
              </a>

              <section aria-label={jobText(locale, JOB_MESSAGE_KEYS.drawerCriteria)}>
                <h3 className="text-sm font-medium">
                  {jobText(locale, JOB_MESSAGE_KEYS.drawerCriteria)}
                </h3>
                {details === null && job.score !== null ? (
                  <p data-testid="drawer-details-unavailable" className="text-sm">
                    {jobText(locale, JOB_MESSAGE_KEYS.detailsUnavailable)}
                  </p>
                ) : null}
                {details && details.criteria.length > 0 ? (
                  <ul className="flex flex-col gap-2">
                    {details.criteria.map((criterion) => {
                      const missing = criterion.evidence_ids.length === 0 && !criterion.note;
                      const metState =
                        criterion.met === null
                          ? JOB_MESSAGE_KEYS.criterionUnknown
                          : criterion.met
                            ? JOB_MESSAGE_KEYS.criterionMet
                            : JOB_MESSAGE_KEYS.criterionNotMet;
                      return (
                        <li
                          key={criterion.key}
                          data-testid="drawer-criterion"
                          data-missing={missing ? "true" : "false"}
                          data-met={criterion.met === null ? "unknown" : String(criterion.met)}
                          className="text-sm"
                        >
                          <span>{criterion.label}</span>{" "}
                          {criterion.score !== undefined && criterion.weight !== undefined ? (
                            <span className="text-muted-foreground">
                              {jobText(locale, JOB_MESSAGE_KEYS.drawerWeight, {
                                score: criterion.score,
                                weight: criterion.weight,
                              })}
                            </span>
                          ) : null}{" "}
                          <span className="text-xs">{jobText(locale, metState)}</span>
                          {criterion.note ? (
                            <span className="block text-xs">{criterion.note}</span>
                          ) : (
                            <span className="block text-xs">
                              {missing
                                ? jobText(locale, JOB_MESSAGE_KEYS.drawerMissingEvidence)
                                : jobText(locale, JOB_MESSAGE_KEYS.drawerEvidence)}
                            </span>
                          )}
                        </li>
                      );
                    })}
                  </ul>
                ) : details !== null && details.score === undefined ? (
                  <p className="text-sm">{jobText(locale, JOB_MESSAGE_KEYS.drawerUnscored)}</p>
                ) : null}
              </section>

              {details !== null ? (
              <section aria-label={jobText(locale, JOB_MESSAGE_KEYS.drawerEvidence)}>
                <h3 className="text-sm font-medium">
                  {jobText(locale, JOB_MESSAGE_KEYS.drawerEvidence)}
                </h3>
                {(details?.evidence ?? []).length > 0 ? (
                  <ul className="flex flex-col gap-2">
                    {(details?.evidence ?? []).map((item) => (
                      <li key={item.id} data-testid="drawer-evidence" className="text-sm">
                        <p className="text-xs font-medium">
                          {item.label}
                          {item.section ? ` · ${item.section}` : ""}
                        </p>
                        <blockquote>{item.quote}</blockquote>
                      </li>
                    ))}
                  </ul>
                ) : (
                  <p className="text-sm">{jobText(locale, JOB_MESSAGE_KEYS.drawerMissingEvidence)}</p>
                )}
              </section>
              ) : null}

              {details?.missing_requirements && details.missing_requirements.length > 0 ? (
                <section data-testid="drawer-missing" aria-label={jobText(locale, JOB_MESSAGE_KEYS.scoreMissing)}>
                  <h3 className="text-sm font-medium">
                    {jobText(locale, JOB_MESSAGE_KEYS.scoreMissing)}
                  </h3>
                  <ul className="list-disc ps-4 text-sm">
                    {details.missing_requirements.map((requirement) => (
                      <li key={requirement}>{requirement}</li>
                    ))}
                  </ul>
                </section>
              ) : null}

              {details?.reasoning ? (
                <section>
                  <h3 className="text-sm font-medium">
                    {jobText(locale, JOB_MESSAGE_KEYS.scoreReasoning)}
                  </h3>
                  <p className="text-sm">{details.reasoning}</p>
                </section>
              ) : null}

              {details?.tailoring_hint ? (
                <section>
                  <h3 className="text-sm font-medium">
                    {jobText(locale, JOB_MESSAGE_KEYS.drawerTailoring)}
                  </h3>
                  <p className="text-sm">{details.tailoring_hint}</p>
                </section>
              ) : null}

              {details?.similar !== undefined ? (
              <section
                data-testid="drawer-similar"
                aria-label={jobText(locale, JOB_MESSAGE_KEYS.drawerSimilar)}
              >
                <h3 className="text-sm font-medium">
                  {jobText(locale, JOB_MESSAGE_KEYS.drawerSimilar)}
                </h3>
                {details.similar.length > 0 ? (
                  <ul>
                    {details.similar.map((similar) => (
                      <li key={similar.id}>
                        <button
                          type="button"
                          data-similar-job={similar.id}
                          className={`${TOUCH_TARGET_CLASS} text-start underline`}
                          onClick={() => (onOpenSimilarJob ?? onOpenJobChange)(similar.id)}
                        >
                          {similar.title}
                        </button>
                      </li>
                    ))}
                  </ul>
                ) : (
                  <p className="text-sm">{jobText(locale, JOB_MESSAGE_KEYS.drawerNoSimilar)}</p>
                )}
              </section>
              ) : null}

              <div className="flex flex-wrap gap-2">
                {JOB_ACTIONS.map((action) => (
                  <button
                    key={action}
                    type="button"
                    data-job-action={action}
                    data-touch-target="44"
                    aria-pressed={job.action === action}
                    disabled={busy}
                    className={TOUCH_TARGET_CLASS}
                    onClick={() => onRowAction(action, job)}
                  >
                    {jobText(locale, `jobs.actions.${action}`)}
                  </button>
                ))}
              </div>
            </div>
          ) : null}
        </DialogPrimitive.Content>
      </DialogPrimitive.Portal>
    </DialogPrimitive.Root>
  );
}
