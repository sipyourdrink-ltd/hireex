"use client";

import * as React from "react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";

import type { Locale } from "@/i18n";
import type { JobAction, JobPostingDTO, JobSelection, JobSort, SortDirection } from "@/lib/jobs-api";
import {
  JOB_MESSAGE_KEYS,
  TOUCH_TARGET_CLASS,
  JobDrawer,
  jobText,
  type JobDrawerDetails,
} from "@/components/job-drawer";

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
  locale: Locale;
  jobs: JobPostingDTO[];
  total: number;
  presentation: JobPresentation;
  sort: JobSort;
  direction: SortDirection | null;
  onSortChange: (sort: JobSort, direction: SortDirection | null) => void;
  selection: string[];
  onSelectionChange: (ids: string[]) => void;
  allMatchingToken: string | null;
  onRequestAllMatching: () => void;
  onClearAllMatching: () => void;
  onRowAction: (action: JobAction, job: JobPostingDTO) => void;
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
  scoreError?: string | null;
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
  company: 160,
  source: 120,
  location: 140,
  posted: 120,
  score: 80,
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

const STATUS_KEYS = {
  open: JOB_MESSAGE_KEYS.statusOpen,
  saved: JOB_MESSAGE_KEYS.statusSaved,
  applied: JOB_MESSAGE_KEYS.statusApplied,
  interview: JOB_MESSAGE_KEYS.statusInterview,
  offer: JOB_MESSAGE_KEYS.statusOffer,
  rejected: JOB_MESSAGE_KEYS.statusRejected,
  skipped: JOB_MESSAGE_KEYS.statusSkipped,
} as const;

const VIRTUAL_THRESHOLD = 80;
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
  "button, a, input, select, textarea, [role='button'], [role='link'], [role='checkbox']";

export function JobsTable(props: JobsTableProps) {
  const {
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
    scoreError,
  } = props;

  const router = useRouter();
  const pathname = usePathname() || "/jobs";
  const searchParams = useSearchParams();

  const columns = effectiveColumns(preferences);
  const widths = effectiveWidths(preferences);

  const [activeIndex, setActiveIndex] = React.useState(0);
  const [columnsOpen, setColumnsOpen] = React.useState(false);
  const [closedFor, setClosedFor] = React.useState<string | null>(null);
  const [scrollTop, setScrollTop] = React.useState(0);
  const [measured, setMeasured] = React.useState<Geometry | null>(null);
  const rootRef = React.useRef<HTMLDivElement>(null);
  const scrollRef = React.useRef<HTMLDivElement>(null);
  const anchorIndexRef = React.useRef<number | null>(null);
  const anchorBaseRef = React.useRef<string[]>([]);
  const resizeRef = React.useRef<{
    column: JobColumn;
    startX: number;
    startWidth: number;
  } | null>(null);
  const cleanupResizeRef = React.useRef<(() => void) | null>(null);

  const pageIds = jobs.map((job) => job.id);
  const selected = new Set(selection);
  const allVisibleSelected = jobs.length > 0 && jobs.every((job) => selected.has(job.id));
  const showSelectAllMatching = allVisibleSelected && total > jobs.length && !allMatchingToken;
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

  function openJob(id: string) {
    setClosedFor(null);
    onOpenJobChange(id);
    const params = currentParams();
    params.set("job", id);
    router.replace(`${pathname}?${params.toString()}`, { scroll: false });
  }

  function closeDrawer(id: string | null) {
    if (id) {
      openJob(id);
      return;
    }
    setClosedFor(openJobId);
    onOpenJobChange(null);
    const params = currentParams();
    params.delete("job");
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
      if (active instanceof HTMLElement && active !== document.body) {
        returnFocusRef.current = active;
      }
    }
    wasVisibleRef.current = drawerVisible;
  }, [drawerVisible]);

  function resetAnchor() {
    anchorIndexRef.current = null;
    anchorBaseRef.current = [];
  }

  function toggleRow(id: string) {
    if (allMatchingToken) {
      onClearAllMatching();
    }
    if (selected.has(id)) {
      onSelectionChange(selection.filter((value) => value !== id));
      return;
    }
    const next = [...selection.filter((value) => pageIds.includes(value)), id];
    onSelectionChange(
      pageIds
        .filter((value) => next.includes(value))
        .concat(next.filter((value) => !pageIds.includes(value))),
    );
  }

  function selectAllVisible() {
    if (allMatchingToken) {
      onClearAllMatching();
    }
    onSelectionChange([...pageIds]);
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
    if (anchorIndexRef.current === null) {
      anchorIndexRef.current = from;
      anchorBaseRef.current = [...selection];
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
    if (target.closest(INTERACTIVE_SELECTOR)) {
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
          [current.column]: clampWidth(current.startWidth + (move.clientX - current.startX)),
        },
      });
    };
    const onUp = () => {
      resizeRef.current = null;
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", onUp);
      cleanupResizeRef.current = null;
    };
    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
    cleanupResizeRef.current = onUp;
  }

  const densityControls = (
    <div className="flex items-center gap-1">
      <span className="text-xs">{jobText(locale, JOB_MESSAGE_KEYS.densityLabel)}</span>
      {(["comfortable", "compact"] as const).map((density) => (
        <button
          key={density}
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
        </button>
      ))}
    </div>
  );

  const columnControls = (
    <div className="relative">
      <button
        type="button"
        data-testid="columns-toggle"
        aria-expanded={columnsOpen}
        className={TOUCH_TARGET_CLASS}
        onClick={() => setColumnsOpen((open) => !open)}
      >
        {jobText(locale, JOB_MESSAGE_KEYS.columnsLabel)}
      </button>
      {columnsOpen ? (
        <div
          role="group"
          aria-label={jobText(locale, JOB_MESSAGE_KEYS.columnsLabel)}
          className="absolute z-20 flex flex-col gap-1 border bg-background p-2"
        >
          {DEFAULT_JOB_COLUMNS.map((column) => (
            <label key={column} className="flex items-center gap-2 text-sm">
              <input
                type="checkbox"
                data-testid={`column-toggle-${column}`}
                checked={columns.includes(column)}
                onChange={(event) => {
                  const nextColumns = event.target.checked
                    ? DEFAULT_JOB_COLUMNS.filter(
                        (candidate) => candidate === column || columns.includes(candidate),
                      )
                    : columns.filter((candidate) => candidate !== column);
                  updatePreferences({
                    ...preferences,
                    columns: [...nextColumns],
                  });
                }}
              />
              {columnLabel(column)}
            </label>
          ))}
        </div>
      ) : null}
    </div>
  );

  const bulkTarget: JobSelection = allMatchingToken
    ? { kind: "all_matching", token: allMatchingToken }
    : { kind: "ids", ids: [...selection] };

  const bulkBar =
    selection.length > 0 || allMatchingToken ? (
      <div data-testid="bulk-bar" className="flex flex-wrap items-center gap-2">
        <span>
          {jobText(locale, JOB_MESSAGE_KEYS.bulkSelected, {
            count: allMatchingToken ? total : selection.length,
          })}
        </span>
        {BULK_ACTIONS.map((action) => (
          <button
            key={action}
            type="button"
            data-testid={`bulk-${action}`}
            data-job-action={action}
            className={TOUCH_TARGET_CLASS}
            onClick={() => onBulkAction(action, bulkTarget)}
          >
            {jobText(locale, `jobs.actions.${action}`)}
          </button>
        ))}
        {allMatchingToken ? (
          <button
            type="button"
            data-testid="clear-all-matching"
            className={TOUCH_TARGET_CLASS}
            onClick={onClearAllMatching}
          >
            {jobText(locale, JOB_MESSAGE_KEYS.clearMatching)}
          </button>
        ) : null}
      </div>
    ) : null;

  const toolbar = (
    <div className="flex flex-wrap items-center gap-2">
      {densityControls}
      {columnControls}
      {showSelectAllMatching ? (
        <button
          type="button"
          data-testid="select-all-matching"
          className={TOUCH_TARGET_CLASS}
          onClick={onRequestAllMatching}
        >
          {jobText(locale, JOB_MESSAGE_KEYS.selectMatching, { count: total })}
        </button>
      ) : null}
      {bulkBar}
    </div>
  );

  const actionButtons = (job: JobPostingDTO) => (
    <div className="flex flex-wrap items-center gap-1">
      {BULK_ACTIONS.map((action) => (
        <button
          key={action}
          type="button"
          data-job-action={action}
          data-touch-target="44"
          className={TOUCH_TARGET_CLASS}
          aria-pressed={job.action === action}
          onClick={() => onRowAction(action, job)}
        >
          {jobText(locale, `jobs.actions.${action}`)}
        </button>
      ))}
      <a
        data-open-original
        data-touch-target="44"
        className={TOUCH_TARGET_CLASS}
        href={job.url}
        target="_blank"
        rel="noopener noreferrer"
        aria-label={`${jobText(locale, JOB_MESSAGE_KEYS.original)}: ${job.title}`}
      >
        ↗
      </a>
      <button
        type="button"
        data-open-job
        data-touch-target="44"
        className={TOUCH_TARGET_CLASS}
        aria-label={jobText(locale, JOB_MESSAGE_KEYS.openJob, { title: job.title })}
        onClick={() => openJob(job.id)}
        tabIndex={-1}
      >
        …
      </button>
    </div>
  );

  const openButton = (job: JobPostingDTO) => (
    <button
      type="button"
      data-open-job
      data-touch-target="44"
      className={`${TOUCH_TARGET_CLASS} text-start font-medium underline`}
      onClick={() => openJob(job.id)}
    >
      {job.title}
    </button>
  );

  function rowSelectionCheckbox(job: JobPostingDTO) {
    return (
      <input
        type="checkbox"
        role="checkbox"
        data-touch-target="44"
        className={TOUCH_TARGET_CLASS}
        aria-label={jobText(locale, JOB_MESSAGE_KEYS.selectRow, { title: job.title })}
        checked={selected.has(job.id)}
        onChange={() => toggleRow(job.id)}
      />
    );
  }

  function columnResizeHandle(column: JobColumn) {
    return (
      <button
        type="button"
        data-resize-column={column}
        aria-label={jobText(locale, JOB_MESSAGE_KEYS.resizeColumn, { column: columnLabel(column) })}
        className="min-h-11 min-w-3 cursor-col-resize border-e"
        onPointerDown={(event) => startPointerResize(event, column)}
        onKeyDown={(event) => {
          if (event.key === "ArrowRight" || event.key === "ArrowLeft") {
            event.preventDefault();
            event.stopPropagation();
            resizeColumn(column, widths[column] + (event.key === "ArrowRight" ? 16 : -16));
          }
        }}
      >
        <span aria-hidden="true">↔</span>
      </button>
    );
  }

  function cellValue(column: JobColumn, job: JobPostingDTO): React.ReactNode {
    switch (column) {
      case "role":
        return job.title;
      case "company":
        return job.company;
      case "source":
        return job.source;
      case "location":
        return job.location ?? "—";
      case "posted":
        return formatDate(locale, job.posted_at);
      case "score":
        return job.score === null ? "—" : `${Math.round(job.score)}%`;
      case "status":
        return jobText(locale, STATUS_KEYS[job.action]);
      default:
        return null;
    }
  }

  const densityClass =
    preferences.density === "compact" ? "text-xs [&_td]:py-0.5" : "text-sm [&_td]:py-2";

  let content: React.ReactNode;
  if (presentation === "table") {
    content = (
      <div
        data-testid="jobs-table"
        data-presentation="table"
        data-density={preferences.density}
        className={densityClass}
      >
        {toolbar}
          <table className="w-full border-collapse">
            <caption className="sr-only">{jobText(locale, JOB_MESSAGE_KEYS.tableCaption)}</caption>
            <thead className="sticky top-0 z-10 bg-background">
              <tr>
                <th scope="col">
                  <input
                    type="checkbox"
                    role="checkbox"
                    data-touch-target="44"
                    className={TOUCH_TARGET_CLASS}
                    aria-label={jobText(locale, JOB_MESSAGE_KEYS.selectAll)}
                    checked={allVisibleSelected}
                    ref={(element) => {
                      if (element) {
                        element.indeterminate =
                          !allMatchingToken &&
                          selection.length > 0 &&
                          !allVisibleSelected;
                      }
                    }}
                    onChange={() => {
                      if (allMatchingToken) {
                        onClearAllMatching();
                      }
                      if (allVisibleSelected) {
                        onSelectionChange([]);
                      } else {
                        selectAllVisible();
                      }
                    }}
                  />
                </th>
                {columns.map((column) => {
                  const sortable = SORT_FOR_COLUMN[column] !== undefined;
                  return (
                    <th
                      key={column}
                      scope="col"
                      data-column={column}
                      aria-sort={ariaSort(column)}
                      style={{ width: widths[column] }}
                    >
                      <span className="inline-flex items-center gap-1">
                        {sortable ? (
                          <button
                            type="button"
                            className={TOUCH_TARGET_CLASS}
                            onClick={() => {
                              const next = nextSort(column);
                              onSortChange(next.sort, next.direction);
                            }}
                          >
                            {columnLabel(column)}
                          </button>
                        ) : (
                          columnLabel(column)
                        )}
                        {columnResizeHandle(column)}
                      </span>
                    </th>
                  );
                })}
                <th scope="col">{jobText(locale, JOB_MESSAGE_KEYS.columnsActions)}</th>
              </tr>
            </thead>
            <tbody>
              {virtualize && gridWindow.topSpacer > 0 ? (
                <tr aria-hidden="true">
                  <td
                    colSpan={columns.length + (columns.includes("role") ? 2 : 3)}
                    style={{ height: gridWindow.topSpacer }}
                  />
                </tr>
              ) : null}
              {visibleJobs.map((job, offset) => {
                const index = gridWindow.start + offset;
                return (
                  <tr
                    key={job.id}
                    data-job-id={job.id}
                    data-row-index={index}
                    tabIndex={index === activeRowIndex ? 0 : -1}
                    aria-selected={selected.has(job.id)}
                    onKeyDown={(event) => onRowKeyDown(event, index)}
                  >
                    <td>{rowSelectionCheckbox(job)}</td>
                    {!columns.includes("role") ? (
                      <th scope="row" className="sr-only">
                        {job.title}
                      </th>
                    ) : null}
                    {columns.map((column) =>
                      column === "role" ? (
                        <th key={column} scope="row" style={{ width: widths[column] }}>
                          {cellValue(column, job)}
                        </th>
                      ) : (
                        <td key={column} style={{ width: widths[column] }}>
                          {cellValue(column, job)}
                        </td>
                      ),
                    )}
                    <td>{actionButtons(job)}</td>
                  </tr>
                );
              })}
              {virtualize && gridWindow.bottomSpacer > 0 ? (
                <tr aria-hidden="true">
                  <td
                    colSpan={columns.length + (columns.includes("role") ? 2 : 3)}
                    style={{ height: gridWindow.bottomSpacer }}
                  />
                </tr>
              ) : null}
            </tbody>
          </table>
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
                onKeyDown={(event) => onRowKeyDown(event, index)}
                className="flex flex-col gap-2 border p-3"
              >
                <div className="flex items-start justify-between gap-2">
                  <h3 className="text-sm font-medium">{openButton(job)}</h3>
                  {rowSelectionCheckbox(job)}
                </div>
                <p className="text-xs text-muted-foreground">
                  {job.company} · {job.location ?? "—"}
                </p>
                <p className="text-xs">
                  {job.source} · {formatDate(locale, job.posted_at)}
                </p>
                {job.score === null ? null : <p className="text-sm">{Math.round(job.score)}%</p>}
                {actionButtons(job)}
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
                onKeyDown={(event) => onRowKeyDown(event, index)}
                className="flex flex-wrap items-center gap-2 border-b py-1"
              >
                {rowSelectionCheckbox(job)}
                <span className="text-sm font-medium">{openButton(job)}</span>
                <span className="text-xs">{job.company}</span>
                <span className="text-xs">{job.source}</span>
                <span className="text-xs">
                  {job.score === null ? "—" : `${Math.round(job.score)}%`}
                </span>
                <span className="text-xs">{jobText(locale, STATUS_KEYS[job.action])}</span>
                {actionButtons(job)}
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
      className={
        virtualize
          ? "flex max-h-[72vh] flex-col gap-2 overflow-auto"
          : "flex flex-col gap-2"
      }
      onScroll={(event) => {
        if (virtualize) {
          setScrollTop(event.currentTarget.scrollTop);
        }
      }}
    >
      <div ref={rootRef}>{content}</div>
      <JobDrawer
        locale={locale}
        returnFocus={returnFocusRef}
        open={drawerOpen}
        job={drawerVisible ? drawerJob : null}
        details={drawerDetails}
        busy={drawerBusy}
        previousJobId={previousJobId}
        nextJobId={nextJobId}
        onOpenJobChange={closeDrawer}
        onRowAction={onRowAction}
        onOpenSimilarJob={onOpenSimilarJob}
        onScore={onScore}
        scoreBusy={scoreBusy}
        scoreError={scoreError}
      />
    </div>
  );
}
