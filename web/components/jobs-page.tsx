"use client";

import * as React from "react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";

import { AppShell } from "@/components/app-shell";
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
import {
  DEFAULT_JOB_SORT,
  JOB_ACTIONS,
  WORK_TYPES,
  jobFilterFromSearchParams,
  jobFilterToSearchParams,
  isSortableJobSort,
  type JobAction,
  type JobFilter,
  type SortDirection,
  type WorkType,
} from "@/lib/job-filters";
import {
  JobsRequestError,
  applyJobs,
  createJobSelection,
  getJobDetail,
  listJobs,
  scoreJob,
  undoJobs,
  type JobDetailDTO,
  type JobPostingDTO,
  type JobSelection,
} from "@/lib/jobs-api";
import { localePath, type Locale } from "@/i18n";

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

function isAbort(error: unknown) {
  return error instanceof Error && error.name === "AbortError";
}

function visibleFilter(filter: JobFilter): JobFilter {
  const copy: JobFilter = { ...filter };
  delete copy.page;
  delete copy.page_size;
  return copy;
}

export default function JobsPage({ locale }: { locale: Locale }) {
  const router = useRouter();
  const pathname = usePathname() || localePath(locale, "/jobs");
  const searchParams = useSearchParams();
  const account = useAccount();

  const searchString = searchParams?.toString() ?? "";
  const filter = React.useMemo(() => {
    const parsed = jobFilterFromSearchParams(new URLSearchParams(searchString));
    // `direction` is only valid with canonical sortable tokens.
    if (parsed.direction && !isSortableJobSort(parsed.sort ?? DEFAULT_JOB_SORT)) {
      delete parsed.direction;
    }
    return parsed;
  }, [searchString]);
  const filterKey = React.useMemo(() => jobFilterToSearchParams(filter).toString(), [filter]);
  const effectiveFilter = React.useMemo(
    () => jobFilterFromSearchParams(new URLSearchParams(filterKey)),
    [filterKey],
  );
  const openJobId = searchParams?.get("job") ?? null;

  const [presentation, setPresentation] = React.useState<JobPresentation>("table");
  const [preferences, setPreferences] = React.useState<JobsViewPreferences>(DEFAULT_PREFERENCES);
  const [reloadToken, setReloadToken] = React.useState(0);

  const [pageData, setPageData] = React.useState<{
    key: string;
    items: JobPostingDTO[];
    total: number;
    hasNext: boolean;
  } | null>(null);
  const [listError, setListError] = React.useState<ListError | null>(null);
  const [refreshing, setRefreshing] = React.useState(false);
  const listKey = filterKey;

  const [selectionState, setSelectionState] = React.useState<{
    key: string;
    ids: string[];
    token: string | null;
  }>({ key: "", ids: [], token: null });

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
  const [scoreState, setScoreState] = React.useState<{
    id: string;
    status: "idle" | "loading" | "error";
    error: unknown;
  } | null>(null);
  const scoreInFlightRef = React.useRef<string | null>(null);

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
    const controller = new AbortController();
    listJobs(effectiveFilter, { signal: controller.signal })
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
  }, [listKey, effectiveFilter, reloadToken]);

  React.useEffect(() => {
    if (!openJobId) {
      return;
    }
    const id = openJobId;
    const controller = new AbortController();
    getJobDetail(id, effectiveFilter, { signal: controller.signal })
      .then((value) => setDetailState({ id, value }))
      .catch((error: unknown) => {
        if (isAbort(error)) {
          return;
        }
        setDetailErrorState({
          id,
          message: error instanceof Error ? error.message : "detail_error",
        });
      });
    return () => controller.abort();
  }, [openJobId, effectiveFilter, reloadToken]);

  const replaceParams = React.useCallback(
    (mutate: (params: URLSearchParams) => void) => {
      const params = new URLSearchParams(searchParams?.toString() ?? "");
      mutate(params);
      const queryString = params.toString();
      router.replace(queryString ? `${pathname}?${queryString}` : pathname, { scroll: false });
    },
    [pathname, router, searchParams],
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
    replaceParams((params) => {
      if (id) {
        params.set("job", id);
      } else {
        params.delete("job");
      }
    });
  }

  const selection =
    selectionState.key === filterKey
      ? selectionState
      : { key: filterKey, ids: [] as string[], token: null };
  // Retain the previous posting only for its own neighbours; an unrelated
  // opening or a failed request must never leak another job's body.
  const neighbourDetail =
    detailState !== null &&
    openJobId !== null &&
    (detailState.id === openJobId ||
      detailState.value.previous_id === openJobId ||
      detailState.value.next_id === openJobId);
  const detailError = detailErrorState?.id === openJobId ? detailErrorState.message : null;
  const detail =
    openJobId && !detailError && neighbourDetail ? detailState?.value ?? null : null;
  const detailBusy =
    Boolean(openJobId) && detailState?.id !== openJobId && !detailError;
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
    setSelectionState({ key: filterKey, ids, token: selection.token });
  }

  async function runAction(action: JobAction, target: JobSelection) {
    setActionError(null);
    setActionStatus(null);
    try {
      const result = await applyJobs(target, action);
      setUndoToken(result.undo_token);
      setActionStatus(jobText(locale, JOB_MESSAGE_KEYS.actionDone, { count: result.affected }));
      setSelectionState({ key: filterKey, ids: [], token: null });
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
    if (scoreInFlightRef.current !== null) {
      return;
    }
    scoreInFlightRef.current = jobId;
    setScoreState({ id: jobId, status: "loading", error: null });
    try {
      const result = await scoreJob(jobId);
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
      setScoreState({ id: jobId, status: "error", error });
    } finally {
      scoreInFlightRef.current = null;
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
      if (error instanceof JobsRequestError && error.status === 409) {
        setActionError(jobText(locale, JOB_MESSAGE_KEYS.undoConflict));
      } else {
        setActionError(error instanceof Error ? error.message : "undo_error");
      }
    }
  }

  async function requestAllMatching() {
    setSelectionError(null);
    try {
      const token = await createJobSelection(visibleFilter(effectiveFilter));
      setSelectionState({ key: filterKey, ids: selection.ids, token: token.token });
    } catch (error) {
      setSelectionError(
        error instanceof JobsRequestError && error.status === 0
          ? jobText(locale, JOB_MESSAGE_KEYS.offline)
          : error instanceof Error
            ? error.message
            : jobText(locale, JOB_MESSAGE_KEYS.selectionError),
      );
    }
  }

  function applySearch(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const value = String(data.get("q") ?? "").trim();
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
          <button
            type="button"
            data-testid="jobs-undo"
            className="min-h-11 min-w-11"
            onClick={runUndo}
          >
            {jobText(locale, JOB_MESSAGE_KEYS.undo)}
          </button>
        ) : null}
      </p>
    ) : null;

  return (
    <AppShell
      locale={locale}
      user={account.user}
      accountStatus={account.status}
      currentPath={localePath(locale, "/jobs")}
    >
      <section className="shell-page" aria-labelledby="jobs-heading">
        <h1 id="jobs-heading">{jobText(locale, JOB_MESSAGE_KEYS.pageTitle)}</h1>
        <p>{jobText(locale, JOB_MESSAGE_KEYS.pageLede)}</p>

        <form role="search" onSubmit={applySearch} className="flex flex-wrap items-end gap-2">
          <label className="flex flex-col">
            <span>{jobText(locale, JOB_MESSAGE_KEYS.searchLabel)}</span>
            <input
              key={filter.q ?? ""}
              type="search"
              name="q"
              defaultValue={filter.q ?? ""}
            />
          </label>
          <label className="flex flex-col">
            <span>{jobText(locale, JOB_MESSAGE_KEYS.actionFilter)}</span>
            <select
              value={filter.action ?? ""}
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
          <button type="submit" className="min-h-11 min-w-11">
            {jobText(locale, JOB_MESSAGE_KEYS.searchAction)}
          </button>
          <button
            type="button"
            className="min-h-11 min-w-11"
            onClick={() => replaceParams((params) => RESET_KEYS.forEach((key) => params.delete(key)))}
          >
            {jobText(locale, JOB_MESSAGE_KEYS.resetFilters)}
          </button>
        </form>

        <div
          className="flex flex-wrap gap-1"
          role="group"
          aria-label={jobText(locale, JOB_MESSAGE_KEYS.viewLabel)}
        >
          {(["table", "cards", "compact"] as const).map((value) => (
            <button
              key={value}
              type="button"
              data-testid={`presentation-${value}`}
              aria-pressed={presentation === value}
              className="min-h-11 min-w-11"
              onClick={() => setPresentation(value)}
            >
              {jobText(locale, VIEW_KEYS[value])}
            </button>
          ))}
        </div>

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
            <button type="button" onClick={() => setReloadToken((value) => value + 1)}>
              {jobText(locale, JOB_MESSAGE_KEYS.retry)}
            </button>
          </div>
        ) : null}
        {activeError?.kind === "error" ? (
          <div data-testid="jobs-error" role="alert">
            <p>{jobText(locale, JOB_MESSAGE_KEYS.pageError)}</p>
            {activeError.message ? <p>{activeError.message}</p> : null}
            <button type="button" onClick={() => setReloadToken((value) => value + 1)}>
              {jobText(locale, JOB_MESSAGE_KEYS.retry)}
            </button>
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
              onClearAllMatching={() =>
                setSelectionState({ key: filterKey, ids: selection.ids, token: null })
              }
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
              scoreError={scoreError}
              previousJobId={detail?.previous_id ?? null}
              nextJobId={detail?.next_id ?? null}
              onOpenJobChange={onOpenJobChange}
              onOpenSimilarJob={(id) =>
                replaceParams((params) => {
                  for (const key of RESET_KEYS) {
                    params.delete(key);
                  }
                  params.set("job", id);
                })
              }
            />
            <nav aria-label={jobText(locale, JOB_MESSAGE_KEYS.pagination)} className="flex gap-2">
              <button
                type="button"
                disabled={(filter.page ?? 1) <= 1}
                className="min-h-11 min-w-11"
                onClick={() =>
                  replaceParams((params) => params.set("page", String((filter.page ?? 1) - 1)))
                }
              >
                {jobText(locale, JOB_MESSAGE_KEYS.previousPage)}
              </button>
              <span>
                {jobText(locale, JOB_MESSAGE_KEYS.pageSummary, {
                  page: filter.page ?? 1,
                  total: pageData.total,
                })}
              </span>
              <button
                type="button"
                disabled={!pageData.hasNext}
                className="min-h-11 min-w-11"
                onClick={() =>
                  replaceParams((params) => params.set("page", String((filter.page ?? 1) + 1)))
                }
              >
                {jobText(locale, JOB_MESSAGE_KEYS.nextPage)}
              </button>
            </nav>
          </>
        ) : null}
      </section>
    </AppShell>
  );
}

export function JobsLoading({ locale }: { locale: Locale }) {
  return (
    <section className="shell-page" aria-busy="true" aria-live="polite">
      <h1>{jobText(locale, JOB_MESSAGE_KEYS.pageTitle)}</h1>
      <p role="status">{jobText(locale, JOB_MESSAGE_KEYS.pageLoading)}</p>
    </section>
  );
}
