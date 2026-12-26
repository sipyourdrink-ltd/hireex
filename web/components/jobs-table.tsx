"use client";

import * as React from "react";
import type { ProfileReadiness } from "@/lib/profile-readiness";
import { usePathname, useRouter, useSearchParams } from "next/navigation";

import { ArrowDown, ArrowUp, Bookmark, ChevronRight, ChevronsUpDown, Ellipsis, ExternalLink, CornerDownRight } from "lucide-react";

import { useTable, type ColumnDef, type RowSelectionState, type SortingState } from "@tanstack/react-table";
import { AiLabel } from "@/components/ai-label";
import { DataGrid, DataGridContainer, dataGridFeatures, type DataGridFeatures } from "@/components/reui/data-grid/data-grid";
import {
  DataGridTableBase, DataGridTableHead, DataGridTableHeadRow, DataGridTableHeadRowCell,
  DataGridTableBody, DataGridTableBodyRow, DataGridTableBodyRowCell,
} from "@/components/reui/data-grid/data-grid-table";
import { Checkbox } from "@/components/ui/checkbox";

import type { Locale } from "@/i18n";
import {
  jobFilterFromSearchParams,
  type JobFilter,
} from "@/lib/job-filters";
import { getJobDetail } from "@/lib/jobs-api";
import { jobsLabels, displayJobScore } from "@/lib/jobs-refinement";
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from "@/components/ui/tooltip";
import type { JobAction, JobPostingDTO, JobSelection, JobSort, ReviewedJobState, SortDirection } from "@/lib/jobs-api";
import { ActiveFilterChips, clearAllFilterParams, type JobsFilterControls } from "@/components/active-filter-chips";
import { DupBadge } from "@/components/dup-badge";
import {
  JOB_MESSAGE_KEYS,
  TOUCH_TARGET_CLASS,
  JobDrawer,
  jobText,
  type JobDrawerDetails,
} from "@/components/job-drawer";
import { PostedAfterPopover } from "@/components/posted-after-popover";
import { ScoreBadge } from "@/components/score-badge";
import { ScoreRangePopover } from "@/components/score-range-popover";
import {
  DropdownMenu,
  DropdownMenuCheckboxItem,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Button } from "@/components/ui/button";
import { EmptyState } from "@/components/ui/empty-state";
import { UserActionBadge } from "@/components/user-action-badge";
import laneCopy from "@/messages/lanes/wave4.json";
import { SourceCredit, linkRel, postingLink, sourceName } from "@/components/source-credit";

export type JobPresentation = "table" | "cards" | "compact";
export type JobDensity = "comfortable" | "compact";
export type JobColumn =
  | "role"
  | "company"
  | "source"
  | "location"
  | "posted"
  | "score"
  | "status";

export type JobsViewPreferences = {
  columns: JobColumn[];
  density: JobDensity;
  /** Optional per-column widths in CSS pixels, persisted with the view. */
  widths?: Partial<Record<JobColumn, number>>;
};

export interface JobsTableProps {
  readOnly?: boolean;
  publicCheck?: import("@/lib/jobs-api").PublicJobCard | null;
  ownerId?: string;
  locale: Locale;
  jobs: JobPostingDTO[];
  total: number;
  presentation: JobPresentation;
  sort: JobSort | null;
  direction: SortDirection | null;
  onSortChange: (sort: JobSort, direction: SortDirection | null) => void;
  selection: string[];
  /** Replaces query-wide selection with these explicit IDs, including an empty set. */
  onSelectionChange: (ids: string[]) => void;
  allMatchingToken: string | null;
  onRequestAllMatching: () => void;
  onClearAllMatching: () => void;
  onRowAction: (action: JobAction, job: JobPostingDTO, expected?: ReviewedJobState) => void;
  onBulkAction: (action: JobAction, selection: JobSelection) => void;
  preferences: JobsViewPreferences;
  onPreferencesChange: (next: JobsViewPreferences) => void;
  openJobId: string | null;
  drawerJob: JobPostingDTO | null;
  drawerDetails: JobDrawerDetails | null;
  drawerBusy?: boolean;
  drawerOpen?: boolean;
  previousJobId: string | null;
  nextJobId: string | null;
  onOpenJobChange: (id: string | null) => void;
  onOpenSimilarJob?: (id: string) => void;
  onScore?: (id: string) => void;
  scoreBusy?: boolean;
  profileReadiness?: ProfileReadiness;
  onProfileRetry?: () => void;
  onEvidenceChanged?: () => void;
  scoreError?: string | null;
  workbench?: {
    reasons: boolean;
    filter: JobFilter;
    openMatch: (id: string) => void;
    editNote: (job: JobPostingDTO, trigger: HTMLButtonElement) => void;
    feedback: React.ReactNode;
  };
}

export const JOBS_PREFERENCES_STORAGE_KEY = "hireex.jobs.view.v1";

export const DEFAULT_JOB_COLUMNS: readonly JobColumn[] = [
  "role",
  "company",
  "source",
  "location",
  "posted",
  "score",
  "status",
];

export const DEFAULT_COLUMN_WIDTHS: Readonly<Record<JobColumn, number>> = {
  role: 220,
  company: 132,
  source: 102,
  location: 122,
  posted: 140,
  score: 146,
  status: 110,
};

export const MIN_COLUMN_WIDTH = 80;
export const MAX_COLUMN_WIDTH = 640;

const COLUMN_LABEL_KEYS = {
  role: "jobs.columns.role",
  company: "jobs.columns.company",
  source: "jobs.columns.source",
  location: "jobs.columns.location",
  posted: "jobs.columns.posted",
  score: "jobs.columns.score",
  status: "jobs.columns.status",
} as const;

const SORT_FOR_COLUMN: Partial<Record<JobColumn, JobSort>> = {
  posted: "posted",
  score: "adjusted",
};

const BULK_ACTIONS: readonly JobAction[] = ["saved", "applied", "rejected"];
const ROW_ACTIONS: readonly JobAction[] = ["saved", "applied", "skipped", "rejected"];
const ACTIONS_WIDTH = 112;

type LaneKey = keyof (typeof laneCopy)["en"];

/** Lane copy is read directly until the coordinator merges it into the catalogs. */
function tc(locale: Locale, key: LaneKey): string {
  const catalog = laneCopy[locale] as Partial<Record<LaneKey, string>>;
  return catalog[key] ?? laneCopy.en[key];
}

export const VIRTUAL_THRESHOLD = 80;
const VIRTUAL_OVERSCAN_ROWS = 3;

const COLUMN_SET: ReadonlySet<string> = new Set(DEFAULT_JOB_COLUMNS);
const DENSITY_SET: ReadonlySet<string> = new Set(["comfortable", "compact"]);

function isColumn(value: unknown): value is JobColumn {
  return typeof value === "string" && COLUMN_SET.has(value);
}

function clampWidth(value: number): number {
  return Math.min(MAX_COLUMN_WIDTH, Math.max(MIN_COLUMN_WIDTH, Math.round(value)));
}

function defaultPreferences(): JobsViewPreferences {
  return { columns: [...DEFAULT_JOB_COLUMNS], density: "comfortable" };
}

function effectiveColumns(preferences: JobsViewPreferences): JobColumn[] {
  return preferences.columns.length > 0 ? preferences.columns : [...DEFAULT_JOB_COLUMNS];
}

function effectiveWidths(preferences: JobsViewPreferences): Record<JobColumn, number> {
  return { ...DEFAULT_COLUMN_WIDTHS, ...(preferences.widths ?? {}) };
}

function safeLocalStorage(): Storage | null {
  if (typeof window === "undefined") {
    return null;
  }
  try {
    return window.localStorage;
  } catch {
    return null;
  }
}

/**
 * Read persisted view preferences. Missing or corrupt storage, unknown
 * columns, an empty column list and unknown densities fall back safely.
 */
export function loadJobsPreferences(storage: Pick<Storage, "getItem">): JobsViewPreferences {
  const fallback = defaultPreferences();
  let raw: string | null = null;
  try {
    raw = storage.getItem(JOBS_PREFERENCES_STORAGE_KEY);
  } catch {
    return fallback;
  }
  if (!raw) {
    return fallback;
  }
  let parsed: unknown;
  try {
    parsed = JSON.parse(raw);
  } catch {
    return fallback;
  }
  if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) {
    return fallback;
  }
  const record = parsed as Record<string, unknown>;
  const storedColumns = Array.isArray(record.columns)
    ? Array.from(new Set(record.columns.filter(isColumn)))
    : [];
  const columns = storedColumns.length > 0 ? storedColumns : fallback.columns;
  const density =
    typeof record.density === "string" && DENSITY_SET.has(record.density)
      ? (record.density as JobDensity)
      : fallback.density;
  const widths: Partial<Record<JobColumn, number>> = {};
  if (typeof record.widths === "object" && record.widths !== null && !Array.isArray(record.widths)) {
    for (const [key, value] of Object.entries(record.widths as Record<string, unknown>)) {
      if (isColumn(key) && typeof value === "number" && Number.isFinite(value)) {
        widths[key] = clampWidth(value);
      }
    }
  }
  return Object.keys(widths).length > 0 ? { columns, density, widths } : { columns, density };
}

/** Persist preferences without letting a denied/full storage break the view. */
export function saveJobsPreferences(
  storage: Pick<Storage, "setItem">,
  preferences: JobsViewPreferences,
): void {
  try {
    storage.setItem(JOBS_PREFERENCES_STORAGE_KEY, JSON.stringify(preferences));
  } catch {
    // Storage can be unavailable (private mode, quota). Preferences stay in
    // the controlled props; the next successful write catches up.
  }
}

/**
 * Bounded rendering window for very large result pages. Pure and exported so
 * the 10,000-row arithmetic is unit tested without a browser.
 */
export function computeVirtualWindow(input: {
  count: number;
  rowHeight: number;
  viewportHeight: number;
  scrollTop: number;
  overscan?: number;
}): { start: number; end: number; offset: number; totalHeight: number } {
  const { count, rowHeight, viewportHeight, scrollTop, overscan = VIRTUAL_OVERSCAN_ROWS } = input;
  const totalHeight = count * rowHeight;
  if (count <= 0 || rowHeight <= 0 || viewportHeight <= 0) {
    return { start: 0, end: Math.max(0, count), offset: 0, totalHeight };
  }
  const first = Math.floor(Math.max(0, scrollTop) / rowHeight);
  const start = Math.max(0, first - overscan);
  const visible = Math.ceil(viewportHeight / rowHeight) + overscan * 2;
  const end = Math.min(count, start + visible);
  return { start, end, offset: start * rowHeight, totalHeight };
}

/**
 * Grid-aware window for card/compact layouts: spacing is measured in rows of
 * `itemsPerRow` items, so spacers stay aligned with the multi-column grid.
 */
export function computeGridWindow(input: {
  count: number;
  rowHeight: number;
  itemsPerRow: number;
  viewportHeight: number;
  scrollTop: number;
  overscanRows?: number;
}): {
  start: number;
  end: number;
  topSpacer: number;
  bottomSpacer: number;
  totalHeight: number;
} {
  const {
    count,
    rowHeight,
    itemsPerRow,
    viewportHeight,
    scrollTop,
    overscanRows = VIRTUAL_OVERSCAN_ROWS,
  } = input;
  const perRow = Math.max(1, Math.floor(itemsPerRow));
  const totalRows = Math.ceil(Math.max(0, count) / perRow);
  const totalHeight = totalRows * rowHeight;
  if (count <= 0 || rowHeight <= 0 || viewportHeight <= 0) {
    return { start: 0, end: Math.max(0, count), topSpacer: 0, bottomSpacer: 0, totalHeight };
  }
  const first = Math.floor(Math.max(0, scrollTop) / rowHeight);
  const startRow = Math.max(0, first - overscanRows);
  const endRow = Math.min(
    totalRows,
    first + Math.ceil(viewportHeight / rowHeight) + overscanRows + 1,
  );
  return {
    start: startRow * perRow,
    end: Math.min(count, endRow * perRow),
    topSpacer: startRow * rowHeight,
    bottomSpacer: Math.max(0, totalHeight - endRow * rowHeight),
    totalHeight,
  };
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

function preferredWindowHeight() {
  if (typeof window === "undefined") {
    return 640;
  }
  return Math.max(320, window.innerHeight || 640);
}

type Geometry = { viewportHeight: number; rowHeight: number; itemsPerRow: number };

function fallbackGeometry(presentation: JobPresentation): Geometry {
  return {
    viewportHeight: preferredWindowHeight(),
    rowHeight: presentation === "cards" ? 148 : presentation === "compact" ? 48 : 44,
    itemsPerRow: 1,
  };
}

function measureGeometry(
  scrollRoot: HTMLElement | null,
  presentation: JobPresentation,
  fallback: Geometry,
): Geometry {
  if (!scrollRoot) {
    return fallback;
  }
  const viewportHeight = scrollRoot.clientHeight || fallback.viewportHeight;
  const first = scrollRoot.querySelector<HTMLElement>("[data-job-id]");
  const measuredRow = first?.offsetHeight ?? 0;
  let itemsPerRow = 1;
  if (presentation === "cards") {
    const grid = first?.parentElement;
    const template = grid ? getComputedStyle(grid).gridTemplateColumns : "";
    const count = template ? template.split(" ").filter(Boolean).length : 1;
    itemsPerRow = Math.max(1, count || 1);
  }
  return {
    viewportHeight,
    rowHeight: measuredRow > 0 ? measuredRow : fallback.rowHeight,
    itemsPerRow,
  };
}

/** Interactive descendants own their Enter/Space; the row must not act for them. */
const INTERACTIVE_SELECTOR =
  "button, label, a, input, select, textarea, [role='button'], [role='link'], [role='checkbox'], [role='menuitem'], [role='menuitemcheckbox'], [role='menuitemradio'], [role='option'], [role='switch'], [role='tab']";

/** Shared by the workbench View panel and standalone table embeds. */
export function JobsViewControls({ locale, preferences, onPreferencesChange }: Pick<
  JobsTableProps, "locale" | "preferences" | "onPreferencesChange"
>) {
  const columns = effectiveColumns(preferences);
  function updatePreferences(next: JobsViewPreferences) {
    onPreferencesChange(next);
    const storage = safeLocalStorage();
    if (storage) saveJobsPreferences(storage, next);
  }
  function columnLabel(column: JobColumn) {
    return jobText(locale, COLUMN_LABEL_KEYS[column]);
  }

  const densityControls = (
    <div className="jobs-density-control">
      <span className="text-xs">{jobText(locale, JOB_MESSAGE_KEYS.densityLabel)}</span>
      {(["comfortable", "compact"] as const).map((density) => (
        <Button
          key={density}
          variant={preferences.density === density ? "secondary" : "outline"}
          type="button"
          data-testid={`density-${density}`}
          aria-pressed={preferences.density === density}
          className={TOUCH_TARGET_CLASS}
          onClick={() => updatePreferences({ ...preferences, density })}
        >
          {jobText(
            locale,
            density === "compact"
              ? JOB_MESSAGE_KEYS.densityCompact
              : JOB_MESSAGE_KEYS.densityComfortable,
          )}
        </Button>
      ))}
    </div>
  );

  const columnControls = (
    <DropdownMenu dir={locale === "he" ? "rtl" : "ltr"}>
      <DropdownMenuTrigger asChild>
        <Button
          type="button"
          variant="outline"
          data-testid="columns-toggle"
          className={TOUCH_TARGET_CLASS}
        >
          {jobText(locale, JOB_MESSAGE_KEYS.columnsLabel)}
          <ChevronsUpDown aria-hidden="true" className="size-4" />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent
        align="start"
        aria-label={jobText(locale, JOB_MESSAGE_KEYS.columnsLabel)}
        className="min-w-48"
      >
        {DEFAULT_JOB_COLUMNS.map((column) => {
          const checked = columns.includes(column);
          return (
            <DropdownMenuCheckboxItem
              key={column}
              data-testid={`column-toggle-${column}`}
              checked={checked}
              disabled={checked && columns.length === 1}
              className="min-h-11 ps-2 pe-8 [&>[data-slot=dropdown-menu-checkbox-item-indicator]]:start-auto [&>[data-slot=dropdown-menu-checkbox-item-indicator]]:end-2"
              onSelect={(event) => event.preventDefault()}
              onCheckedChange={(nextChecked) => {
                if (!nextChecked && checked && columns.length === 1) return;
                const nextColumns = nextChecked
                  ? DEFAULT_JOB_COLUMNS.filter(
                      (candidate) => candidate === column || columns.includes(candidate),
                    )
                  : columns.filter((candidate) => candidate !== column);
                updatePreferences({ ...preferences, columns: [...nextColumns] });
              }}
            >
              {columnLabel(column)}
            </DropdownMenuCheckboxItem>
          );
        })}
      </DropdownMenuContent>
    </DropdownMenu>
  );

  return <>{densityControls}{columnControls}</>;
}

/** Fetch a persisted evaluation only after an explicit, per-row request.
 * Unmounting, collapsing and switching records all cancel the pending read. */
function JobReason({ job, locale, filter, openMatch, virtual }: {
  job: JobPostingDTO;
  locale: Locale;
  filter: JobFilter;
  openMatch: (element: HTMLElement) => void;
  virtual: boolean;
}) {
  const labels = jobsLabels(locale);
  const [reason, setReason] = React.useState<string | null>(null);
  const [generated, setGenerated] = React.useState(false);
  const [busy, setBusy] = React.useState(false);
  const [failed, setFailed] = React.useState(false);
  const request = React.useRef<AbortController | null>(null);
  const id = React.useId();
  React.useEffect(() => () => request.current?.abort(), []);

  async function toggle() {
    if (reason || busy) {
      request.current?.abort();
      setBusy(false);
      setReason(null);
      return;
    }
    const controller = new AbortController();
    request.current = controller;
    setBusy(true);
    setFailed(false);
    try {
      const { evaluation, item } = await getJobDetail(job.id, filter, { signal: controller.signal });
      if (controller.signal.aborted) return;
      // A refreshed evaluation may differ from the score still on the page.
      if (item.id !== job.id || (evaluation && evaluation.score !== job.score)) {
        setFailed(true);
        return;
      }
      const note = evaluation?.criteria.find((criterion) => criterion.note?.trim());
      setGenerated(Boolean(evaluation?.reasoning?.trim() || note));
      setReason(evaluation?.reasoning?.trim() || (note ? `${note.name} · ${note.note}` : labels.noReason));
    } catch {
      if (!controller.signal.aborted) setFailed(true);
    } finally {
      if (!controller.signal.aborted) setBusy(false);
    }
  }

  if (displayJobScore(job.score) === null) return null;
  // Variable-height inline content would corrupt the measured virtual window.
  if (virtual) return null;
  const label = reason || busy ? labels.hideReason : failed ? jobText(locale, JOB_MESSAGE_KEYS.retry) : labels.loadReason;
  return (
    <span className="jobs-reason">
      <button type="button" data-touch-target="44" className="max-md:min-h-11 max-md:min-w-11" aria-expanded={Boolean(reason || busy || failed)} aria-controls={id}
        aria-label={`${label}: ${job.title}`} onClick={toggle}>
        <CornerDownRight aria-hidden="true" className="size-4 rtl:scale-x-[-1]" />{label}
      </button>
      <span role="status" id={id}>
        {busy ? jobText(locale, JOB_MESSAGE_KEYS.drawerBusy) : failed ? labels.failed : reason}
        {reason && generated && !busy && !failed ? <> <AiLabel locale={locale} /></> : null}
      </span>
      {reason || failed ? (
        <button type="button" data-touch-target="44" className="max-md:min-h-11 max-md:min-w-11" onClick={(event) => openMatch(event.currentTarget)}>{labels.details}</button>
      ) : null}
    </span>
  );
}

export function JobsTable(props: JobsTableProps) {
  const {
    readOnly = false,
    locale,
    jobs,
    total,
    presentation,
    sort,
    direction,
    onSortChange,
    selection,
    onSelectionChange,
    allMatchingToken,
    onRequestAllMatching,
    onClearAllMatching,
    onRowAction,
    onBulkAction,
    preferences,
    onPreferencesChange,
    openJobId,
    drawerJob,
    drawerDetails,
    drawerBusy,
    drawerOpen,
    previousJobId,
    nextJobId,
    onOpenJobChange,
    onOpenSimilarJob,
    onScore,
    scoreBusy,
    profileReadiness = "loading",
    onProfileRetry,
    scoreError,
    workbench,
  } = props;
  const labels = jobsLabels(locale);

  const router = useRouter();
  const pathname = usePathname() || "/jobs";
  const searchParams = useSearchParams();

  const filter = React.useMemo(
    () => jobFilterFromSearchParams(new URLSearchParams(searchParams?.toString() ?? "")),
    [searchParams],
  );

  const filterControls: JobsFilterControls = React.useMemo(
    () => ({
      filter: filter as JobFilter,
      updateParams: (mutate) => {
        const params = new URLSearchParams(searchParams?.toString() ?? "");
        mutate(params);
        const query = params.toString();
        router.replace(query ? `${pathname}?${query}` : pathname, { scroll: false });
      },
      clearAll: () => {
        const params = new URLSearchParams(searchParams?.toString() ?? "");
        clearAllFilterParams(params);
        const query = params.toString();
        router.replace(query ? `${pathname}?${query}` : pathname, { scroll: false });
      },
    }),
    [filter, pathname, router, searchParams],
  );

  const columns = effectiveColumns(preferences);
  const widths = effectiveWidths(preferences);

  const [activeIndex, setActiveIndex] = React.useState(0);
  const [closedFor, setClosedFor] = React.useState<string | null>(null);
  // The optimistic close only bridges the pending URL update. Once that
  // update arrives, the same posting can be reopened, including via Back.
  if (closedFor !== null && closedFor !== openJobId) setClosedFor(null);
  const [scrollTop, setScrollTop] = React.useState(0);
  const [measured, setMeasured] = React.useState<Geometry | null>(null);
  const rootRef = React.useRef<HTMLDivElement>(null);
  const scrollRef = React.useRef<HTMLDivElement>(null);
  const gridScrollRef = React.useRef<HTMLDivElement>(null);
  const [gridCanScroll, setGridCanScroll] = React.useState(false);
  const anchorIndexRef = React.useRef<number | null>(null);
  const anchorBaseRef = React.useRef<string[]>([]);
  const resizeRef = React.useRef<{
    column: JobColumn;
    startX: number;
    startWidth: number;
  } | null>(null);
  const cleanupResizeRef = React.useRef<(() => void) | null>(null);

  const pageIds = jobs.map((job) => job.id);
  // A server token covers the entire result set, including a newly loaded
  // page. An explicit edit drops the token and keeps only known selected IDs.
  const selected = new Set(allMatchingToken ? [...selection, ...pageIds] : selection);
  const allVisibleSelected = jobs.length > 0 && jobs.every((job) => selected.has(job.id));
  const someVisibleSelected = pageIds.some((id) => selected.has(id));
  const showSelectAllMatching = !readOnly && allVisibleSelected && total > jobs.length && !allMatchingToken;
  const activeRowIndex = Math.min(Math.max(0, activeIndex), Math.max(0, jobs.length - 1));

  const virtualize = jobs.length > VIRTUAL_THRESHOLD;
  const geometry = measured ?? fallbackGeometry(presentation);
  const gridWindow = virtualize
    ? computeGridWindow({
        count: jobs.length,
        rowHeight: geometry.rowHeight,
        itemsPerRow: presentation === "cards" ? geometry.itemsPerRow : 1,
        viewportHeight: geometry.viewportHeight,
        scrollTop,
      })
    : { start: 0, end: jobs.length, topSpacer: 0, bottomSpacer: 0, totalHeight: 0 };
  const visibleJobs = jobs.slice(gridWindow.start, gridWindow.end);

  React.useEffect(() => {
    if (!virtualize || typeof ResizeObserver === "undefined") {
      return;
    }
    const scrollRoot = scrollRef.current;
    if (!scrollRoot) {
      return;
    }
    const observer = new ResizeObserver(() => {
      setMeasured((previous) =>
        measureGeometry(scrollRoot, presentation, previous ?? fallbackGeometry(presentation)),
      );
    });
    observer.observe(scrollRoot);
    const first = scrollRoot.querySelector<HTMLElement>("[data-job-id]");
    if (first) {
      observer.observe(first);
    }
    return () => observer.disconnect();
  }, [virtualize, presentation, jobs.length]);

  React.useEffect(() => {
    const element = gridScrollRef.current;
    if (presentation !== "table" || !element || typeof ResizeObserver === "undefined") {
      return;
    }
    const observer = new ResizeObserver(() => {
      setGridCanScroll(element.scrollWidth > element.clientWidth + 1);
    });
    observer.observe(element);
    return () => observer.disconnect();
  }, [presentation, preferences]);

  React.useEffect(() => () => cleanupResizeRef.current?.(), []);

  function updatePreferences(next: JobsViewPreferences) {
    onPreferencesChange(next);
    const storage = safeLocalStorage();
    if (storage) {
      saveJobsPreferences(storage, next);
    }
  }

  function currentParams(): URLSearchParams {
    return new URLSearchParams(searchParams?.toString() ?? "");
  }

  function openJob(id: string, match = false, origin?: HTMLElement) {
    if (origin) returnFocusRef.current = origin;
    else if (!drawerVisible) {
      const index = jobs.findIndex((item) => item.id === id);
      returnFocusRef.current = rootRef.current?.querySelector<HTMLElement>(`[data-row-index="${index}"]`) ?? null;
    }
    setClosedFor(null);
    if (workbench && match) workbench.openMatch(id);
    else onOpenJobChange(id);
    // The workbench owns its URL and aborts prior requests. Standalone
    // tables preserve the same deep link without a second navigation.
    if (workbench) return;
    const params = currentParams();
    params.set("job", id);
    if (match) params.set("detail", "match");
    else params.delete("detail");
    router.replace(`${pathname}?${params.toString()}`, { scroll: false });
  }

  function closeDrawer(id: string | null) {
    if (id) {
      openJob(id);
      return;
    }
    setClosedFor(openJobId);
    onOpenJobChange(null);
    if (workbench) return;
    const params = currentParams();
    params.delete("job");
    params.delete("detail");
    const query = params.toString();
    router.replace(query ? `${pathname}?${query}` : pathname, { scroll: false });
  }

  const drawerVisible =
    closedFor !== openJobId && (drawerOpen ?? Boolean(openJobId && drawerJob !== null));

  const returnFocusRef = React.useRef<HTMLElement | null>(null);
  const wasVisibleRef = React.useRef(false);
  React.useLayoutEffect(() => {
    if (drawerVisible && !wasVisibleRef.current) {
      const active = document.activeElement;
      if (!returnFocusRef.current?.isConnected && active instanceof HTMLElement && rootRef.current?.contains(active)) {
        returnFocusRef.current = active;
      }
    }
    if (drawerVisible && !returnFocusRef.current?.isConnected) {
      // Crossing a page can unmount the trigger. Keep the roving tab stop
      // and the drawer's return target on the displayed job when rendered.
      const index = jobs.findIndex((job) => job.id === openJobId);
      const row = index < 0 ? null : rootRef.current?.querySelector<HTMLElement>(`[data-row-index="${index}"]`);
      returnFocusRef.current = row ??
        rootRef.current?.querySelector<HTMLElement>(`[data-row-index="${activeRowIndex}"]`) ?? rootRef.current;
      if (row && index !== activeRowIndex) setActiveIndex(index);
    }
    wasVisibleRef.current = drawerVisible;
  }, [drawerVisible, activeRowIndex, jobs, openJobId]);

  function resetAnchor() {
    anchorIndexRef.current = null;
    anchorBaseRef.current = [];
  }

  function toggleRow(id: string) {
    if (readOnly) return;
    if (selected.has(id)) {
      onSelectionChange([...selected].filter((value) => value !== id));
      return;
    }
    const next = [...selected, id];
    onSelectionChange(
      pageIds
        .filter((value) => next.includes(value))
        .concat(next.filter((value) => !pageIds.includes(value))),
    );
  }

  function selectAllVisible() {
    onSelectionChange([...pageIds, ...selection.filter((id) => !pageIds.includes(id))]);
  }

  function focusRow(index: number) {
    const clamped = Math.min(Math.max(0, index), Math.max(0, jobs.length - 1));
    setActiveIndex(clamped);
    const node = rootRef.current?.querySelector<HTMLElement>(
      `[data-row-index="${clamped}"]`,
    );
    if (node) {
      node.focus();
      return;
    }
    // Target is outside the rendered window: scroll it into range, then focus
    // once React has rendered the new window.
    const perRow = presentation === "cards" ? geometry.itemsPerRow : 1;
    const offset = Math.floor(clamped / perRow) * geometry.rowHeight;
    if (scrollRef.current) {
      scrollRef.current.scrollTop = Math.max(0, offset - geometry.viewportHeight / 2);
    }
    setScrollTop(scrollRef.current?.scrollTop ?? offset);
    const frame = requestAnimationFrame(() => {
      rootRef.current?.querySelector<HTMLElement>(`[data-row-index="${clamped}"]`)?.focus();
    });
    return () => cancelAnimationFrame(frame);
  }

  function extendSelection(from: number, target: number) {
    if (readOnly) return;
    if (anchorIndexRef.current === null) {
      anchorIndexRef.current = from;
      anchorBaseRef.current = [...selected];
    }
    const anchor = anchorIndexRef.current;
    const base = new Set(anchorBaseRef.current);
    const low = Math.min(anchor, target);
    const high = Math.max(anchor, target);
    for (let index = low; index <= high; index += 1) {
      base.add(jobs[index].id);
    }
    const ordered = pageIds.filter((id) => base.has(id));
    const extras = anchorBaseRef.current.filter((id) => !pageIds.includes(id));
    onSelectionChange([...ordered, ...extras]);
  }

  function onRowKeyDown(event: React.KeyboardEvent<HTMLElement>, index: number) {
    const target = event.target as HTMLElement;
    if (!event.currentTarget.contains(target) || target.closest(INTERACTIVE_SELECTOR)) {
      return;
    }
    const job = jobs[index];
    switch (event.key) {
      case "ArrowDown": {
        event.preventDefault();
        if (event.shiftKey) {
          const targetIndex = Math.min(index + 1, jobs.length - 1);
          extendSelection(index, targetIndex);
          focusRow(targetIndex);
        } else {
          resetAnchor();
          focusRow(index + 1);
        }
        break;
      }
      case "ArrowUp": {
        event.preventDefault();
        if (event.shiftKey) {
          const targetIndex = Math.max(index - 1, 0);
          extendSelection(index, targetIndex);
          focusRow(targetIndex);
        } else {
          resetAnchor();
          focusRow(index - 1);
        }
        break;
      }
      case "Home":
        event.preventDefault();
        resetAnchor();
        focusRow(0);
        break;
      case "End":
        event.preventDefault();
        resetAnchor();
        focusRow(jobs.length - 1);
        break;
      case " ":
      case "Spacebar":
        event.preventDefault();
        resetAnchor();
        toggleRow(job.id);
        break;
      case "Enter":
        event.preventDefault();
        resetAnchor();
        openJob(job.id);
        break;
      default:
        break;
    }
  }

  function columnLabel(column: JobColumn) {
    return jobText(locale, COLUMN_LABEL_KEYS[column]);
  }

  function ariaSort(column: JobColumn): "ascending" | "descending" | "none" {
    if (SORT_FOR_COLUMN[column] !== sort) {
      return "none";
    }
    return direction === "asc" ? "ascending" : "descending";
  }

  /** desc -> asc -> default recent/none, never a second sort model. */
  function nextSort(column: JobColumn): { sort: JobSort; direction: SortDirection | null } {
    const target = SORT_FOR_COLUMN[column] as JobSort;
    if (sort !== target) {
      return { sort: target, direction: "desc" };
    }
    if (direction !== "asc") {
      return { sort: target, direction: "asc" };
    }
    return { sort: "recent", direction: null };
  }

  function resizeColumn(column: JobColumn, nextWidth: number) {
    updatePreferences({
      ...preferences,
      columns,
      widths: { ...widths, [column]: clampWidth(nextWidth) },
    });
  }

  function startPointerResize(event: React.PointerEvent<HTMLElement>, column: JobColumn) {
    event.preventDefault();
    resizeRef.current = { column, startX: event.clientX, startWidth: widths[column] };
    const onMove = (move: PointerEvent) => {
      const current = resizeRef.current;
      if (!current) {
        return;
      }
      updatePreferences({
        ...preferences,
        columns,
        widths: {
          ...widths,
          [current.column]: clampWidth(current.startWidth + (move.clientX - current.startX) * (locale === "he" ? -1 : 1)),
        },
      });
    };
    const onUp = () => {
      resizeRef.current = null;
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", onUp);
      window.removeEventListener("pointercancel", onUp);
      cleanupResizeRef.current = null;
    };
    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
    window.addEventListener("pointercancel", onUp);
    cleanupResizeRef.current = onUp;
  }

  const bulkTarget: JobSelection = allMatchingToken
    ? { kind: "all_matching", token: allMatchingToken }
    : { kind: "ids", ids: [...selection] };

  const bulkBar =
    !readOnly && (selection.length > 0 || allMatchingToken) ? (
      <div data-testid="bulk-bar" className="flex flex-wrap items-center gap-2">
        <span>
          {jobText(locale, JOB_MESSAGE_KEYS.bulkSelected, {
            count: allMatchingToken ? total : selection.length,
          })}
        </span>
        {BULK_ACTIONS.map((action) => (
          <Button
            variant="outline"
            key={action}
            type="button"
            data-testid={`bulk-${action}`}
            data-job-action={action}
            className={TOUCH_TARGET_CLASS}
            onClick={() => onBulkAction(action, bulkTarget)}
          >
            {jobText(locale, `jobs.actions.${action}`)}
          </Button>
        ))}
        {allMatchingToken ? (
          <Button
            variant="outline"
            type="button"
            data-testid="clear-all-matching"
            className={TOUCH_TARGET_CLASS}
            onClick={onClearAllMatching}
          >
            {jobText(locale, JOB_MESSAGE_KEYS.clearMatching)}
          </Button>
        ) : null}
      </div>
    ) : null;

  const toolbar = workbench && !showSelectAllMatching && !bulkBar ? null : (
    <div className="jobs-bulk-tools flex w-full flex-col gap-2">
      <div className="flex flex-wrap items-center gap-2">
        {!workbench ? <>
        <JobsViewControls locale={locale} preferences={preferences} onPreferencesChange={onPreferencesChange} />
        <ScoreRangePopover locale={locale} controls={filterControls} noMatches={jobs.length === 0} />
        <PostedAfterPopover locale={locale} controls={filterControls} noMatches={jobs.length === 0} />
        </> : null}
        {showSelectAllMatching ? (
          <Button
            variant="outline"
            type="button"
            data-testid="select-all-matching"
            className={TOUCH_TARGET_CLASS}
            onClick={onRequestAllMatching}
          >
            {jobText(locale, JOB_MESSAGE_KEYS.selectMatching, { count: total })}
          </Button>
        ) : null}
        {bulkBar}
      </div>
      {!workbench ? <ActiveFilterChips locale={locale} controls={filterControls} /> : null}
    </div>
  );

  const actionCell = (job: JobPostingDTO) => {
    if (readOnly) return null;
    const saved = job.action === "saved";
    const menuLabel = jobText(locale, JOB_MESSAGE_KEYS.columnsActions);
    const saveLabel = saved ? labels.saved : jobText(locale, JOB_MESSAGE_KEYS.actionSaved);
    return (
      <div data-testid={`job-actions-${job.id}`} className="jobs-row-actions">
        {job.action === "open" || saved ? (
          <Tooltip delayDuration={400}>
            <TooltipTrigger asChild>
              <Button variant="ghost" type="button" data-quick-action="saved" data-touch-target="44"
                className={`${TOUCH_TARGET_CLASS} jobs-icon`}
                aria-label={`${saved ? labels.backToOpen : saveLabel}: ${job.title}`} aria-pressed={saved}
                onClick={(event) => {
                  event.stopPropagation();
                  onRowAction(saved ? "open" : "saved", job);
                }}>
                <Bookmark className="size-[18px]" aria-hidden="true" fill={saved ? "currentColor" : "none"} />
              </Button>
            </TooltipTrigger>
            <TooltipContent sideOffset={5}>{saved ? labels.backToOpen : saveLabel}</TooltipContent>
          </Tooltip>
        ) : null}
        <DropdownMenu dir={locale === "he" ? "rtl" : "ltr"}>
          <Tooltip delayDuration={400}>
            <TooltipTrigger asChild>
              <DropdownMenuTrigger asChild>
                <Button variant="ghost" type="button" data-touch-target="44"
                  className={`${TOUCH_TARGET_CLASS} jobs-icon`}
                  aria-label={`${menuLabel}: ${job.title}`} aria-haspopup="menu">
                  <Ellipsis aria-hidden="true" className="size-[18px]" />
                </Button>
              </DropdownMenuTrigger>
            </TooltipTrigger>
            <TooltipContent sideOffset={5}>{menuLabel}</TooltipContent>
          </Tooltip>
          <DropdownMenuContent align="end" className="jobs-row-menu" collisionPadding={8}>
            <DropdownMenuRadioGroup value={job.action}>
              {(job.action === "open" ? ROW_ACTIONS : (["open", ...ROW_ACTIONS] as const)).map((action) => (
                <DropdownMenuRadioItem key={action} value={action} data-job-action={action}
                  disabled={job.action === action} onSelect={() => onRowAction(action, job)}>
                  {jobText(locale, `jobs.actions.${action}`)}
                </DropdownMenuRadioItem>
              ))}
            </DropdownMenuRadioGroup>
            {postingLink(job.source, job.url) && (
              <>
                <DropdownMenuSeparator />
                <DropdownMenuItem asChild>
                  <a data-open-original data-touch-target="44" href={job.url} target="_blank"
                    rel={linkRel(job.url)} aria-label={`${jobText(locale, JOB_MESSAGE_KEYS.original)}: ${job.title}`}>
                    <ExternalLink className="size-4" aria-hidden="true" />
                    {labels.original}
                  </a>
                </DropdownMenuItem>
              </>
            )}
          </DropdownMenuContent>
        </DropdownMenu>
      </div>
    );
  };

  const openButton = (job: JobPostingDTO) => (
    <span className="jobs-post">
      <button type="button" data-testid={`open-job-title-${job.id}`} title={job.title}
        className="jobs-title max-md:min-h-11 max-md:min-w-11" data-touch-target="44" onClick={(event) => openJob(job.id, false, event.currentTarget)}>
        {job.title}
      </button>
      {job.closed ? <span className="jobs-closed">{jobText(locale, "jobs.closedAtSource")}</span> : null}
      {workbench?.reasons ? (
        <JobReason key={`${job.id}:${job.score}`} locale={locale} job={job} filter={workbench.filter}
          virtual={virtualize} openMatch={(element) => openJob(job.id, true, element)} />
      ) : null}
    </span>
  );

  const scoreButton = (job: JobPostingDTO) => {
    const display = displayJobScore(job.score);
    const badge = <ScoreBadge score={job.score} locale={locale} />;
    if (display === null) return badge;
    const why = labels.why.replace("{score}", String(display));
    return (
      <Tooltip delayDuration={400}>
        <TooltipTrigger asChild>
          <button className="jobs-score max-md:min-h-11 max-md:min-w-11" data-touch-target="44" type="button" aria-label={`${why} ${job.title}`}
            data-testid={`job-match-${job.id}`} onClick={(event) => openJob(job.id, true, event.currentTarget)}>
            {badge}<ChevronRight className="size-3.5 rtl:scale-x-[-1]" aria-hidden="true" />
          </button>
        </TooltipTrigger>
        <TooltipContent sideOffset={5}>{why}</TooltipContent>
      </Tooltip>
    );
  };

  function rowSelectionCheckbox(job: JobPostingDTO) {
    if (readOnly) return null;
    return (
      <label
        data-touch-target="44"
        className={`${TOUCH_TARGET_CLASS} inline-flex items-center justify-center`}
      >
        <Checkbox
          aria-label={jobText(locale, JOB_MESSAGE_KEYS.selectRow, { title: job.title })}
          checked={selected.has(job.id)}
          onCheckedChange={() => toggleRow(job.id)}
        />
      </label>
    );
  }

  function columnResizeHandle(column: JobColumn) {
    return (
      <button
        type="button"
        data-resize-column={column}
        aria-label={jobText(locale, JOB_MESSAGE_KEYS.resizeColumn, { column: columnLabel(column) })}
        className="ms-auto hidden h-8 w-2.5 shrink-0 cursor-col-resize touch-none rounded-sm text-muted-foreground hover:bg-accent hover:text-foreground focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring md:inline-flex md:items-center md:justify-center"
        onPointerDown={(event) => startPointerResize(event, column)}
        onKeyDown={(event) => {
          if (event.key === "ArrowRight" || event.key === "ArrowLeft") {
            event.preventDefault();
            event.stopPropagation();
            resizeColumn(column, widths[column] + (event.key === "ArrowRight" ? 16 : -16) * (locale === "he" ? -1 : 1));
          }
        }}
      >
        <span aria-hidden="true" className="mx-auto block h-6 w-px bg-current" />
      </button>
    );
  }

  function cellValue(column: JobColumn, job: JobPostingDTO): React.ReactNode {
    switch (column) {
      case "role":
        return (
          <span className="flex min-w-0 items-center gap-1.5">
            {openButton(job)}
            {/* The credit stays on the row when the Source column is hidden. */}
            {columns.includes("source") ? null : (
              <SourceCredit touch source={job.source} url={job.url} className="text-xs" />
            )}
            <DupBadge locale={locale} job={job} onOpen={onOpenSimilarJob} />
          </span>
        );
      case "company":
        return (
          <span className="block truncate" title={job.company}>
            {job.company}
          </span>
        );
      case "source":
        return (
          <span className="block truncate" title={sourceName(job.source)}>
            <SourceCredit touch source={job.source} url={job.url} />
          </span>
        );
      case "location":
        return (
          <span className="jobs-place" title={job.location ?? ""}>
            {job.location ?? "—"}
          </span>
        );
      case "posted":
        return <span className="tabular-nums">{formatDate(locale, job.posted_at)}</span>;
      case "score":
        return scoreButton(job);
      case "status":
        return <UserActionBadge action={job.action} locale={locale} />;
      default:
        return null;
    }
  }

  const densityClass =
    preferences.density === "compact"
      ? "text-xs"
      : "text-sm";

  const emptyState = (
    <EmptyState
      title={tc(locale, "jobs.empty.title")}
      description={tc(locale, "jobs.empty.body")}
      action={
        <Button variant="outline"
          type="button"
          className={TOUCH_TARGET_CLASS}
          onClick={filterControls.clearAll}
        >
          {tc(locale, "jobs.empty.action")}
        </Button>
      }
    />
  );


  // The server owns sorting, filtering and pagination. TanStack models only
  // the fetched page, while the existing token still represents all matches.
  const gridColumns = React.useMemo<ColumnDef<DataGridFeatures, JobPostingDTO>[]>(() => [
    { id: "select", size: 48, minSize: 48, maxSize: 48, enableSorting: false,
      meta: { headerClassName: "p-0", cellClassName: "p-0" } },
    ...DEFAULT_JOB_COLUMNS.map((column) => ({
      id: column,
      accessorFn: (job: JobPostingDTO) => column === "role" ? job.title
        : column === "status" ? job.action : column === "posted" ? job.posted_at : job[column],
      size: DEFAULT_COLUMN_WIDTHS[column],
      minSize: MIN_COLUMN_WIDTH,
      maxSize: MAX_COLUMN_WIDTH,
      enableSorting: SORT_FOR_COLUMN[column] !== undefined,
      meta: {
        headerTitle: jobText(locale, COLUMN_LABEL_KEYS[column]),
        headerClassName: "px-2 py-1 text-start text-xs font-medium text-muted-foreground",
        cellClassName: `min-w-0 max-w-0 truncate px-2 text-start font-normal ${column === "posted" || column === "score" ? "tabular-nums" : ""}`,
      },
    })),
    { id: "actions", size: ACTIONS_WIDTH, minSize: ACTIONS_WIDTH, maxSize: ACTIONS_WIDTH, enableSorting: false,
      meta: { headerClassName: "px-2 py-1 text-end text-xs text-muted-foreground", cellClassName: "px-2 py-0 text-end" } },
  ], [locale]);
  const gridSelection = React.useMemo<RowSelectionState>(
    () => Object.fromEntries((allMatchingToken ? [...selection, ...jobs.map((job) => job.id)] : selection).map((id) => [id, true as const])),
    [selection, allMatchingToken, jobs],
  );
  const gridSorting = React.useMemo<SortingState>(() => (
    sort === "adjusted" || sort === "posted"
      ? [{ id: sort === "adjusted" ? "score" : "posted", desc: direction !== "asc" }]
      : []
  ), [sort, direction]);
  const gridPreferences = React.useMemo(() => {
    const visible = effectiveColumns(preferences);
    return {
      columnSizing: { select: 48, ...effectiveWidths(preferences), actions: ACTIONS_WIDTH },
      columnVisibility: {
        ...Object.fromEntries(DEFAULT_JOB_COLUMNS.map((column) => [column, visible.includes(column)])),
        select: !readOnly,
        actions: !readOnly,
      },
      columnOrder: ["select", ...visible, "actions"],
    };
  }, [preferences, readOnly]);
  const gridTable = useTable({
    features: dataGridFeatures,
    data: jobs,
    columns: gridColumns,
    getRowId: (job) => job.id,
    manualSorting: true,
    manualFiltering: true,
    manualPagination: true,
    rowCount: total,
    autoResetPageIndex: false,
    enableRowSelection: !readOnly,
    enableMultiSort: false,
    state: { ...gridPreferences, sorting: gridSorting, rowSelection: gridSelection },
    onRowSelectionChange: (updater) => {
      const next = typeof updater === "function" ? updater(gridSelection) : updater;
      const ids = Object.keys(next).filter((id) => next[id]);
      onSelectionChange([
        ...pageIds.filter((id) => next[id]),
        ...ids.filter((id) => !pageIds.includes(id)),
      ]);
    },
  });

  const selectPageCheckbox = (
    <label data-touch-target="44" className={`${TOUCH_TARGET_CLASS} inline-flex items-center justify-center`}>
      <Checkbox
        aria-label={jobText(locale, JOB_MESSAGE_KEYS.selectAll)}
        checked={allVisibleSelected ? true : someVisibleSelected ? "indeterminate" : false}
        onCheckedChange={() => {
          if (allVisibleSelected) onSelectionChange(selection.filter((id) => !pageIds.includes(id)));
          else selectAllVisible();
        }}
      />
    </label>
  );

  let content: React.ReactNode;
  if (jobs.length === 0) {
    content = emptyState;
  } else if (presentation === "table") {
    const gridMinWidth = columns.reduce((sum, column) => sum + widths[column], 0) + (readOnly ? 0 : 48 + ACTIONS_WIDTH);
    const columnCount = gridTable.getVisibleLeafColumns().length;
    const visibleRows = gridTable.getRowModel().rows.slice(gridWindow.start, gridWindow.end);
    content = (
      <div data-testid="jobs-table" data-presentation="table" data-density={preferences.density}
        data-grid="true" data-engine="reui-radix-tanstack-v9" className={densityClass}>
        {toolbar}
        <DataGrid table={gridTable} recordCount={total}
          tableLayout={{ dense: preferences.density === "compact", width: "fixed",
            headerSticky: true, headerBackground: true, rowBorder: true,
            columnsResizable: false, cellSelection: false }}
          tableClassNames={{
            header: "border-b border-border bg-background",
            headerSticky: "sticky top-0 z-10 bg-background",
            bodyRow: "data-[state=selected]:bg-accent/70 aria-selected:bg-accent/70 cursor-pointer align-middle transition-colors duration-150 hover:bg-muted/60 focus-visible:bg-muted/60 focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-ring motion-reduce:transition-none",
          }}
          i18n={{ labels: {
            selectAll: jobText(locale, JOB_MESSAGE_KEYS.selectAll),
            empty: tc(locale, "jobs.empty.title"),
          } }}>
          <DataGridContainer className="style-nova min-w-0 p-1 -m-1">
            <div ref={gridScrollRef} data-slot="scroll-area-viewport" data-testid="jobs-grid-scroll"
              role="region" tabIndex={0} aria-label={jobText(locale, JOB_MESSAGE_KEYS.tableCaption)}
              data-resized={Object.keys(preferences.widths ?? {}).length > 0}
              className="jobs-grid-scroll overflow-x-auto overflow-y-hidden">
              <DataGridTableBase style={{ minWidth: gridMinWidth }}
                caption={<caption className="sr-only">{jobText(locale, JOB_MESSAGE_KEYS.tableCaption)}</caption>}>
                <DataGridTableHead>
                  {gridTable.getHeaderGroups().map((group) => (
                    <DataGridTableHeadRow key={group.id} rowId={group.id}>
                      {group.headers.map((header) => {
                        const id = header.column.id;
                        const column = isColumn(id) ? id : null;
                        const sortable = column !== null && SORT_FOR_COLUMN[column] !== undefined;
                        const sortState = column ? ariaSort(column) : "none";
                        return (
                          <DataGridTableHeadRowCell key={header.id} header={header}>
                            {id === "select" ? selectPageCheckbox : id === "actions" ? (
                              jobText(locale, JOB_MESSAGE_KEYS.columnsActions)
                            ) : column ? (
                              <span className="flex min-w-0 items-center gap-1">
                                {sortable ? (
                                  <Button variant="ghost" type="button" data-touch-target="44"
                                    title={columnLabel(column)} className={`${TOUCH_TARGET_CLASS} inline-flex min-w-0 items-center gap-1 px-0 font-medium`}
                                    onClick={() => { const next = nextSort(column); onSortChange(next.sort, next.direction); }}>
                                    <span className="truncate">{columnLabel(column)}</span>
                                    <span data-sort-indicator data-sort-state={sortState} className="shrink-0">
                                      {sortState === "ascending" ? <ArrowUp aria-hidden="true" className="size-3.5" />
                                        : sortState === "descending" ? <ArrowDown aria-hidden="true" className="size-3.5" />
                                        : <ChevronsUpDown aria-hidden="true" className="size-3.5" />}
                                    </span>
                                  </Button>
                                ) : <span className="min-w-0 truncate">{columnLabel(column)}</span>}
                                {columnResizeHandle(column)}
                              </span>
                            ) : null}
                          </DataGridTableHeadRowCell>
                        );
                      })}
                    </DataGridTableHeadRow>
                  ))}
                </DataGridTableHead>
                <DataGridTableBody>
                  {virtualize && gridWindow.topSpacer > 0 ? (
                    <tr aria-hidden="true"><td colSpan={columnCount} style={{ height: gridWindow.topSpacer }} /></tr>
                  ) : null}
                  {visibleRows.map((row, offset) => {
                    const job = row.original, index = gridWindow.start + offset;
                    return (
                      <DataGridTableBodyRow key={row.id} row={row} dataIndex={index}
                        rowProps={{
                          "data-job-id": job.id, "data-row-index": index,
                          tabIndex: index === activeRowIndex ? 0 : -1,
                          "aria-selected": readOnly ? undefined : selected.has(job.id),
                          onClick: (event) => {
                            if (event.currentTarget.contains(event.target as Node) && !(event.target as HTMLElement).closest(INTERACTIVE_SELECTOR)) openJob(job.id);
                          },
                          onKeyDown: (event) => onRowKeyDown(event, index),
                        }}>
                        {row.getVisibleCells().map((cell) => {
                          const id = cell.column.id;
                          const fallbackHeader = !columns.includes("role") && id === (readOnly ? columns[0] : "select");
                          return (
                            <DataGridTableBodyRowCell key={cell.id} cell={cell} as={id === "role" || fallbackHeader ? "th" : "td"}>
                              {fallbackHeader && <span className="sr-only">{job.title}</span>}
                              {id === "select" ? rowSelectionCheckbox(job)
                                : id === "actions" ? actionCell(job) : isColumn(id) ? cellValue(id, job) : null}
                            </DataGridTableBodyRowCell>
                          );
                        })}
                      </DataGridTableBodyRow>
                    );
                  })}
                  {virtualize && gridWindow.bottomSpacer > 0 ? (
                    <tr aria-hidden="true"><td colSpan={columnCount} style={{ height: gridWindow.bottomSpacer }} /></tr>
                  ) : null}
                </DataGridTableBody>
              </DataGridTableBase>
            </div>
          </DataGridContainer>
        </DataGrid>
        {gridCanScroll ? <p className="jobs-scroll-hint" data-testid="jobs-scroll-hint">{tc(locale, "jobs.scrollHint")}</p> : null}
      </div>
    );
  } else if (presentation === "cards") {
    content = (
      <div
        data-testid="jobs-cards"
        data-presentation="cards"
        data-density={preferences.density}
        className="flex flex-col gap-2"
      >
        {toolbar}
        {virtualize && gridWindow.topSpacer > 0 ? (
          <div aria-hidden="true" style={{ height: gridWindow.topSpacer }} />
        ) : null}
        <div role="list" className="grid gap-2 sm:grid-cols-2 xl:grid-cols-3">
          {visibleJobs.map((job, offset) => {
            const index = gridWindow.start + offset;
            return (
              <article
                key={job.id}
                role="listitem"
                aria-label={`${job.title}, ${job.company}`}
                data-job-id={job.id}
                data-row-index={index}
                tabIndex={index === activeRowIndex ? 0 : -1}
                onClick={(event) => {
                  if (event.currentTarget.contains(event.target as Node) && !(event.target as HTMLElement).closest(INTERACTIVE_SELECTOR)) {
                    openJob(job.id);
                  }
                }}
                onKeyDown={(event) => onRowKeyDown(event, index)}
                className="flex min-w-0 cursor-pointer flex-col gap-2 rounded-lg border border-divider p-3 focus-visible:outline-2 focus-visible:outline-ring"
              >
                <div className="flex items-start justify-between gap-2">
                  <h3 className="min-w-0 break-words text-sm font-medium">{openButton(job)}</h3>
                  {rowSelectionCheckbox(job)}
                </div>
                <p className="flex flex-wrap items-center gap-1.5 text-xs text-muted-foreground">
                  <span>{job.company} · {job.location ?? "—"}</span>
                  <DupBadge locale={locale} job={job} onOpen={onOpenSimilarJob} />
                </p>
                <p className="text-xs">
                  <SourceCredit touch source={job.source} url={job.url} /> · {formatDate(locale, job.posted_at)}
                </p>
                <div className="flex flex-wrap items-center gap-1.5">
                  {scoreButton(job)}
                  <UserActionBadge action={job.action} locale={locale} />
                </div>
                <div className="mt-auto pt-2">{actionCell(job)}</div>
              </article>
            );
          })}
        </div>
        {virtualize && gridWindow.bottomSpacer > 0 ? (
          <div aria-hidden="true" style={{ height: gridWindow.bottomSpacer }} />
        ) : null}
      </div>
    );
  } else {
    content = (
      <div
        data-testid="jobs-compact"
        data-presentation="compact"
        data-density={preferences.density}
      >
        {toolbar}
        {virtualize && gridWindow.topSpacer > 0 ? (
          <div aria-hidden="true" style={{ height: gridWindow.topSpacer }} />
        ) : null}
        <ul role="list" className="flex flex-col">
          {visibleJobs.map((job, offset) => {
            const index = gridWindow.start + offset;
            return (
              <li
                key={job.id}
                aria-label={`${job.title}, ${job.company}`}
                data-job-id={job.id}
                data-row-index={index}
                tabIndex={index === activeRowIndex ? 0 : -1}
                onClick={(event) => {
                  if (event.currentTarget.contains(event.target as Node) && !(event.target as HTMLElement).closest(INTERACTIVE_SELECTOR)) {
                    openJob(job.id);
                  }
                }}
                onKeyDown={(event) => onRowKeyDown(event, index)}
                className="flex cursor-pointer flex-wrap items-center gap-2 border-b py-1"
              >
                {rowSelectionCheckbox(job)}
                <span className="text-sm font-medium">{openButton(job)}</span>
                <span className="text-xs">{job.company}</span>
                <SourceCredit touch source={job.source} url={job.url} className="text-xs" />
                <span className="jobs-place">{job.location ?? "—"}</span>
                {scoreButton(job)}
                <UserActionBadge action={job.action} locale={locale} />
                <DupBadge locale={locale} job={job} onOpen={onOpenSimilarJob} />
                <span className="ms-auto">{actionCell(job)}</span>
              </li>
            );
          })}
        </ul>
        {virtualize && gridWindow.bottomSpacer > 0 ? (
          <div aria-hidden="true" style={{ height: gridWindow.bottomSpacer }} />
        ) : null}
      </div>
    );
  }

  return (
    <div
      ref={scrollRef}
      data-testid="jobs-viewport"
      data-virtual={virtualize}
      className={
        virtualize
          ? "jobs-viewport flex max-h-[72vh] flex-col gap-2 overflow-auto"
          : "jobs-viewport flex flex-col gap-2"
      }
      onScroll={(event) => {
        if (virtualize) {
          setScrollTop(event.currentTarget.scrollTop);
        }
      }}
    >
      <TooltipProvider delayDuration={400}>
        <div ref={rootRef} tabIndex={-1}>{content}</div>
      </TooltipProvider>
      <JobDrawer
        readOnly={readOnly}
        originalFilter={props.workbench?.filter}
        ownerId={props.ownerId}
        locale={locale}
        returnFocus={returnFocusRef}
        initialTab={searchParams?.get("detail") === "match" ? "match" : "summary"}
        onEditNote={workbench?.editNote}
        feedback={workbench?.feedback}
        open={drawerVisible}
        job={drawerVisible ? drawerJob : null}
        details={drawerDetails}
        publicCheck={props.publicCheck}
        busy={drawerBusy}
        previousJobId={previousJobId}
        nextJobId={nextJobId}
        onOpenJobChange={closeDrawer}
        onRowAction={onRowAction}
        onOpenSimilarJob={onOpenSimilarJob}
        onScore={onScore}
        scoreBusy={scoreBusy}
        profileReadiness={profileReadiness}
        onProfileRetry={onProfileRetry}
        onEvidenceChanged={props.onEvidenceChanged}
        scoreError={scoreError}
      />
    </div>
  );
}
