"use client";

import * as React from "react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";

import { ArrowDown, ArrowUp, Bookmark, Check, ChevronsUpDown, Ellipsis, X } from "lucide-react";

import type { Locale } from "@/i18n";
import {
  jobFilterFromSearchParams,
  type JobFilter,
} from "@/lib/job-filters";
import type { JobAction, JobPostingDTO, JobSelection, JobSort, SortDirection } from "@/lib/jobs-api";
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
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { EmptyState } from "@/components/ui/empty-state";
import { UserActionBadge } from "@/components/user-action-badge";
import laneCopy from "@/messages/lanes/wave4.json";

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
const QUICK_ACTIONS = [
  { action: "saved", icon: Bookmark },
  { action: "applied", icon: Check },
  { action: "skipped", icon: X },
] as const;

type LaneKey = keyof (typeof laneCopy)["en"];

/** Lane copy is read directly until the coordinator merges it into the catalogs. */
function tc(locale: Locale, key: LaneKey): string {
  const catalog = laneCopy[locale] as Partial<Record<LaneKey, string>>;
  return catalog[key] ?? laneCopy.en[key];
}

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
  "button, a, input, select, textarea, [role='button'], [role='link'], [role='checkbox'], [role='menuitem'], [role='menuitemcheckbox'], [role='menuitemradio'], [role='option'], [role='switch'], [role='tab']";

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
  const [columnsOpen, setColumnsOpen] = React.useState(false);
  const [closedFor, setClosedFor] = React.useState<string | null>(null);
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
    <div className="jobs-density-control">
      <span className="text-xs">{jobText(locale, JOB_MESSAGE_KEYS.densityLabel)}</span>
      {(["comfortable", "compact"] as const).map((density) => (
        <button
          key={density}
          type="button"
          data-testid={`density-${density}`}
          aria-pressed={preferences.density === density}
          className={`control ${TOUCH_TARGET_CLASS}`}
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
        className={`control ${TOUCH_TARGET_CLASS}`}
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
    <div className="flex w-full flex-col gap-2">
      <div className="flex flex-wrap items-center gap-2">
        {densityControls}
        {columnControls}
        <ScoreRangePopover controls={filterControls} noMatches={jobs.length === 0} />
        <PostedAfterPopover controls={filterControls} noMatches={jobs.length === 0} />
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
      <ActiveFilterChips controls={filterControls} />
    </div>
  );

  const actionCell = (job: JobPostingDTO) => (
    <div
      data-testid={`job-actions-${job.id}`}
      className="flex flex-nowrap items-center justify-end gap-1 whitespace-nowrap"
    >
      {QUICK_ACTIONS.map(({ action, icon: Icon }) => {
        const label = jobText(locale, `jobs.actions.${action}`);
        return (
          <button
            key={action}
            type="button"
            data-quick-action={action}
            data-touch-target="44"
            className={`${TOUCH_TARGET_CLASS} inline-flex items-center justify-center rounded-md text-muted-foreground hover:bg-accent hover:text-foreground focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring`}
            aria-label={`${label}: ${job.title}`}
            title={label}
            onClick={(event) => {
              event.stopPropagation();
              onRowAction(action, job);
            }}
          >
            <Icon className="size-4" aria-hidden="true" />
          </button>
        );
      })}
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <button
            type="button"
            data-touch-target="44"
            className={`${TOUCH_TARGET_CLASS} inline-flex items-center justify-center rounded-md px-2 text-sm hover:bg-muted focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring`}
            aria-label={jobText(locale, JOB_MESSAGE_KEYS.columnsActions)}
            aria-haspopup="menu"
          >
            <Ellipsis aria-hidden="true" className="size-4" />
          </button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end" className="w-44">
          {BULK_ACTIONS.map((action) => (
            <DropdownMenuCheckboxItem
              key={action}
              checked={job.action === action}
              data-job-action={action}
              onCheckedChange={() => onRowAction(action, job)}
            >
              {jobText(locale, `jobs.actions.${action}`)}
            </DropdownMenuCheckboxItem>
          ))}
          <DropdownMenuSeparator />
          <DropdownMenuItem asChild>
            <a
              data-open-original
              data-touch-target="44"
              className="flex w-full cursor-default items-center gap-1.5"
              href={job.url}
              target="_blank"
              rel="noopener noreferrer"
              aria-label={`${jobText(locale, JOB_MESSAGE_KEYS.original)}: ${job.title}`}
            >
              {jobText(locale, JOB_MESSAGE_KEYS.original)}
            </a>
          </DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>
    </div>
  );

  const openButton = (job: JobPostingDTO) => (
    <span data-testid={`open-job-title-${job.id}`} className="font-medium">
      {job.title}
    </span>
  );

  function rowSelectionCheckbox(job: JobPostingDTO) {
    return (
      <label
        data-touch-target="44"
        className={`${TOUCH_TARGET_CLASS} inline-flex items-center justify-center`}
      >
        <input
          type="checkbox"
          role="checkbox"
          className="size-4 shrink-0 accent-foreground"
          aria-label={jobText(locale, JOB_MESSAGE_KEYS.selectRow, { title: job.title })}
          checked={selected.has(job.id)}
          onChange={() => toggleRow(job.id)}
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
            resizeColumn(column, widths[column] + (event.key === "ArrowRight" ? 16 : -16));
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
            <span className="min-w-0 flex-1 truncate" title={job.title}>{job.title}</span>
            <DupBadge job={job} onOpen={onOpenSimilarJob} />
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
          <span className="block truncate" title={job.source}>
            {job.source}
          </span>
        );
      case "location":
        return (
          <span className="block truncate" title={job.location ?? ""}>
            {job.location ?? "—"}
          </span>
        );
      case "posted":
        return <span className="tabular-nums">{formatDate(locale, job.posted_at)}</span>;
      case "score":
        return (
          <span className="tabular-nums">
            <ScoreBadge score={job.score} locale={locale} />
          </span>
        );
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
  const densityCellClass = preferences.density === "compact" ? "py-0.5" : "py-2";

  const emptyState = (
    <EmptyState
      title={tc(locale, "jobs.empty.title")}
      description={tc(locale, "jobs.empty.body")}
      action={
        <button
          type="button"
          className={TOUCH_TARGET_CLASS}
          onClick={() => router.replace(pathname, { scroll: false })}
        >
          {tc(locale, "jobs.empty.action")}
        </button>
      }
    />
  );

  let content: React.ReactNode;
  if (jobs.length === 0) {
    content = emptyState;
  } else if (presentation === "table") {
    const gridMinWidth =
      48 + columns.reduce((sum, column) => sum + widths[column], 0) + 120;
    content = (
      <div
        data-testid="jobs-table"
        data-presentation="table"
        data-density={preferences.density}
        data-grid="true"
        className={densityClass}
      >
        {toolbar}
        <div
          ref={gridScrollRef}
          data-testid="jobs-grid-scroll"
          role="region"
          tabIndex={0}
          aria-label={jobText(locale, JOB_MESSAGE_KEYS.tableCaption)}
          className="jobs-grid-scroll overflow-x-auto overflow-y-hidden rounded-lg border border-border bg-card shadow-sm"
        >
          <table
            className="w-full table-fixed border-collapse"
            style={{ minWidth: gridMinWidth }}
          >
            <caption className="sr-only">{jobText(locale, JOB_MESSAGE_KEYS.tableCaption)}</caption>
            <colgroup>
              <col style={{ width: 48 }} />
              {columns.map((column) => (
                <col key={column} style={{ width: widths[column] }} />
              ))}
              <col style={{ width: 120 }} />
            </colgroup>
            <thead className="sticky top-0 z-10 border-b border-border bg-background">
              <tr>
                <th scope="col" className="p-0 align-middle">
                  <label
                    data-touch-target="44"
                    className={`${TOUCH_TARGET_CLASS} inline-flex items-center justify-center`}
                  >
                    <input
                      type="checkbox"
                      role="checkbox"
                      className="size-4 shrink-0 accent-foreground"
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
                  </label>
                </th>
                {columns.map((column) => {
                  const sortable = SORT_FOR_COLUMN[column] !== undefined;
                  const sortState = ariaSort(column);
                  return (
                    <th
                      key={column}
                      scope="col"
                      data-column={column}
                      aria-sort={sortState}
                      style={{ width: widths[column] }}
                      className="bg-background px-2 py-1 text-start align-middle text-xs font-medium text-muted-foreground"
                    >
                      <span className="flex min-w-0 items-center gap-1">
                        {sortable ? (
                          <button
                            type="button"
                            data-touch-target="44"
                            className={`${TOUCH_TARGET_CLASS} inline-flex min-w-0 items-center gap-1 rounded-sm font-medium transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring hover:text-foreground`}
                            onClick={() => {
                              const next = nextSort(column);
                              onSortChange(next.sort, next.direction);
                            }}
                          >
                            <span className="truncate">{columnLabel(column)}</span>
                            <span data-sort-indicator data-sort-state={sortState} className="shrink-0">
                              {sortState === "ascending" ? (
                                <ArrowUp aria-hidden="true" className="size-3.5" />
                              ) : sortState === "descending" ? (
                                <ArrowDown aria-hidden="true" className="size-3.5" />
                              ) : (
                                <ChevronsUpDown aria-hidden="true" className="size-3.5 opacity-60" />
                              )}
                            </span>
                          </button>
                        ) : (
                          <span className="min-w-0 truncate">{columnLabel(column)}</span>
                        )}
                        {columnResizeHandle(column)}
                      </span>
                    </th>
                  );
                })}
                <th
                  scope="col"
                  className="bg-background px-2 py-1 text-end align-middle text-xs font-medium text-muted-foreground"
                >
                  {jobText(locale, JOB_MESSAGE_KEYS.columnsActions)}
                </th>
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
                    className="cursor-pointer border-b border-border/70 align-middle transition-colors duration-150 hover:bg-muted/60 focus-visible:bg-muted/60 focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-ring data-[aria-selected=true]:bg-accent/70 motion-reduce:transition-none"
                    onClick={(event) => {
                      if (!(event.target as HTMLElement).closest(INTERACTIVE_SELECTOR)) {
                        openJob(job.id);
                      }
                    }}
                    onKeyDown={(event) => onRowKeyDown(event, index)}
                  >
                    <td className="p-0 align-middle">{rowSelectionCheckbox(job)}</td>
                    {!columns.includes("role") ? (
                      <th scope="row" className="sr-only">
                        {job.title}
                      </th>
                    ) : null}
                    {columns.map((column) =>
                      column === "role" ? (
                        <th
                          key={column}
                          scope="row"
                          data-cell={column}
                          style={{ width: widths[column] }}
                          className={`min-w-0 max-w-0 truncate px-2 ${densityCellClass} text-start align-middle font-normal`}
                        >
                          {cellValue(column, job)}
                        </th>
                      ) : (
                        <td
                          key={column}
                          data-cell={column}
                          style={{ width: widths[column] }}
                          className={`min-w-0 max-w-0 truncate px-2 ${densityCellClass} text-start align-middle ${
                            column === "posted" || column === "score" ? "tabular-nums" : ""
                          }`}
                        >
                          {cellValue(column, job)}
                        </td>
                      ),
                    )}
                    <td className="px-2 py-0 text-end align-middle">
                      {actionCell(job)}
                    </td>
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
        {gridCanScroll ? (
          <p className="jobs-scroll-hint" data-testid="jobs-scroll-hint">
            {tc(locale, "jobs.scrollHint")}
          </p>
        ) : null}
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
                  if (!(event.target as HTMLElement).closest(INTERACTIVE_SELECTOR)) {
                    openJob(job.id);
                  }
                }}
                onKeyDown={(event) => onRowKeyDown(event, index)}
                className="flex cursor-pointer flex-col gap-2 border p-3"
              >
                <div className="flex items-start justify-between gap-2">
                  <h3 className="text-sm font-medium">{openButton(job)}</h3>
                  {rowSelectionCheckbox(job)}
                </div>
                <p className="flex flex-wrap items-center gap-1.5 text-xs text-muted-foreground">
                  <span>{job.company} · {job.location ?? "—"}</span>
                  <DupBadge job={job} onOpen={onOpenSimilarJob} />
                </p>
                <p className="text-xs">
                  {job.source} · {formatDate(locale, job.posted_at)}
                </p>
                <div className="flex flex-wrap items-center gap-1.5">
                  <ScoreBadge score={job.score} locale={locale} />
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
                  if (!(event.target as HTMLElement).closest(INTERACTIVE_SELECTOR)) {
                    openJob(job.id);
                  }
                }}
                onKeyDown={(event) => onRowKeyDown(event, index)}
                className="flex cursor-pointer flex-wrap items-center gap-2 border-b py-1"
              >
                {rowSelectionCheckbox(job)}
                <span className="text-sm font-medium">{openButton(job)}</span>
                <span className="text-xs">{job.company}</span>
                <span className="text-xs">{job.source}</span>
                <ScoreBadge score={job.score} locale={locale} />
                <UserActionBadge action={job.action} locale={locale} />
                <DupBadge job={job} onOpen={onOpenSimilarJob} />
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
