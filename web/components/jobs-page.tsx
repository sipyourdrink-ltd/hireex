"use client";

import * as React from "react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";

import { AppShell } from "@/components/app-shell";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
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
  evaluationToDrawerDetails,
  jobText,
  scoreErrorText,
} from "@/components/job-drawer";
import {
  JobsTable,
  loadJobsPreferences,
  type JobPresentation,
  type JobsViewPreferences,
} from "@/components/jobs-table";
import { useAccount } from "@/lib/account";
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

const RESET_KEYS = [
  "q",
  "action",
  "work_type",
  "min_score",
  "max_score",
  "archived",
  "posted_from",
  "posted_to",
  "collected_from",
  "collected_to",
  "page",
  "job",
];

/* Mode UX: guided sees plain labels and only the necessary actions; standard
 * and power retain the advanced filters and selection controls. */
const TABS_BY_MODE: Record<"guided" | "standard" | "power", readonly JobView[]> = {
  guided: ["all", "review", "saved", "applied"],
  standard: WORKBENCH_TABS,
  power: WORKBENCH_TABS,
};

const ADVANCED_FILTER_KEYS = ["action", "work_type"] as const;
void ADVANCED_FILTER_KEYS;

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
      return { ...filter, action: "open", archived: false };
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
}: JobsWorkbenchProps) {
  const router = useRouter();
  const pathname = usePathname() ?? basePath ?? rootPath ?? localePath(locale, "/jobs");
  const routePath = localePath(locale, basePath ?? pathname);
  const searchParams = useSearchParams();
  const account = useAccount();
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
      router.replace(queryString ? `${routePath}?${queryString}` : routePath, { scroll: false });
    },
    [routePath, router, searchParams],
  );

  const [presentation, setPresentation] = React.useState<JobPresentation>("table");
  const [preferences, setPreferences] = React.useState<JobsViewPreferences>(DEFAULT_PREFERENCES);

  const [pageData, setPageData] = React.useState<{
    key: string;
    items: JobPostingDTO[];
    total: number;
    hasNext: boolean;
  } | null>(null);
  const [listError, setListError] = React.useState<ListError | null>(null);
  const [refreshing, setRefreshing] = React.useState(false);
  const listKey = filterKey;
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
    if (!openJobId) return;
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
  }, [openJobId, profileRetry]);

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
  const [noteSaveError, setNoteSaveError] = React.useState(false);
  const noteRequest = React.useRef(0);
  const noteController = React.useRef<AbortController | null>(null);

  /* eslint-disable react-hooks/set-state-in-effect -- view-scoped preferences
     are hydrated from localStorage after mount so the static HTML and the
     first client render stay identical. */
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
  /* eslint-enable react-hooks/set-state-in-effect */

  React.useEffect(() => {
    const controller = new AbortController();
    const requestFilter: JobFilter = {
      ...effectiveFilter,
      page_size: effectiveFilter.page_size ?? pageSize,
    };
    listJobs(requestFilter, { signal: controller.signal })
      .then((page) => {
        setPageData({
          key: listKey,
          items: page.items,
          total: page.total,
          hasNext: page.has_next,
        });
        setListError(null);
        setRefreshing(false);
      })
      .catch((error: unknown) => {
        if (isAbort(error)) {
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
  }, [listKey, effectiveFilter, reloadToken, pageSize]);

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
  }, [savedViewsListToken]);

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
      // Only the view param is written: the derived filter layer (the same
      // precedence as jobFilterFromUrl) applies the view's action/archived
      // constraint, so a stray action param can never outrank the view.
      if (next === ALL_VIEW) {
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

  function onOpenJobChange(id: string | null) {
    cancelDrawerRequests();
    // A local close/reopen may precede the router's URL commit. Even when
    // the ID is unchanged, this explicit open owns a fresh profile read.
    if (id && id === openJobId) setProfileRetry((value) => value + 1);
    replaceParams((params) => {
      if (id) {
        params.set("job", id);
      } else {
        params.delete("job");
      }
    });
  }

  function applySavedView(saved: SavedViewDTO) {
    const params = new URLSearchParams(saved.query);
    const stored = jobFilterFromSearchParams(params);
    let targetView: JobView | undefined;
    if (params.has("archived")) {
      targetView = stored.archived === true ? "archived" : "all";
    } else if (stored.action) {
      targetView = stored.action === "open" ? "review" : stored.action === "saved" ? "all" : stored.action;
    }
    // The URL expresses the view and the remaining filters; the filter layer
    // re-derives action/archived from the view, so a stored `action=`/`archived=`
    // must not be copied into the URL (it would outrank or duplicate the view).
    replaceParams((next) => {
      for (const key of RESET_KEYS) {
        next.delete(key);
      }
      for (const [key, value] of params.entries()) {
        if (key === "action" || key === "archived") {
          continue;
        }
        next.set(key, value);
      }
      if (targetView === undefined || targetView === ALL_VIEW) {
        next.delete(JOB_VIEW_PARAM);
      } else {
        next.set(JOB_VIEW_PARAM, targetView);
      }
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
    setNoteSaveError(false);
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
    if (noteEditor === null || noteEditor.status !== "ready") {
      return;
    }
    const target = noteEditor.id;
    setNoteSaveError(false);
    try {
      const state = await updateJobNote(target, {
        note: noteEditor.note,
        reason: noteEditor.reason === "" ? null : noteEditor.reason,
      });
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
      setNoteSaveError(true);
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

  function setSelection(ids: string[]) {
    // Explicit rows replace the entire query-wide selection, atomically.
    cancelSelectionRequest();
    setSelectionError(null);
    setSelectionState({ key: selectionKey, ids, token: null });
  }

  async function runAction(action: JobAction, target: JobSelection) {
    cancelSelectionRequest();
    setActionError(null);
    setActionStatus(null);
    try {
      const result = await applyJobs(target, action);
      setUndoToken(result.undo_token);
      setActionStatus(jobText(locale, JOB_MESSAGE_KEYS.actionDone, { count: result.affected }));
      setSelectionState((current) => current === selection
        ? { key: selectionKey, ids: [], token: null } : current);
      setRefreshing(true);
      setReloadToken((value) => value + 1);
    } catch (error) {
      setActionError(
        error instanceof JobsRequestError && error.status === 0
          ? jobText(locale, JOB_MESSAGE_KEYS.offline)
          : error instanceof Error
            ? error.message
            : "action_error",
      );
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
                evaluation: result,
              },
            }
          : previous,
      );
      setPageData((previous) =>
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
    if (!undoToken) {
      return;
    }
    setActionError(null);
    try {
      await undoJobs(undoToken);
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
        setActionError(jobText(locale, JOB_MESSAGE_KEYS.undoConflict));
      } else {
        setActionError(error instanceof Error ? error.message : "undo_error");
      }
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

  const statusMessage =
    actionStatus || actionError ? (
      <p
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
            {jobText(locale, JOB_MESSAGE_KEYS.undo)}
          </Button>
        ) : null}
      </p>
    ) : null;

  const mode = experience.mode;
  const visibleTabs = TABS_BY_MODE[mode];
  const showAdvancedFilters = mode !== "guided";

  return (
    <AppShell
      locale={locale}
      user={account.user}
      accountStatus={account.status}
      currentPath={localePath(locale, rootPath ?? "/jobs")}
    >
      <section className="shell-page jobs-workbench" aria-labelledby="jobs-heading">
        <h1 id="jobs-heading">{jobText(locale, JOB_MESSAGE_KEYS.pageTitle)}</h1>
        <p>{jobText(locale, JOB_MESSAGE_KEYS.pageLede)}</p>

        <Tabs value={view} onValueChange={(value) => { if (isJobView(value)) setView(value); }} activationMode="manual" dir={locale === "he" ? "rtl" : "ltr"}>
          <TabsList className="jobs-view-switch" aria-label={jobText(locale, JOB_MESSAGE_KEYS.pageTitle)}
            style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(min(100%, 7rem), 1fr))", width: "100%", maxWidth: "42rem" }}>
            {visibleTabs.map((tab) => (
              <TabsTrigger key={tab} value={tab} data-testid={`workbench-view-${tab}`}
                className="min-h-11 min-w-0 whitespace-normal break-words px-3 text-center">
                {tab === "saved" ? laneCopy[locale]["jobs.savedTab"] : jobText(locale, `applications.tab.${tab}` as Parameters<typeof jobText>[1])}
              </TabsTrigger>
            ))}
          </TabsList>
          <TabsContent value={view} className="grid min-w-0 gap-4">

        <form
          role="search"
          onSubmit={applySearch}
          className="jobs-filter-form"
          aria-label={jobText(locale, JOB_MESSAGE_KEYS.searchLabel)}
        >
          <label className="flex flex-col">
            <span>{jobText(locale, JOB_MESSAGE_KEYS.searchLabel)}</span>
            <Input
              key={filter.q ?? ""}
              type="search"
              name="q"
              value={searchValue}
              onChange={(event) => setSearchDraft(event.target.value)}
              className="control"
            />
          </label>
          <Button type="submit" className="control jobs-primary-action">
            {jobText(locale, JOB_MESSAGE_KEYS.searchAction)}
          </Button>
          {showAdvancedFilters ? (
            <>
              <label className="flex flex-col">
                <span>{jobText(locale, JOB_MESSAGE_KEYS.actionFilter)}</span>
                <select
                  value={filter.action ?? ""}
                  className="control"
                  onChange={(event) => setParam("action", event.target.value || null)}
                >
                  <option value="">{jobText(locale, JOB_MESSAGE_KEYS.anyAction)}</option>
                  {JOB_ACTIONS.map((action) => (
                    <option key={action} value={action}>
                      {jobText(locale, `jobs.actions.${action}`)}
                    </option>
                  ))}
                </select>
              </label>
              <label className="flex flex-col">
                <span>{jobText(locale, JOB_MESSAGE_KEYS.workTypeFilter)}</span>
                <select
                  value={filter.work_type ?? ""}
                  className="control"
                  onChange={(event) => setParam("work_type", event.target.value || null)}
                >
                  <option value="">{jobText(locale, JOB_MESSAGE_KEYS.anyWorkType)}</option>
                  {WORK_TYPES.map((workType: WorkType) => (
                    <option key={workType} value={workType}>
                      {jobText(locale, WORK_TYPE_KEYS[workType])}
                    </option>
                  ))}
                </select>
              </label>
            </>
          ) : null}
          <Button variant="outline"
            type="button"
            className="control min-h-11 min-w-11"
            onClick={() => replaceParams((params) => RESET_KEYS.forEach((key) => params.delete(key)))}
          >
            {jobText(locale, JOB_MESSAGE_KEYS.resetFilters)}
          </Button>
        </form>

        {mode !== "guided" ? (
          <div
            className="jobs-presentation-control"
            role="group"
            aria-label={jobText(locale, JOB_MESSAGE_KEYS.viewLabel)}
          >
            {(["table", "cards", "compact"] as const).map((value) => (
              <Button
                key={value}
                type="button"
                variant={presentation === value ? "default" : "outline"}
                data-testid={`presentation-${value}`}
                aria-pressed={presentation === value}
                className="min-h-11 min-w-11"
                onClick={() => setPresentation(value)}
              >
                {jobText(locale, VIEW_KEYS[value])}
              </Button>
            ))}
          </div>
        ) : null}

        {statusMessage}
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
              locale={locale}
              jobs={pageData.items}
              total={pageData.total}
              presentation={presentation}
              sort={filter.sort ?? DEFAULT_JOB_SORT}
              direction={filter.direction ?? null}
              onSortChange={onSortChange}
              selection={selection.ids}
              onSelectionChange={setSelection}
              allMatchingToken={selection.token}
              onRequestAllMatching={requestAllMatching}
              onClearAllMatching={() => setSelection(selection.ids)}
              onRowAction={(action, job) => runAction(action, { kind: "ids", ids: [job.id] })}
              onBulkAction={(action, target) => runAction(action, target)}
              preferences={preferences}
              onPreferencesChange={setPreferences}
              openJobId={openJobId}
              drawerJob={detail?.item ?? null}
              drawerBusy={detailBusy}
              drawerOpen={Boolean(openJobId)}
              drawerDetails={drawerDetails}
              onScore={runScore}
              scoreBusy={scoreBusy}
              profileReadiness={profileGate}
              onProfileRetry={retryProfile}
              scoreError={scoreError}
              previousJobId={detail?.previous_id ?? null}
              nextJobId={detail?.next_id ?? null}
              onOpenJobChange={onOpenJobChange}
              onOpenSimilarJob={(id) => {
                cancelDrawerRequests();
                if (id === openJobId) setProfileRetry((value) => value + 1);
                replaceParams((params) => {
                  for (const key of RESET_KEYS) {
                    params.delete(key);
                  }
                  params.set("job", id);
                });
              }}
            />
            {openJobId ? (
              <Button variant="outline"
                type="button"
                data-testid="jobs-edit-note"
                className="control min-h-11 min-w-11"
                onClick={() => {
                  const item = detail?.item ?? pageData.items.find((entry) => entry.id === openJobId);
                  if (item) {
                    void openNoteEditor(item);
                  }
                }}
              >
                {jobText(locale, "applications.editNote" as Parameters<typeof jobText>[1])}
              </Button>
            ) : null}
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

        <section aria-labelledby="saved-views-heading">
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
        </section>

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
          <DialogContent data-testid="jobs-note-dialog">
            <DialogTitle>
              {jobText(locale, "applications.editNote" as Parameters<typeof jobText>[1])}
            </DialogTitle>
            <DialogDescription>
              {jobText(locale, "applications.noteHint" as Parameters<typeof jobText>[1])}
            </DialogDescription>
            {noteJob && noteEditor ? (
              <form onSubmit={saveNote}>
                <label htmlFor={`note-${noteJob.id}`}>
                  {jobText(locale, "applications.noteLabel" as Parameters<typeof jobText>[1])}
                </label>
                <Textarea
                  id={`note-${noteJob.id}`}
                  value={noteEditor.note}
                  onChange={(event) =>
                    setNoteEditor({ ...noteEditor, note: event.target.value })
                  }
                  disabled={noteEditor.status !== "ready"}
                />
                <label htmlFor={`reason-${noteJob.id}`}>
                  {jobText(locale, "applications.reasonLabel" as Parameters<typeof jobText>[1])}
                </label>
                <Textarea
                  id={`reason-${noteJob.id}`}
                  value={noteEditor.reason}
                  onChange={(event) =>
                    setNoteEditor({ ...noteEditor, reason: event.target.value })
                  }
                  disabled={noteEditor.status !== "ready"}
                />
                {noteEditor.status === "loading" ? (
                  <p role="status">
                    {jobText(locale, "applications.loading" as Parameters<typeof jobText>[1])}
                  </p>
                ) : null}
                {noteEditor.status === "error" || noteSaveError ? (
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
                <Button variant="outline"
                  type="submit"
                  className="control min-h-11 min-w-11"
                  disabled={noteEditor.status !== "ready"}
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
