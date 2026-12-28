"use client";

import * as React from "react";
import { ChevronDown, Columns3, Search, Shuffle, SlidersHorizontal, TextSearch, Undo2, X } from "lucide-react";
import { ActiveFilterChips, clearAllFilterParams } from "@/components/active-filter-chips";
import { ScoreRangeFields } from "@/components/score-range-popover";
import { PostedAfterFields } from "@/components/posted-after-popover";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { Sheet, SheetContent, SheetTitle, SheetTrigger } from "@/components/ui/sheet";
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from "@/components/ui/tooltip";
import { jobsLabels } from "@/lib/jobs-refinement";
import { usePathname, useRouter, useSearchParams } from "next/navigation";

import { AppShell } from "@/components/app-shell";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { NativeSelect } from "@/components/ui/native-select";
import { Textarea } from "@/components/ui/textarea";
import { Tabs, TabsList, TabsTrigger, TabsContent } from "@/components/ui/tabs";
import { readProfileReadiness, type ProfileReadiness } from "@/lib/profile-readiness";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogTitle,
} from "@/components/ui/dialog";
import {
  JOB_MESSAGE_KEYS,
  useDesktopViewport,
  evaluationToDrawerDetails,
  jobText,
  scoreErrorText,
} from "@/components/job-drawer";
import {
  JobsTable,
  JobsViewControls,
  VIRTUAL_THRESHOLD,
  loadJobsPreferences,
  type JobPresentation,
  type JobsViewPreferences,
} from "@/components/jobs-table";
import { useAccount } from "@/lib/account";
import { demoCopyFor } from "@/lib/demo-copy";
import { DEMO_CATALOG, demoStart, mixedDemoJobs } from "@/lib/demo-jobs";
import { isHostedDemo, useDemoMode } from "@/lib/use-demo-mode";
import { useExperience } from "@/lib/use-experience";
import {
  DEFAULT_JOB_SORT,
  JOB_ACTIONS,
  WORK_TYPES,
  isSortableJobSort,
  jobFilterFromSearchParams,
  jobFilterToSearchParams,
  type JobAction,
  type JobFilter,
  type SortDirection,
  type WorkType,
} from "@/lib/job-filters";
import {
  JobsRequestError,
  applyJobs,
  createJobSelection,
  createSavedView,
  deleteSavedView,
  getJobDetail,
  getJobState,
  listJobs,
  listSavedViews,
  scoreJob,
  undoJobs,
  updateJobNote,
  type JobDetailDTO,
  type JobPostingDTO,
  type JobSelection,
  type SavedViewDTO,
} from "@/lib/jobs-api";
import { localePath, type Locale } from "@/i18n";
import laneCopy from "@/messages/lanes/jobs-workbench.json";
import replyCopy from "@/messages/lanes/reply-suggestion.json";

type ListError = { key: string; kind: "error" | "offline"; message: string };

const DEFAULT_PREFERENCES: JobsViewPreferences = {
  columns: ["role", "company", "source", "location", "posted", "score", "status"],
  density: "comfortable",
};

const WORK_TYPE_KEYS = {
  onsite: JOB_MESSAGE_KEYS.workTypeOnsite,
  hybrid: JOB_MESSAGE_KEYS.workTypeHybrid,
  remote: JOB_MESSAGE_KEYS.workTypeRemote,
} as const;

const VIEW_KEYS = {
  table: JOB_MESSAGE_KEYS.viewTable,
  cards: JOB_MESSAGE_KEYS.viewCards,
  compact: JOB_MESSAGE_KEYS.viewCompact,
} as const;

/* The filter-view namespace is part of the URL contract. `/jobs` uses only the
 * default "all" view with no `view` param; legacy routes pin one view through
 * the `initialView` prop instead. */
export const JOB_VIEW_PARAM = "view";
export const ALL_VIEW = "all";
export const JOB_VIEWS = [
  "all",
  "review",
  "saved",
  "next",
  "applied",
  "interview",
  "offer",
  "rejected",
  "skipped",
  "archived",
] as const;
export type JobView = (typeof JOB_VIEWS)[number];

/* Views shown as tabs in every mode. The former nav destinations "Review"
 * (triage) and "Applications" (history) are now these same filter views. */
const WORKBENCH_TABS: readonly JobView[] = ["all", "review", "saved", "applied", "archived"];

const JOB_VIEW_SET: ReadonlySet<string> = new Set(JOB_VIEWS);

export function isJobView(value: unknown): value is JobView {
  return typeof value === "string" && JOB_VIEW_SET.has(value);
}

function isAbort(error: unknown) {
  return error instanceof Error && error.name === "AbortError";
}

function visibleFilter(filter: JobFilter): JobFilter {
  const copy: JobFilter = { ...filter };
  delete copy.page;
  delete copy.page_size;
  return copy;
}

/* Mode UX: guided sees plain labels and only the necessary actions; standard
 * and power retain the advanced filters and selection controls. */
const TABS_BY_MODE: Record<"guided" | "standard" | "power", readonly JobView[]> = {
  guided: ["all", "review", "saved", "applied"],
  standard: WORKBENCH_TABS,
  power: WORKBENCH_TABS,
};


function JobsPanel({ locale, kind, children }: {
  locale: Locale;
  kind: "view" | "filters";
  children: (close: () => void) => React.ReactNode;
}) {
  const [open, setOpen] = React.useState(false);
  const desktop = useDesktopViewport();
  const copy = jobsLabels(locale);
  const Icon = kind === "view" ? Columns3 : SlidersHorizontal;
  const trigger = (
    <Button type="button" variant="outline" data-testid={`jobs-${kind}`}>
      <Icon aria-hidden="true" />{copy[kind]}<ChevronDown className="size-3.5" aria-hidden="true" />
    </Button>
  );
  const close = () => setOpen(false);
  const dir = locale === "he" ? "rtl" : "ltr";
  const body = (
    <>
      <div className="jobs-panel-head">
        {desktop ? <h2>{copy[kind]}</h2> : <SheetTitle>{copy[kind]}</SheetTitle>}
        <Button type="button" variant="ghost" className="jobs-icon" aria-label={jobText(locale, JOB_MESSAGE_KEYS.drawerClose)}
          onClick={close}><X aria-hidden="true" /></Button>
      </div>
      {children(close)}
    </>
  );
  return desktop ? (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>{trigger}</PopoverTrigger>
      <PopoverContent dir={dir} className="jobs-panel" aria-label={copy[kind]} align="end" collisionPadding={12}>
        {body}
      </PopoverContent>
    </Popover>
  ) : (
    <Sheet open={open} onOpenChange={setOpen}>
      <SheetTrigger asChild>{trigger}</SheetTrigger>
      <SheetContent side="bottom" dir={dir} showCloseButton={false} className="jobs-panel" aria-describedby={undefined}>
        {body}
      </SheetContent>
    </Sheet>
  );
}

/** The entire form is a local draft. Escape discards it, submit navigates once. */
function JobsFilterForm({ locale, filter, close, update, advanced, allowStatus }: {
  locale: Locale;
  filter: JobFilter;
  close: () => void;
  update: (mutate: (params: URLSearchParams) => void) => void;
  advanced: boolean;
  allowStatus: boolean;
}) {
  const copy = jobsLabels(locale);
  const [min, setMin] = React.useState(String(filter.min_score ?? ""));
  const [max, setMax] = React.useState(String(filter.max_score ?? ""));
  const [after, setAfter] = React.useState(filter.posted_from ?? null);
  const invalid = min !== "" && max !== "" && Number(min) > Number(max);
  return (
    <form className="jobs-panel-form" onSubmit={(event) => {
      event.preventDefault();
      if (invalid) return;
      const form = new FormData(event.currentTarget);
      update((params) => {
        const fields: Record<string, string | null> = { min_score: min, max_score: max, posted_from: after };
        for (const key of ["action", "work_type"]) {
          if (form.has(key)) fields[key] = String(form.get(key));
        }
        for (const [key, value] of Object.entries(fields)) {
          if (value) params.set(key, value);
          else params.delete(key);
        }
        params.delete("page");
      });
      close();
    }}>
      <ScoreRangeFields locale={locale} minDraft={min} maxDraft={max}
        onChange={(lo, hi) => { setMin(lo); setMax(hi); }} />
      {invalid ? <p role="alert">{copy.invalid}</p> : null}
      <PostedAfterFields locale={locale} value={after} setPostedAfter={setAfter} />
      {advanced && allowStatus ? (
        <label>
          {jobText(locale, JOB_MESSAGE_KEYS.actionFilter)}
          <NativeSelect name="action" defaultValue={filter.action ?? ""}>
            <option value="">{jobText(locale, JOB_MESSAGE_KEYS.anyAction)}</option>
            {JOB_ACTIONS.map((action) => (
              <option key={action} value={action}>{jobText(locale, `jobs.status.${action}`)}</option>
            ))}
          </NativeSelect>
        </label>
      ) : null}
      {advanced ? (
        <label>
          {jobText(locale, JOB_MESSAGE_KEYS.workTypeFilter)}
          <NativeSelect name="work_type" defaultValue={filter.work_type ?? ""}>
            <option value="">{jobText(locale, JOB_MESSAGE_KEYS.anyWorkType)}</option>
            {WORK_TYPES.map((workType: WorkType) => (
              <option key={workType} value={workType}>{jobText(locale, WORK_TYPE_KEYS[workType])}</option>
            ))}
          </NativeSelect>
        </label>
      ) : null}
      <Button type="submit">{copy.apply}</Button>
    </form>
  );
}

export type JobsWorkbenchProps = {
  locale: Locale;
  /** Canonical path of the surface that mounts this workbench. */
  basePath?: string;
  /** Filter view pinned by a legacy alias route (e.g. /triage, /applied). */
  initialView?: JobView;
  /** Path of the canonical /jobs surface, for the nav highlight. */
  rootPath?: string;
  /** Page size applied to the list request. */
  pageSize?: number;
  children?: React.ReactNode;
};

export function jobFilterFromSearchParamsAndView(
  params: URLSearchParams,
  view: JobView,
): JobFilter {
  const filter = jobFilterFromSearchParams(params);
  switch (view) {
    case "all":
      return filter;
    case "review":
    case "next":
      return { ...filter, action: "open", archived: false, closed: false };
    case "saved":
      return { ...filter, action: "saved", archived: false };
    case "archived":
      return { ...filter, action: undefined, archived: true };
    default:
      return { ...filter, action: view, archived: undefined };
  }
}

export function JobsWorkbench({
  locale,
  basePath,
  initialView = "all",
  rootPath,
  pageSize = 20,
  children,
}: JobsWorkbenchProps) {
  const router = useRouter();
  const pathname = usePathname() ?? basePath ?? rootPath ?? localePath(locale, "/jobs");
  const routePath = localePath(locale, basePath ?? pathname);
  const searchParams = useSearchParams();
  const account = useAccount();
  const demoMode = useDemoMode();
  const readOnly = demoMode !== "regular";
  const experience = useExperience();

  const searchString = searchParams?.toString() ?? "";
  // A `view` param in the URL wins (saved-view apply jumps tabs this way);
  // a pinned initialView is the fallback for legacy surfaces that use
  // `tab=`/`status=` or a bare alias path and carry no `view` param.
  const view: JobView = React.useMemo(() => {
    const params = new URLSearchParams(searchString);
    const rawView = params.get(JOB_VIEW_PARAM);
    if (rawView !== null && isJobView(rawView)) {
      return rawView;
    }
    if (initialView !== "all") {
      return initialView;
    }
    // Unfiltered canonical base (/jobs) uses the "all" default.
    return "all";
  }, [searchString, initialView]);
  const filter = React.useMemo(() => {
    const params = new URLSearchParams(searchString);
    const parsed = jobFilterFromSearchParamsAndView(params, view);
    // `direction` is only valid with canonical sortable tokens.
    if (parsed.direction && !isSortableJobSort(parsed.sort ?? DEFAULT_JOB_SORT)) {
      delete parsed.direction;
    }
    return parsed;
  }, [searchString, view]);
  const filterKey = React.useMemo(() => jobFilterToSearchParams(filter).toString(), [filter]);
  const effectiveFilter = React.useMemo(
    () => jobFilterFromSearchParams(new URLSearchParams(filterKey)),
    [filterKey],
  );
  const openJobId = searchParams?.get("job") ?? null;

  const [reloadToken, setReloadToken] = React.useState(0);

  // Named before the detail effect so the 404 drop can call it; it also
  // refetches on a no-op URL change (same-query resubmit / filter retry)
  // where a URL diff alone would never retrigger the list effect.
  const replaceParams = React.useCallback(
    (mutate: (params: URLSearchParams) => void) => {
      const current = searchParams?.toString() ?? "";
      const params = new URLSearchParams(current);
      mutate(params);
      const queryString = params.toString();
      if (queryString === current) {
        setReloadToken((value) => value + 1);
      }
      const href = queryString ? `${routePath}?${queryString}` : routePath;
      // Next synchronizes replaceState with useSearchParams. A full router
      // transition on a static export can reload the document on mobile,
      // dropping selection, scroll position and the element to refocus.
      if (window.location.pathname === routePath) {
        window.history.replaceState(null, "", href);
      } else {
        router.replace(href, { scroll: false });
      }
    },
    [routePath, router, searchParams],
  );

  const copy = jobsLabels(locale);
  const [showReasons, setShowReasons] = React.useState(false);
  const searchRef = React.useRef<HTMLInputElement>(null);
  const [presentation, setPresentation] = React.useState<JobPresentation>("table");
  const [preferences, setPreferences] = React.useState<JobsViewPreferences>(DEFAULT_PREFERENCES);

  const [loaded, setLoaded] = React.useState<{
    key: string;
    items: JobPostingDTO[];
    total: number;
    hasNext: boolean;
  } | null>(null);
  const [listError, setListError] = React.useState<ListError | null>(null);
  const [refreshing, setRefreshing] = React.useState(false);
  // Only the unfiltered demo can be mixed locally. Leave explicit ordering,
  // searches, filtered views and catalogs beyond the API cap to the server.
  const [incompleteCatalog, setIncompleteCatalog] = React.useState(false);
  const [start, setStart] = React.useState(0);
  const size = effectiveFilter.page_size ?? pageSize;
  const canMix = demoMode === "demo" && !incompleteCatalog && view === ALL_VIEW &&
    size <= DEMO_CATALOG.page_size && Object.keys(visibleFilter(filter)).every(
      (key) => key === "sort" || key === "direction",
    );
  const mixed = canMix && !filter.sort && !filter.direction;
  const listKey = mixed ? "demo-mix" : filterKey;
  const listFilter = mixed ? DEMO_CATALOG : effectiveFilter;
  const waitForHostedDemo = demoMode === "checking" && isHostedDemo();
  const demoJobs = React.useMemo(() => mixed && loaded?.key === listKey
    ? mixedDemoJobs(loaded.items, start) : null, [mixed, loaded, listKey, start]);
  const offset = ((filter.page ?? 1) - 1) * size;
  const pageData = React.useMemo(() => demoJobs && loaded ? {
    ...loaded, items: demoJobs.slice(offset, offset + size), hasNext: offset + size < demoJobs.length,
  } : loaded, [demoJobs, loaded, offset, size]);
  const demoIndex = demoJobs?.findIndex((job) => job.id === openJobId) ?? -1;
  // The loaded page is not the selection scope. Use the same unpaginated
  // filter that is sent when minting a server-side all-matching token.
  const selectionKey = jobFilterToSearchParams(visibleFilter(effectiveFilter)).toString();

  const [selectionState, setSelectionState] = React.useState<{
    key: string;
    ids: string[];
    token: string | null;
  }>({ key: selectionKey, ids: [], token: null });
  const selectionRequest = React.useRef<AbortController | null>(null);
  const cancelSelectionRequest = React.useCallback(() => {
    selectionRequest.current?.abort();
    selectionRequest.current = null;
  }, []);
  React.useEffect(() => cancelSelectionRequest, [selectionKey, cancelSelectionRequest]);

  const [searchDraft, setSearchDraft] = React.useState<string | null>(null);
  const [searchDraftKey, setSearchDraftKey] = React.useState<string | null>(null);
  if (searchDraftKey !== (filter.q ?? null)) {
    setSearchDraft(filter.q ?? null);
    setSearchDraftKey(filter.q ?? null);
  }
  const searchValue = searchDraft ?? filter.q ?? "";

  const [undoToken, setUndoToken] = React.useState<string | null>(null);
  const [actionError, setActionError] = React.useState<string | null>(null);
  const [actionStatus, setActionStatus] = React.useState<string | null>(null);
  const rowToRestore = React.useRef<{ index: number; key: string } | null>(null);
  const actionTrigger = React.useRef<HTMLElement | null>(null);
  const undoOrigin = React.useRef<{ id: string; key: string } | null>(null);
  const listRef = React.useRef<HTMLElement>(null);
  const mutation = React.useRef(false);
  const [selectionError, setSelectionError] = React.useState<string | null>(null);

  const [detailState, setDetailState] = React.useState<{
    id: string;
    value: JobDetailDTO;
  } | null>(null);
  const [detailErrorState, setDetailErrorState] = React.useState<{
    id: string;
    message: string;
  } | null>(null);
  /** Notice for a deep-linked open item that does not exist (404): the link
   * is dropped so the drawer closes, but the notice outlives the param. */
  const [invalidOpenNotice, setInvalidOpenNotice] = React.useState<{
    id: string;
    message: string;
  } | null>(null);
  const [scoreState, setScoreState] = React.useState<{
    id: string;
    status: "idle" | "loading" | "error";
    error: unknown;
  } | null>(null);
  const scoreInFlightRef = React.useRef<string | null>(null);
  const scoreControllerRef = React.useRef<AbortController | null>(null);
  const [profileState, setProfileState] = React.useState<{ id: string | null; value: ProfileReadiness }>({ id: null, value: "loading" });
  const [profileRetry, setProfileRetry] = React.useState(0);
  const profileReadVersion = React.useRef(0);
  const profileReadController = React.useRef<AbortController | null>(null);
  // Closing invalidates the saved readiness too: reopening the same ID must
  // wait for its own read instead of briefly reusing a previous open session.
  if (profileState.id !== openJobId) {
    setProfileState({ id: openJobId, value: "loading" });
  }
  const profileGate: ProfileReadiness = profileState.id === openJobId ? profileState.value : "loading";

  React.useEffect(() => {
    if (!openJobId || readOnly) return;
    const id = openJobId;
    const version = ++profileReadVersion.current;
    const request = new AbortController();
    profileReadController.current = request;
    void readProfileReadiness(request.signal).then((value) => {
      if (!request.signal.aborted && profileReadVersion.current === version) {
        setProfileState({ id, value });
      }
    });
    return () => {
      request.abort();
      if (profileReadController.current === request) profileReadController.current = null;
    };
  }, [openJobId, profileRetry, readOnly]);

  const cancelScore = React.useCallback(() => {
    const request = scoreControllerRef.current;
    if (!request) return;
    const id = scoreInFlightRef.current;
    request.abort();
    scoreControllerRef.current = null;
    scoreInFlightRef.current = null;
    setScoreState((current) => current?.id === id && current.status === "loading" ? null : current);
  }, []);

  React.useEffect(() => () => cancelScore(), [openJobId, cancelScore]);

  function cancelDrawerRequests() {
    cancelScore();
    profileReadController.current?.abort();
    profileReadVersion.current += 1;
    setProfileState({ id: openJobId, value: "loading" });
  }

  function retryProfile() {
    setProfileState({ id: openJobId, value: "loading" });
    setProfileRetry((value) => value + 1);
  }
  const loadingDetailRef = React.useRef<string | null>(null);
  const loadingReloadRef = React.useRef(0);

  // Saved filter views (formerly Applications-only).
  const [savedViews, setSavedViews] = React.useState<SavedViewDTO[]>([]);
  const [savedViewsState, setSavedViewsState] = React.useState<"loading" | "ready" | "error">("loading");
  const [savedViewsError, setSavedViewsError] = React.useState<"load" | "save" | "delete" | null>(null);
  const [viewName, setViewName] = React.useState("");
  const [savedViewsListToken, setSavedViewsListToken] = React.useState(0);

  // Private note editor (formerly Applications-only).
  const [noteJob, setNoteJob] = React.useState<JobPostingDTO | null>(null);
  const [noteEditor, setNoteEditor] = React.useState<{
    id: string;
    note: string;
    reason: string;
    status: "loading" | "ready" | "error";
  } | null>(null);
  const [noteSave, setNoteSave] = React.useState<"idle" | "saving" | "saved" | "error">("idle");
  const noteTrigger = React.useRef<HTMLButtonElement | null>(null);
  const noteRequest = React.useRef(0);
  const noteController = React.useRef<AbortController | null>(null);

  // Read preferences only after mount so static HTML and hydration agree.
  React.useEffect(() => {
    if (typeof window === "undefined") {
      return;
    }
    let storage: Storage | null = null;
    try {
      storage = window.localStorage;
    } catch {
      storage = null;
    }
    if (storage) {
      const stored = loadJobsPreferences(storage);
      Promise.resolve().then(() => setPreferences(stored));
    }
  }, []);


  React.useEffect(() => {
    if (waitForHostedDemo) return;
    const controller = new AbortController();
    const requestFilter: JobFilter = {
      ...listFilter,
      page_size: listFilter.page_size ?? pageSize,
    };
    listJobs(requestFilter, { signal: controller.signal })
      .then((page) => {
        if (controller.signal.aborted) return;
        if (mixed) {
          if (page.has_next || page.total !== page.items.length ||
            page.items.some((job) => job.source !== DEMO_CATALOG.source)) {
            setIncompleteCatalog(true);
            return;
          }
          setStart(demoStart(page.total));
        }
        setLoaded({
          key: listKey,
          items: page.items,
          total: page.total,
          hasNext: page.has_next,
        });
        setListError(null);
        setRefreshing(false);
      })
      .catch((error: unknown) => {
        if (controller.signal.aborted || isAbort(error)) {
          return;
        }
        setRefreshing(false);
        if (error instanceof JobsRequestError && error.status === 0) {
          setListError({ key: listKey, kind: "offline", message: error.message });
          return;
        }
        setListError({
          key: listKey,
          kind: "error",
          message: error instanceof Error ? error.message : "jobs_error",
        });
      });
    return () => controller.abort();
  }, [listKey, listFilter, mixed, waitForHostedDemo, reloadToken, pageSize]);

  React.useEffect(() => {
    if (!openJobId) {
      return;
    }
    const id = openJobId;
    if (loadingDetailRef.current === id && reloadToken === loadingReloadRef.current) {
      return;
    }
    loadingDetailRef.current = id;
    loadingReloadRef.current = reloadToken;
    const controller = new AbortController();
    getJobDetail(id, effectiveFilter, { signal: controller.signal })
      .then((value) => {
        setDetailState({ id, value });
        if (loadingDetailRef.current === id) {
          loadingDetailRef.current = null;
        }
      })
      .catch((error: unknown) => {
        if (isAbort(error)) {
          if (loadingDetailRef.current === id) {
            loadingDetailRef.current = null;
          }
          return;
        }
        if (loadingDetailRef.current === id) {
          loadingDetailRef.current = null;
        }
        // An unknown posting can never load: drop the deep link so the
        // drawer closes, and surface the failure as a notice instead.
        if (error instanceof JobsRequestError && error.status === 404) {
          setDetailState(null);
          setInvalidOpenNotice({
            id,
            message: jobText(locale, JOB_MESSAGE_KEYS.detailError),
          });
          replaceParams((params) => {
            params.delete("job");
            params.delete("detail");
          });
          return;
        }
        setDetailErrorState({
          id,
          message: error instanceof Error ? error.message : "detail_error",
        });
      });
    return () => controller.abort();
  }, [openJobId, effectiveFilter, reloadToken, replaceParams, locale]);

  React.useEffect(() => {
    if (readOnly) return;
    let cancelled = false;
    const controller = new AbortController();
    listSavedViews({ signal: controller.signal })
      .then((result) => {
        if (cancelled) {
          return;
        }
        setSavedViews(result.views);
        setSavedViewsState("ready");
        setSavedViewsError(null);
      })
      .catch((error: unknown) => {
        if (cancelled || isAbort(error)) {
          return;
        }
        setSavedViewsState("error");
        setSavedViewsError("load");
      });
    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [savedViewsListToken, readOnly]);

  React.useEffect(
    () => () => {
      noteController.current?.abort();
    },
    [],
  );

  function setParam(key: string, value: string | null) {
    replaceParams((params) => {
      if (value === null || value === "") {
        params.delete(key);
      } else {
        params.set(key, value);
      }
      if (key !== "page") {
        params.delete("page");
      }
    });
  }

  function setView(next: JobView) {
    replaceParams((params) => {
      // A link from open-job counts must not hide historical records on another tab.
      if (params.get("action") === "open" && params.get("closed") === "false") {
        params.delete("closed");
      }
      if (next === initialView) {
        params.delete(JOB_VIEW_PARAM);
      } else {
        params.set(JOB_VIEW_PARAM, next);
      }
      params.delete("page");
    });
  }

  function onSortChange(sort: string, direction: SortDirection | null) {
    replaceParams((params) => {
      if (sort === DEFAULT_JOB_SORT) {
        params.delete("sort");
      } else {
        params.set("sort", sort);
      }
      if (direction && isSortableJobSort(sort)) {
        params.set("direction", direction);
      } else {
        params.delete("direction");
      }
      params.delete("page");
    });
  }

  function onOpenJobChange(id: string | null, match = false) {
    cancelDrawerRequests();
    // A local close/reopen may precede the router's URL commit. Even when
    // the ID is unchanged, this explicit open owns a fresh profile read.
    if (id && id === openJobId) setProfileRetry((value) => value + 1);
    replaceParams((params) => {
      if (id) {
        params.set("job", id);
        const index = demoJobs?.findIndex((job) => job.id === id) ?? -1;
        if (index >= 0) {
          const page = Math.floor(index / size) + 1;
          if (page === 1) params.delete("page");
          else params.set("page", String(page));
        }
        if (match) params.set("detail", "match");
        else if (!openJobId) params.delete("detail");
      } else {
        params.delete("detail");
        params.delete("job");
      }
    });
  }

  function applySavedView(saved: SavedViewDTO) {
    const params = new URLSearchParams(saved.query);
    const stored = jobFilterFromSearchParams(params);
    // Use a tab only if it exactly represents the saved action/archive pair.
    // Other combinations (e.g. archived + applied) stay explicit on All.
    let targetView: JobView = ALL_VIEW;
    if (stored.archived === true && !stored.action) targetView = "archived";
    else if (stored.archived === false && stored.action === "open" && !stored.closed) targetView = "review";
    else if (stored.archived === false && stored.action === "saved") targetView = "saved";
    else if (stored.archived == null && stored.action && stored.action !== "saved" && stored.action !== "open") {
      targetView = stored.action;
    }
    replaceParams((next) => {
      clearAllFilterParams(next);
      for (const key of ["sort", "direction", "page_size"]) next.delete(key);
      for (const [key, value] of jobFilterToSearchParams(stored)) {
        if (targetView !== ALL_VIEW && (key === "action" || key === "archived")) continue;
        if (targetView === "review" && key === "closed") continue;
        next.set(key, value);
      }
      if (targetView === initialView) next.delete(JOB_VIEW_PARAM);
      else next.set(JOB_VIEW_PARAM, targetView);
    });
  }

  async function saveSavedView(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const name = viewName.trim();
    if (name === "") {
      return;
    }
    // Persist only the canonical JobFilter fields. Route state such as
    // `view`/`tab`/`status` and unrelated params (utm, links) must never reach the
    // strict backend validator.
    const canonical = jobFilterToSearchParams(effectiveFilter);
    try {
      const created = await createSavedView({ name, query: canonical.toString() });
      setSavedViews((current) => [...current, created]);
      setSavedViewsState("ready");
      setSavedViewsError(null);
      setViewName("");
    } catch {
      setSavedViewsError("save");
    }
  }

  async function removeSavedView(saved: SavedViewDTO) {
    try {
      await deleteSavedView(saved.id);
      setSavedViews((current) => current.filter((entry) => entry.id !== saved.id));
      setSavedViewsError(null);
    } catch {
      setSavedViewsError("delete");
    }
  }

  async function openNoteEditor(item: JobPostingDTO) {
    const request = noteRequest.current + 1;
    noteRequest.current = request;
    noteController.current?.abort();
    const controller = new AbortController();
    noteController.current = controller;
    setNoteJob(item);
    setNoteSave("idle");
    setNoteEditor({ id: item.id, note: "", reason: "", status: "loading" });
    try {
      const state = await getJobState(item.id, { signal: controller.signal });
      if (request !== noteRequest.current) {
        return;
      }
      setNoteEditor((current) => {
        if (current === null || current.id !== item.id) {
          return current;
        }
        if (current.note !== "" || current.reason !== "") {
          return current.status === "loading" ? { ...current, status: "ready" } : current;
        }
        return {
          id: item.id,
          note: state.note ?? "",
          reason: state.reason ?? "",
          status: "ready",
        };
      });
    } catch (error) {
      if (request !== noteRequest.current || isAbort(error)) {
        return;
      }
      setNoteEditor((current) =>
        current !== null && current.id === item.id ? { ...current, status: "error" } : current,
      );
    }
  }

  async function saveNote(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (noteEditor === null || noteEditor.status !== "ready" || noteSave === "saving") {
      return;
    }
    const target = noteEditor.id;
    const request = noteRequest.current;
    setNoteSave("saving");
    try {
      const state = await updateJobNote(target, {
        note: noteEditor.note,
        reason: noteEditor.reason === "" ? null : noteEditor.reason,
      });
      if (request !== noteRequest.current) return;
      setNoteSave("saved");
      setNoteEditor((current) =>
        current !== null && current.id === target
          ? {
              id: target,
              note: state.note ?? "",
              reason: state.reason ?? "",
              status: "ready",
            }
          : current,
      );
    } catch {
      if (request === noteRequest.current) setNoteSave("error");
    }
  }

  if (selectionState.key !== selectionKey) {
    setSelectionState({ key: selectionKey, ids: [], token: null });
    setSelectionError(null);
  }
  const selection = selectionState;
  const neighbourDetail =
    detailState !== null &&
    openJobId !== null &&
    (detailState.id === openJobId ||
      detailState.value.previous_id === openJobId ||
      detailState.value.next_id === openJobId);
  const detailError = detailErrorState?.id === openJobId ? detailErrorState.message : null;
  const invalidOpen = invalidOpenNotice?.message ?? null;
  const detail =
    openJobId && !detailError && !invalidOpen && neighbourDetail ? detailState?.value ?? null : null;
  const detailBusy =
    Boolean(openJobId) && detailState?.id !== openJobId && !detailError && !invalidOpen;
  const drawerDetails =
    detail?.evaluation ? evaluationToDrawerDetails(locale, detail.evaluation) : null;
  const scoreBusy =
    scoreState?.id === openJobId && scoreState.status === "loading";
  const scoreError =
    scoreState?.id === openJobId && scoreState.status === "error"
      ? scoreErrorText(locale, scoreState.error)
      : null;
  const loading = pageData?.key !== listKey && listError?.key !== listKey;
  const activeError = listError?.key === listKey ? listError : null;
  const ready = pageData?.key === listKey && !activeError;

  // Restore the visual position after a row leaves a filtered page. Never
  // take focus away from a different control chosen during the round trip.
  React.useLayoutEffect(() => {
    const pending = rowToRestore.current;
    if (!pending || !pageData || refreshing) return;
    rowToRestore.current = null;
    if (openJobId || pageData.key !== pending.key || document.activeElement !== document.body) return;
    const index = Math.min(pending.index, pageData.items.length - 1);
    const row = listRef.current?.querySelector<HTMLElement>(`[data-row-index="${index}"]`);
    (row ?? searchRef.current)?.focus();
  }, [pageData, refreshing, openJobId]);

  function setSelection(ids: string[]) {
    // Explicit rows replace the entire query-wide selection, atomically.
    cancelSelectionRequest();
    setSelectionError(null);
    setSelectionState({ key: selectionKey, ids, token: null });
  }

  async function runAction(action: JobAction, target: JobSelection) {
    if (readOnly || mutation.current) return;
    mutation.current = true;
    const trigger = document.activeElement;
    actionTrigger.current = trigger instanceof HTMLElement && trigger !== document.body ? trigger : null;
    const id = target.kind === "ids" && target.ids.length === 1 ? target.ids[0] : null;
    const index = pageData?.items.findIndex((job) => job.id === id) ?? -1;
    cancelSelectionRequest();
    setActionError(null);
    setActionStatus(null);
    try {
      const result = await applyJobs(target, action);
      undoOrigin.current = id ? { id, key: listKey } : null;
      if (index >= 0) rowToRestore.current = { index, key: listKey };
      setUndoToken(result.undo_token);
      setActionStatus(jobText(locale, JOB_MESSAGE_KEYS.actionDone, { count: result.affected }));
      setSelectionState((current) => current === selection
        ? { key: selectionKey, ids: [], token: null } : current);
      setRefreshing(true);
      setReloadToken((value) => value + 1);
    } catch (error) {
      if (error instanceof JobsRequestError && error.status === 409 &&
          target.kind === "ids" && target.expected) {
        setActionError(error.code === "review_expired" ? replyCopy[locale].expired : replyCopy[locale].changed);
        setReloadToken(value => value + 1);
        return;
      }
      setActionError(
        error instanceof JobsRequestError && error.status === 0
          ? jobText(locale, JOB_MESSAGE_KEYS.offline)
          : laneCopy[locale]["jobs.actionError"],
      );
    } finally {
      mutation.current = false;
    }
  }

  async function runScore(jobId: string) {
    if (profileGate !== "ready" || openJobId !== jobId || scoreInFlightRef.current !== null) {
      return;
    }
    scoreInFlightRef.current = jobId;
    const request = new AbortController();
    scoreControllerRef.current = request;
    setScoreState({ id: jobId, status: "loading", error: null });
    try {
      // A final-dispatch read supersedes any earlier initial/retry response.
      profileReadController.current?.abort();
      const profileVersion = ++profileReadVersion.current;
      const latestProfile = await readProfileReadiness(request.signal);
      if (request.signal.aborted || profileReadVersion.current !== profileVersion) return;
      setProfileState({ id: jobId, value: latestProfile });
      if (latestProfile !== "ready") {
        setScoreState({ id: jobId, status: "idle", error: null });
        return;
      }
      const result = await scoreJob(jobId, { signal: request.signal });
      if (request.signal.aborted) return;
      // Local citations belong to the detail read, outside the model's scoring payload.
      const saved = await getJobDetail(jobId, effectiveFilter, { signal: request.signal }).catch(() => null);
      if (request.signal.aborted) return;
      const evaluation = saved?.evaluation?.updated_at === result.updated_at ? saved.evaluation : result;
      // Only the server's own result updates the view; a failure never does.
      setDetailState((previous) =>
        previous?.id === jobId
          ? {
              id: jobId,
              value: {
                ...previous.value,
                item: {
                  ...previous.value.item,
                  score: result.score,
                  raw_score: result.raw_score,
                },
                evaluation,
              },
            }
          : previous,
      );
      setLoaded((previous) =>
        previous === null
          ? previous
          : {
              ...previous,
              items: previous.items.map((item) =>
                item.id === jobId
                  ? { ...item, score: result.score, raw_score: result.raw_score }
                  : item,
              ),
            },
      );
      setScoreState({ id: jobId, status: "idle", error: null });
    } catch (error) {
      if (!request.signal.aborted) setScoreState({ id: jobId, status: "error", error });
    } finally {
      if (scoreControllerRef.current === request) {
        scoreControllerRef.current = null;
        scoreInFlightRef.current = null;
        if (request.signal.aborted) {
          setScoreState((current) => current?.id === jobId && current.status === "loading" ? null : current);
        }
      }
    }
  }

  async function runUndo() {
    if (!undoToken || mutation.current) return;
    mutation.current = true;
    setActionError(null);
    try {
      await undoJobs(undoToken);
      const origin = undoOrigin.current;
      if (origin?.key === listKey) {
        const index = pageData?.items.findIndex((job) => job.id === origin.id) ?? -1;
        rowToRestore.current = { index: Math.max(0, index), key: listKey };
      }
      setUndoToken(null);
      setActionStatus(jobText(locale, JOB_MESSAGE_KEYS.undoDone));
      setRefreshing(true);
      setReloadToken((value) => value + 1);
    } catch (error) {
      if (error instanceof JobsRequestError && error.status === 410) {
        // The undo window has expired: the token can never succeed again, so
        // drop it while still reporting the conflict to the user.
        setUndoToken(null);
        setActionError(jobText(locale, JOB_MESSAGE_KEYS.undoConflict));
      } else if (error instanceof JobsRequestError && error.status === 409) {
        setUndoToken(null);
        setActionError(jobText(locale, JOB_MESSAGE_KEYS.undoConflict));
      } else {
        setActionError(error instanceof Error ? error.message : "undo_error");
      }
    } finally {
      mutation.current = false;
    }
  }

  async function requestAllMatching() {
    cancelSelectionRequest();
    const request = new AbortController();
    selectionRequest.current = request;
    setSelectionError(null);
    try {
      const token = await createJobSelection(visibleFilter(effectiveFilter), { signal: request.signal });
      if (request.signal.aborted) return;
      setSelectionState((current) => current === selection
        ? { ...current, token: token.token } : current);
    } catch (error) {
      if (request.signal.aborted) return;
      setSelectionError(
        error instanceof JobsRequestError && error.status === 0
          ? jobText(locale, JOB_MESSAGE_KEYS.offline)
          : error instanceof Error
            ? error.message
            : jobText(locale, JOB_MESSAGE_KEYS.selectionError),
      );
    } finally {
      if (selectionRequest.current === request) selectionRequest.current = null;
    }
  }

  function applySearch(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const input = event.currentTarget.querySelector<HTMLInputElement>('input[name="q"]');
    const value = (input?.value ?? String(data.get("q") ?? "")).trim();
    setParam("q", value || null);
  }

  const modeNotice = demoMode === "demo" ? (
    <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border bg-muted/30 p-3 text-sm">
      <p>{demoCopyFor(locale, "demo.jobs.readOnly")}</p>
      <Button asChild className="min-h-11">
        <a href="https://hireex.ai/#setup">{demoCopyFor(locale, "demo.links.install")}</a>
      </Button>
    </div>
  ) : demoMode === "unknown" ? (
    <p role="status" className="text-sm">{demoCopyFor(locale, "demo.jobs.unknown")}</p>
  ) : null;

  function dismissFeedback(event: React.MouseEvent<HTMLButtonElement>) {
    // The same feedback may move between the drawer and the list before dismissal.
    const dialog = event.currentTarget.closest('[role="dialog"]');
    const trigger = actionTrigger.current;
    const fallback = dialog ? dialog.querySelector<HTMLElement>("button:enabled") : searchRef.current;
    const canReturn = trigger?.isConnected && trigger.closest('[role="dialog"]') === dialog && !trigger.matches(":disabled");
    (canReturn ? trigger : fallback)?.focus();
    actionTrigger.current = null;
    setActionError(null);
    setActionStatus(null);
    setUndoToken(null);
  }

  const statusMessage =
    actionStatus || actionError ? (
      <p
        className="jobs-feedback"
        data-testid={actionError ? "jobs-action-error" : "jobs-action-status"}
        role={actionError ? "alert" : "status"}
      >
        {actionError ?? actionStatus}
        {undoToken ? (
          <Button variant="outline"
            type="button"
            data-testid="jobs-undo"
            className="min-h-11 min-w-11"
            onClick={runUndo}
          >
            <Undo2 aria-hidden="true" />{jobText(locale, JOB_MESSAGE_KEYS.undo)}
          </Button>
        ) : null}
        <Button type="button" variant="ghost" className="jobs-icon" aria-label={copy.dismiss}
          onClick={dismissFeedback}>
          <X aria-hidden="true" />
        </Button>
      </p>
    ) : null;

  const mode = experience.mode;
  const visibleTabs = TABS_BY_MODE[mode].includes(view)
    ? TABS_BY_MODE[mode] : [...TABS_BY_MODE[mode], view];
  const showAdvancedFilters = mode !== "guided";
  // Chips represent removable constraints only. Pinned tab constraints and
  // URL filters masked by that tab must never pretend to be removable.
  const removable = jobFilterFromSearchParams(new URLSearchParams(searchString));
  if (view !== ALL_VIEW) {
    delete removable.action;
    delete removable.archived;
  }
  if (view === "review" || view === "next") delete removable.closed;
  const chipControls = {
    filter: removable,
    updateParams: (mutate: (params: URLSearchParams) => void) => {
      replaceParams(mutate);
      searchRef.current?.focus({ preventScroll: true });
    },
    clearAll: () => {
      setSearchDraft("");
      replaceParams(clearAllFilterParams);
      searchRef.current?.focus({ preventScroll: true });
    },
  };

  return (
    <AppShell
      locale={locale}
      user={account.user}
      accountStatus={account.status}
      showPipeline={!readOnly}
      currentPath={localePath(locale, rootPath ?? "/jobs")}
    >
      <section className="shell-page jobs-workbench" ref={listRef} aria-labelledby="jobs-heading">
        <h1 id="jobs-heading">{jobText(locale, JOB_MESSAGE_KEYS.pageTitle)}</h1>
        {modeNotice}

        <Tabs value={view} onValueChange={(value) => { if (isJobView(value)) setView(value); }} activationMode="manual" dir={locale === "he" ? "rtl" : "ltr"}>
          <TabsList variant="line" className="jobs-view-switch" aria-label={jobText(locale, JOB_MESSAGE_KEYS.pageTitle)}>
            {visibleTabs.map((tab) => (
              <TabsTrigger key={tab} value={tab} data-testid={`workbench-view-${tab}`}
                className="min-h-11 min-w-0 whitespace-normal break-words px-3 text-center">
                {tab === "saved" ? laneCopy[locale]["jobs.savedTab"] : jobText(locale, `applications.tab.${tab}` as Parameters<typeof jobText>[1])}
              </TabsTrigger>
            ))}
          </TabsList>
          <TabsContent value={view} className="grid min-w-0 gap-4">
            {children}
        <div className="jobs-tools">
          <form role="search" onSubmit={applySearch} className="jobs-filter-form"
            aria-label={jobText(locale, JOB_MESSAGE_KEYS.searchLabel)}>
            <label>
              <Search aria-hidden="true" className="size-4" />
              <Input ref={searchRef} type="search" name="q" value={searchValue}
                aria-label={jobText(locale, JOB_MESSAGE_KEYS.searchLabel)} placeholder={copy.placeholder}
                onChange={(event) => setSearchDraft(event.target.value)} />
            </label>
            <Button type="submit" className="jobs-primary-action">
              {jobText(locale, JOB_MESSAGE_KEYS.searchAction)}
            </Button>
          </form>
          <div className="jobs-tools-end">
            {ready && demoJobs && demoJobs.length > 1 ? (
              <>
                <Button type="button" variant="outline" className="min-h-11" disabled={Boolean(openJobId)}
                  onClick={() => setStart(demoStart(demoJobs.length, true))}>
                  <Shuffle aria-hidden="true" />{demoCopyFor(locale, "demo.jobs.shuffle")}
                </Button>
                <span className="sr-only" role="status" aria-atomic="true">
                  {demoCopyFor(locale, "demo.jobs.mixed")} — {pageData?.items[0]?.title}
                </span>
              </>
            ) : null}
            {ready && pageData && pageData.items.length > 0 && pageData.items.length <= VIRTUAL_THRESHOLD && pageData.items.some((job) => job.score != null) &&
              (presentation !== "table" || preferences.columns.includes("role")) ? (
              <TooltipProvider delayDuration={400}>
                <Tooltip>
                  <TooltipTrigger asChild>
                    <Button type="button" variant="outline" aria-pressed={showReasons}
                      onClick={() => setShowReasons((shown) => !shown)}>
                      <TextSearch aria-hidden="true" />{copy.reasons}
                    </Button>
                  </TooltipTrigger>
                  <TooltipContent sideOffset={5}>{copy.showReasons}</TooltipContent>
                </Tooltip>
              </TooltipProvider>
            ) : null}
            <JobsPanel locale={locale} kind="filters">
              {(close) => <JobsFilterForm locale={locale} filter={filter} close={close}
                advanced={showAdvancedFilters} allowStatus={view === ALL_VIEW} update={replaceParams} />}
            </JobsPanel>
            <JobsPanel locale={locale} kind="view">
              {(close) => (
                <div className="jobs-panel-form">
                  {showAdvancedFilters ? (
                    <div className="jobs-presentation-control" role="group"
                      aria-label={jobText(locale, JOB_MESSAGE_KEYS.viewLabel)}>
                      {(["table", "cards", "compact"] as const).map((value) => (
                        <Button key={value} type="button" variant="ghost" data-testid={`presentation-${value}`}
                          aria-pressed={presentation === value} onClick={() => setPresentation(value)}>
                          {jobText(locale, VIEW_KEYS[value])}
                        </Button>
                      ))}
                    </div>
                  ) : null}
                  <JobsViewControls locale={locale} preferences={preferences} onPreferencesChange={setPreferences} />
                  <label>
                    {copy.sort}
                    <NativeSelect value={mixed ? "mixed" : filter.sort ?? DEFAULT_JOB_SORT}
                      onChange={(event) => event.target.value === "mixed"
                        ? onSortChange(DEFAULT_JOB_SORT, null)
                        : onSortChange(event.target.value, event.target.value === "recent" ? null : "desc")}>
                      {canMix ? <option value="mixed">{demoCopyFor(locale, "demo.jobs.mixed")}</option> : null}
                      <option value="adjusted">{jobText(locale, JOB_MESSAGE_KEYS.columnsScore)}</option>
                      <option value="posted">{jobText(locale, JOB_MESSAGE_KEYS.columnsPosted)}</option>
                      <option value="recent">{copy.newest}</option>
                      <option value="raw">{copy.skills}</option>
                    </NativeSelect>
                  </label>
                  {!mixed && filter.sort !== "recent" ? (
                    <div className="jobs-order">
                      {(["desc", "asc"] as const).map((value) => (
                        <Button type="button" key={value} variant="ghost" aria-pressed={(filter.direction ?? "desc") === value}
                          onClick={() => onSortChange(filter.sort ?? DEFAULT_JOB_SORT, value)}>
                          {value === "asc" ? copy.ascending : copy.descending}
                        </Button>
                      ))}
                    </div>
                  ) : null}
                  <Button type="button" onClick={close}>{copy.close}</Button>
                </div>
              )}
            </JobsPanel>
          </div>
        </div>
        <ActiveFilterChips locale={locale} controls={chipControls} />
        {openJobId && ready && pageData?.items.length ? null : statusMessage}
        {selectionError ? (
          <p data-testid="jobs-selection-error" role="alert">
            {selectionError}
          </p>
        ) : null}
        {detailError ? (
          <p data-testid="jobs-detail-error" role="alert">
            {detailError}
          </p>
        ) : null}
        {invalidOpen ? (
          <p data-testid="jobs-detail-error" role="alert">
            {invalidOpen}
          </p>
        ) : null}

        {loading ? (
          <p data-testid="jobs-loading" role="status" aria-busy="true">
            {jobText(locale, JOB_MESSAGE_KEYS.pageLoading)}
          </p>
        ) : null}
        {refreshing && ready ? (
          <p data-testid="jobs-refreshing" role="status">
            {jobText(locale, JOB_MESSAGE_KEYS.pageRefreshing)}
          </p>
        ) : null}
        {activeError?.kind === "offline" ? (
          <div data-testid="jobs-offline" role="alert">
            <p>{jobText(locale, JOB_MESSAGE_KEYS.offline)}</p>
            <Button variant="outline" type="button" onClick={() => setReloadToken((value) => value + 1)}>
              {jobText(locale, JOB_MESSAGE_KEYS.retry)}
            </Button>
          </div>
        ) : null}
        {activeError?.kind === "error" ? (
          <div data-testid="jobs-error" role="alert">
            <p>{jobText(locale, JOB_MESSAGE_KEYS.pageError)}</p>
            {activeError.message ? <p>{activeError.message}</p> : null}
            <Button variant="outline" type="button" onClick={() => setReloadToken((value) => value + 1)}>
              {jobText(locale, JOB_MESSAGE_KEYS.retry)}
            </Button>
          </div>
        ) : null}
        {ready && pageData && pageData.items.length === 0 ? (
          <p data-testid="jobs-empty">{jobText(locale, JOB_MESSAGE_KEYS.pageEmpty)}</p>
        ) : null}

        {ready && pageData && pageData.items.length > 0 ? (
          <>
            <JobsTable
              readOnly={readOnly}
              ownerId={account.user?.id}
              locale={locale}
              workbench={{
                reasons: showReasons,
                filter: effectiveFilter,
                openMatch: (id) => onOpenJobChange(id, true),
                editNote: (job, trigger) => {
                  noteTrigger.current = trigger;
                  void openNoteEditor(job);
                },
                feedback: modeNotice ?? statusMessage,
              }}
              jobs={pageData.items}
              total={pageData.total}
              presentation={presentation}
              sort={mixed ? null : filter.sort ?? DEFAULT_JOB_SORT}
              direction={filter.direction ?? null}
              onSortChange={onSortChange}
              selection={selection.ids}
              onSelectionChange={setSelection}
              allMatchingToken={selection.token}
              onRequestAllMatching={requestAllMatching}
              onClearAllMatching={() => setSelection(selection.ids)}
              onRowAction={(action, job, expected) => runAction(action, { kind: "ids", ids: [job.id],
                ...(expected && { expected }) })}
              onBulkAction={(action, target) => runAction(action, target)}
              preferences={preferences}
              onPreferencesChange={setPreferences}
              openJobId={openJobId}
              drawerJob={detail?.item ?? null}
              drawerBusy={detailBusy}
              drawerOpen={Boolean(openJobId)}
              drawerDetails={drawerDetails}
              publicCheck={detail?.public_check}
              onScore={runScore}
              scoreBusy={scoreBusy}
              profileReadiness={profileGate}
              onProfileRetry={retryProfile}
              onEvidenceChanged={() => setReloadToken((value) => value + 1)}
              scoreError={scoreError}
              previousJobId={demoIndex >= 0 && demoJobs && demoJobs.length > 1
                ? demoJobs[demoIndex - 1]?.id ?? null : detail?.previous_id ?? null}
              nextJobId={demoIndex >= 0 && demoJobs && demoJobs.length > 1
                ? demoJobs[demoIndex + 1]?.id ?? null : detail?.next_id ?? null}
              onOpenJobChange={onOpenJobChange}
              onOpenSimilarJob={(id) => {
                cancelDrawerRequests();
                if (id === openJobId) setProfileRetry((value) => value + 1);
                replaceParams((params) => {
                  clearAllFilterParams(params);
                  params.set("job", id);
                });
              }}
            />
            <nav aria-label={jobText(locale, JOB_MESSAGE_KEYS.pagination)} className="flex flex-wrap items-center justify-between gap-2">
              <Button variant="outline"
                type="button"
                disabled={(filter.page ?? 1) <= 1}
                className="min-h-11 min-w-11"
                onClick={() =>
                  replaceParams((params) => params.set("page", String((filter.page ?? 1) - 1)))
                }
              >
                {jobText(locale, JOB_MESSAGE_KEYS.previousPage)}
              </Button>
              <span>
                {jobText(locale, JOB_MESSAGE_KEYS.pageSummary, {
                  page: filter.page ?? 1,
                  total: pageData.total,
                })}
              </span>
              <Button variant="outline"
                type="button"
                disabled={!pageData.hasNext}
                className="min-h-11 min-w-11"
                onClick={() =>
                  replaceParams((params) => params.set("page", String((filter.page ?? 1) + 1)))
                }
              >
                {jobText(locale, JOB_MESSAGE_KEYS.nextPage)}
              </Button>
            </nav>
          </>
        ) : null}

        {!readOnly && <section className="jobs-saved" aria-labelledby="saved-views-heading">
          <h2 id="saved-views-heading">
            {jobText(locale, "applications.savedViews" as Parameters<typeof jobText>[1])}
          </h2>

          {savedViewsState === "loading" ? (
            <p role="status">
              {jobText(locale, "applications.loading" as Parameters<typeof jobText>[1])}
            </p>
          ) : null}

          {savedViewsError !== null ? (
            <p role="alert">
              {savedViewsError === "load"
                ? jobText(locale, "applications.savedViewsError" as Parameters<typeof jobText>[1])
                : savedViewsError === "save"
                  ? jobText(locale, "applications.saveViewError" as Parameters<typeof jobText>[1])
                  : jobText(locale, "applications.deleteViewError" as Parameters<typeof jobText>[1])}
            </p>
          ) : null}

          {savedViewsError === "load" ? (
            <Button type="button" variant="outline" className="w-fit"
              onClick={() => setSavedViewsListToken((token) => token + 1)}>
              {jobText(locale, JOB_MESSAGE_KEYS.retry)}
            </Button>
          ) : null}
          {savedViewsState === "ready" && savedViews.length === 0 ? (
            <p>{jobText(locale, "applications.noSavedViews" as Parameters<typeof jobText>[1])}</p>
          ) : null}

          {savedViews.length > 0 ? (
            <ul>
              {savedViews.map((saved) => (
                <li key={saved.id} data-testid={`saved-view-${saved.id}`} className="flex flex-wrap items-center gap-2 py-1">
                  <span>{saved.name}</span>
                  <Button variant="outline"
                    type="button"
                    className="control min-h-11 min-w-11"
                    onClick={() => applySavedView(saved)}
                  >
                    {jobText(locale, "applications.apply" as Parameters<typeof jobText>[1])}
                  </Button>
                  <Button variant="outline"
                    type="button"
                    className="control min-h-11 min-w-11"
                    onClick={() => void removeSavedView(saved)}
                  >
                    {jobText(locale, "applications.deleteView" as Parameters<typeof jobText>[1])}
                  </Button>
                </li>
              ))}
            </ul>
          ) : null}

          <form onSubmit={saveSavedView} className="grid max-w-lg gap-2">
            <label htmlFor="saved-view-name">
              {jobText(locale, "applications.viewName" as Parameters<typeof jobText>[1])}
            </label>
            <Input
              id="saved-view-name"
              value={viewName}
              onChange={(event) => setViewName(event.target.value)}
            />
            <Button variant="outline" type="submit" className="control min-h-11 min-w-11">
              {jobText(locale, "applications.saveView" as Parameters<typeof jobText>[1])}
            </Button>
          </form>
        </section>}

        <Dialog
          open={noteJob !== null && noteEditor !== null}
          onOpenChange={(next) => {
            if (!next) {
              noteController.current?.abort();
              setNoteJob(null);
              setNoteEditor(null);
            }
          }}
        >
          <DialogContent className="jobs-note" data-testid="jobs-note-dialog"
            dir={locale === "he" ? "rtl" : "ltr"}
            onCloseAutoFocus={(event) => {
              if (noteTrigger.current?.isConnected) {
                event.preventDefault();
                noteTrigger.current.focus({ preventScroll: true });
              }
            }}>
            <DialogTitle>
              {jobText(locale, "applications.editNote" as Parameters<typeof jobText>[1])}
            </DialogTitle>
            <DialogDescription>
              {jobText(locale, "applications.noteHint" as Parameters<typeof jobText>[1])}
            </DialogDescription>
            {noteJob && noteEditor ? (
              <form onSubmit={saveNote} aria-busy={noteSave === "saving"}>
                <label htmlFor={`note-${noteJob.id}`}>
                  {jobText(locale, "applications.noteLabel" as Parameters<typeof jobText>[1])}
                </label>
                <Textarea
                  id={`note-${noteJob.id}`}
                  value={noteEditor.note}
                  dir="auto"
                  readOnly={noteSave === "saving"}
                  onChange={(event) => {
                    setNoteSave("idle");
                    setNoteEditor({ ...noteEditor, note: event.target.value });
                  }}
                  disabled={noteEditor.status !== "ready"}
                />
                <label htmlFor={`reason-${noteJob.id}`}>
                  {jobText(locale, "applications.reasonLabel" as Parameters<typeof jobText>[1])}
                </label>
                <Textarea
                  id={`reason-${noteJob.id}`}
                  value={noteEditor.reason}
                  dir="auto"
                  readOnly={noteSave === "saving"}
                  onChange={(event) => {
                    setNoteSave("idle");
                    setNoteEditor({ ...noteEditor, reason: event.target.value });
                  }}
                  disabled={noteEditor.status !== "ready"}
                />
                {noteEditor.status === "loading" ? (
                  <p role="status">
                    {jobText(locale, "applications.loading" as Parameters<typeof jobText>[1])}
                  </p>
                ) : null}
                {noteSave === "saved" ? <p role="status">{copy.noteSaved}</p> : null}
                {noteEditor.status === "error" || noteSave === "error" ? (
                  <p role="alert">
                    {jobText(locale, "applications.noteError" as Parameters<typeof jobText>[1])}
                  </p>
                ) : null}
                {noteEditor.status === "error" ? (
                  <Button variant="outline"
                    type="button"
                    className="control min-h-11 min-w-11"
                    onClick={() => {
                      if (noteJob) {
                        void openNoteEditor(noteJob);
                      }
                    }}
                  >
                    {jobText(locale, "applications.retry" as Parameters<typeof jobText>[1])}
                  </Button>
                ) : null}
                <Button
                  type="submit"
                  className="min-h-11 min-w-11"
                  disabled={noteEditor.status !== "ready" || noteSave === "saving"}
                >
                  {jobText(locale, "applications.saveNote" as Parameters<typeof jobText>[1])}
                </Button>
                <Button variant="outline"
                  type="button"
                  className="control min-h-11 min-w-11"
                  onClick={() => {
                    noteController.current?.abort();
                    setNoteJob(null);
                    setNoteEditor(null);
                  }}
                >
                  {jobText(locale, "applications.cancelNote" as Parameters<typeof jobText>[1])}
                </Button>
              </form>
            ) : null}
          </DialogContent>
        </Dialog>
          </TabsContent>
        </Tabs>
      </section>
    </AppShell>
  );
}

export default function JobsPage({ locale }: { locale: Locale }) {
  return <JobsWorkbench locale={locale} basePath="/jobs" initialView="all" rootPath="/jobs" />;
}

export function JobsLoading({ locale }: { locale: Locale }) {
  return (
    <section className="shell-page" aria-busy="true" aria-live="polite">
      <h1>{jobText(locale, JOB_MESSAGE_KEYS.pageTitle)}</h1>
      <p role="status">{jobText(locale, JOB_MESSAGE_KEYS.pageLoading)}</p>
    </section>
  );
}
