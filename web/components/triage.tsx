"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { RefreshCw } from "lucide-react";

import { AppShell } from "@/components/app-shell";
import { CommandPalette, type PaletteCommand } from "@/components/command-palette";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogTitle,
} from "@/components/ui/dialog";
import { t, type Locale } from "@/i18n";
import { useAccount } from "@/lib/account";
import {
  JobsRequestError,
  applyJobs,
  createJobSelection,
  getJobDetail,
  listJobs,
  undoJobs,
  type JobAction,
  type JobPostingDTO,
  type JobSelection,
} from "@/lib/jobs-api";

const SCROLL_KEY = "hireex.triage.scroll";
const UNDO_KEY = "hireex.triage.undo";
const OPEN_KEY = "hireex.triage.open";
const PAGE_PARAM = "page";

type TriageQueueProps = {
  locale: Locale;
  pageSize?: number;
};

type Filters = {
  q: string;
  minScore: string;
  source: string;
};

function readStorage(key: string): string | null {
  try {
    return sessionStorage.getItem(key);
  } catch {
    return null;
  }
}

function writeStorage(key: string, value: string | null): void {
  try {
    if (value === null) {
      sessionStorage.removeItem(key);
    } else {
      sessionStorage.setItem(key, value);
    }
  } catch {
    // Session storage can be unavailable; the server remains the source of truth.
  }
}

function selectionKeyOf(filters: Filters, page: number): string {
  return `${page}|${filters.q}|${filters.minScore}|${filters.source}`;
}

function isAbort(error: unknown): boolean {
  return error instanceof Error && error.name === "AbortError";
}

export function TriageQueue({ locale, pageSize = 25 }: TriageQueueProps) {
  const account = useAccount();
  const [filters, setFilters] = useState<Filters>({ q: "", minScore: "", source: "" });
  const [page, setPage] = useState(1);
  const [hydrated, setHydrated] = useState(false);
  const [rows, setRows] = useState<JobPostingDTO[]>([]);
  const [total, setTotal] = useState(0);
  const [hasNext, setHasNext] = useState(false);
  const [loading, setLoading] = useState(true);
  const [stale, setStale] = useState(false);
  const [offline, setOffline] = useState(false);
  const [status, setStatus] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [undoToken, setUndoToken] = useState<string | null>(null);
  const [selectedAll, setSelectedAll] = useState(false);
  const [selectionToken, setSelectionToken] = useState<string | null>(null);
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [openId, setOpenId] = useState<string | null>(null);
  const [detailJob, setDetailJob] = useState<JobPostingDTO | null>(null);
  const [paletteOpen, setPaletteOpen] = useState(false);
  const scrollRef = useRef<HTMLDivElement>(null);
  const hydratedScroll = useRef(false);
  const requestRef = useRef<AbortController | null>(null);
  const actionBusyRef = useRef(false);
  const selectionRequestRef = useRef<AbortController | null>(null);
  const selectionKeyRef = useRef(selectionKeyOf({ q: "", minScore: "", source: "" }, 1));

  /* eslint-disable react-hooks/set-state-in-effect -- URL params are hydrated
     after mount so the static HTML and the first client render stay identical. */
  useEffect(() => {
    if (typeof window === "undefined") {
      return;
    }
    const params = new URLSearchParams(window.location.search);
    const initialFilters: Filters = {
      q: params.get("q") ?? "",
      minScore: params.get("min_score") ?? "",
      source: params.get("source") ?? "",
    };
    const rawPage = Number(params.get(PAGE_PARAM) ?? "1");
    const initialPage = Number.isInteger(rawPage) && rawPage >= 1 ? rawPage : 1;
    selectionKeyRef.current = selectionKeyOf(initialFilters, initialPage);
    setFilters(initialFilters);
    setPage(initialPage);
    setOpenId(params.get("open") ?? readStorage(OPEN_KEY));
    setUndoToken(readStorage(UNDO_KEY));
    setOffline(typeof navigator !== "undefined" && navigator.onLine === false);
    setHydrated(true);
  }, []);
  /* eslint-enable react-hooks/set-state-in-effect */

  const filter = useMemo(
    () => ({
      action: "open" as const,
      archived: false,
      q: filters.q.trim() === "" ? undefined : filters.q,
      min_score: filters.minScore === "" ? undefined : Number(filters.minScore),
      source: filters.source === "" ? undefined : filters.source,
      page,
      page_size: pageSize,
      sort: "recent" as const,
    }),
    [filters, page, pageSize],
  );

  const load = useCallback(
    async (mode: "initial" | "refresh" = "initial") => {
      requestRef.current?.abort();
      const controller = new AbortController();
      requestRef.current = controller;
      try {
        const result = await listJobs(filter, { signal: controller.signal });
        if (controller.signal.aborted) {
          return;
        }
        setRows(result.items);
        setTotal(result.total);
        setHasNext(result.has_next);
        setStale(false);
        setError(null);
      } catch (caught) {
        if (isAbort(caught)) {
          return;
        }
        setStale(true);
        if (mode === "initial" && rows.length === 0) {
          setError(t(locale, "triage.stale"));
        }
      } finally {
        if (!controller.signal.aborted) {
          setLoading(false);
        }
      }
    },
    // `rows.length` is read only for the empty-state decision on first load.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [filter, locale],
  );

  useEffect(() => {
    if (!hydrated) {
      return;
    }
    // Fetching on filter/mount is the intended external-system sync here.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void load();
    return () => requestRef.current?.abort();
  }, [hydrated, load]);

  useEffect(() => {
    if (!hydrated || typeof window === "undefined") {
      return;
    }
    const params = new URLSearchParams();
    if (filters.q !== "") {
      params.set("q", filters.q);
    }
    if (filters.minScore !== "") {
      params.set("min_score", filters.minScore);
    }
    if (filters.source !== "") {
      params.set("source", filters.source);
    }
    if (page > 1) {
      params.set(PAGE_PARAM, String(page));
    }
    if (openId !== null) {
      params.set("open", openId);
    }
    const query = params.toString();
    const next = `${window.location.pathname}${query ? `?${query}` : ""}`;
    if (next !== `${window.location.pathname}${window.location.search}`) {
      window.history.replaceState(null, "", next);
    }
  }, [filters, hydrated, page, openId]);

  useEffect(() => {
    const goOffline = () => setOffline(true);
    const goOnline = () => {
      setOffline(false);
      void load("refresh");
    };
    window.addEventListener("offline", goOffline);
    window.addEventListener("online", goOnline);
    return () => {
      window.removeEventListener("offline", goOffline);
      window.removeEventListener("online", goOnline);
    };
  }, [load]);

  useEffect(() => {
    if (hydratedScroll.current || loading || rows.length === 0) {
      return;
    }
    const stored = readStorage(SCROLL_KEY);
    if (stored !== null && scrollRef.current) {
      scrollRef.current.scrollTop = Number(stored) || 0;
      hydratedScroll.current = true;
    }
  }, [loading, rows]);

  /* eslint-disable react-hooks/set-state-in-effect -- resolving the deep-linked
     item is a fetch/sync with the server, not derived render state. */
  useEffect(() => {
    if (!hydrated || openId === null) {
      setDetailJob(null);
      return;
    }
    if (loading) {
      return;
    }
    const inRows = rows.find((row) => row.id === openId);
    if (inRows) {
      setDetailJob(inRows);
      return;
    }
    let cancelled = false;
    const controller = new AbortController();
    getJobDetail(openId, filter, { signal: controller.signal })
      .then((detail) => {
        if (!cancelled) {
          setDetailJob(detail.item);
        }
      })
      .catch((caught) => {
        if (cancelled || isAbort(caught)) {
          return;
        }
        setDetailJob(null);
        setOpenId(null);
        writeStorage(OPEN_KEY, null);
        setStatus(t(locale, "triage.openUnavailable"));
      });
    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [filter, hydrated, loading, locale, openId, rows]);
  /* eslint-enable react-hooks/set-state-in-effect */

  const rememberUndo = (token: string | null) => {
    setUndoToken(token);
    writeStorage(UNDO_KEY, token);
  };

  const clearSelection = () => {
    setSelectedAll(false);
    setSelectionToken(null);
    setSelectedIds([]);
  };

  const changeFilters = (patch: Partial<Filters>) => {
    const nextFilters = { ...filters, ...patch };
    selectionKeyRef.current = selectionKeyOf(nextFilters, 1);
    selectionRequestRef.current?.abort();
    setFilters(nextFilters);
    setPage(1);
    clearSelection();
  };

  const goPage = (next: number) => {
    const nextPage = Math.max(1, next);
    selectionKeyRef.current = selectionKeyOf(filters, nextPage);
    selectionRequestRef.current?.abort();
    setPage(nextPage);
    clearSelection();
  };

  const currentSelection = (): JobSelection => {
    if (selectedAll && selectionToken !== null) {
      return { kind: "all_matching", token: selectionToken };
    }
    return { kind: "ids", ids: selectedIds };
  };

  const runAction = async (action: JobAction, selection: JobSelection, previousRows: JobPostingDTO[]) => {
    if (offline || actionBusyRef.current) {
      return;
    }
    actionBusyRef.current = true;
    setError(null);
    setStatus(null);
    const removed = new Set(
      selection.kind === "ids" ? selection.ids : previousRows.map((row) => row.id),
    );
    if (openId !== null && removed.has(openId)) {
      setDetailJob(null);
      setOpenId(null);
      writeStorage(OPEN_KEY, null);
    }
    setRows((current) => current.filter((row) => !removed.has(row.id)));
    try {
      const result = await applyJobs(selection, action);
      rememberUndo(result.undo_token);
      const messageKey =
        action === "applied"
          ? "triage.doneApplied"
          : action === "skipped"
            ? "triage.doneSkipped"
            : "triage.doneSaved";
      setStatus(t(locale, messageKey, { count: result.affected }));
      setSelectedAll(false);
      setSelectionToken(null);
      setSelectedIds([]);
      void load("refresh");
    } catch {
      setRows(previousRows);
      setError(t(locale, "triage.failed"));
    } finally {
      actionBusyRef.current = false;
    }
  };

  const undo = async () => {
    if (undoToken === null || offline || actionBusyRef.current) {
      return;
    }
    actionBusyRef.current = true;
    setError(null);
    try {
      await undoJobs(undoToken);
      rememberUndo(null);
      setStatus(t(locale, "triage.undoDone"));
      void load("refresh");
    } catch (caught) {
      if (caught instanceof JobsRequestError && caught.status === 410) {
        rememberUndo(null);
        setStatus(t(locale, "triage.undoExpired"));
        return;
      }
      setError(t(locale, "triage.failed"));
    } finally {
      actionBusyRef.current = false;
    }
  };

  const selectAllMatching = async (checked: boolean) => {
    if (!checked) {
      selectionRequestRef.current?.abort();
      setSelectedAll(false);
      setSelectionToken(null);
      return;
    }
    setError(null);
    selectionRequestRef.current?.abort();
    const controller = new AbortController();
    selectionRequestRef.current = controller;
    const requestedKey = selectionKeyRef.current;
    try {
      const issued = await createJobSelection(filter, { signal: controller.signal });
      // Filters or page changed while the token was in flight: drop it.
      if (controller.signal.aborted || selectionKeyRef.current !== requestedKey) {
        return;
      }
      setSelectionToken(issued.token);
      setSelectedAll(true);
      setSelectedIds([]);
    } catch (caught) {
      if (isAbort(caught) || selectionKeyRef.current !== requestedKey) {
        return;
      }
      setSelectedAll(false);
      setSelectionToken(null);
      setError(t(locale, "triage.failed"));
    }
  };

  const openItem = (job: JobPostingDTO) => {
    setDetailJob(job);
    setOpenId(job.id);
    writeStorage(OPEN_KEY, job.id);
  };

  const closeItem = () => {
    setDetailJob(null);
    setOpenId(null);
    writeStorage(OPEN_KEY, null);
  };

  const openJob =
    openId === null
      ? null
      : (detailJob?.id === openId ? detailJob : rows.find((row) => row.id === openId)) ?? null;

  const selectedCount = selectedAll ? total : selectedIds.length;
  const hasSelection = selectedCount > 0;

  const paletteCommands = useMemo<PaletteCommand[]>(
    () => [
      {
        id: "open-current",
        label: t(locale, "palette.command.openJob"),
        disabled: openId === null && rows.length === 0,
        run: () => {
          const target = openId ?? rows[0]?.id ?? null;
          const job =
            target === null
              ? null
              : (detailJob?.id === target
                  ? detailJob
                  : (rows.find((row) => row.id === target) ?? null));
          if (job) {
            openItem(job);
          }
        },
      },
      {
        id: "apply-selected",
        label: t(locale, "palette.command.applySelected"),
        disabled: !hasSelection || offline,
        run: () => {
          void runAction("applied", currentSelection(), rows);
        },
      },
      {
        id: "skip-selected",
        label: t(locale, "palette.command.skipSelected"),
        disabled: !hasSelection || offline,
        run: () => {
          void runAction("skipped", currentSelection(), rows);
        },
      },
      {
        id: "save-selected",
        label: t(locale, "palette.command.saveSelected"),
        disabled: !hasSelection || offline,
        run: () => {
          void runAction("saved", currentSelection(), rows);
        },
      },
      {
        id: "undo-last",
        label: t(locale, "palette.command.undo"),
        disabled: undoToken === null || offline,
        run: () => {
          void undo();
        },
      },
    ],
    // The callbacks intentionally read the current render's rows/selection.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [
      locale,
      hasSelection,
      offline,
      undoToken,
      selectedAll,
      selectionToken,
      selectedIds,
      rows,
      openId,
      detailJob,
    ],
  );

  return (
    <AppShell
      locale={locale}
      user={account.user}
      accountStatus={account.status}
      currentPath={typeof window === "undefined" ? undefined : window.location.pathname}
    >
      <section className="triage-page" aria-labelledby="triage-heading">
        <header className="triage-header">
          <div>
            <h1 id="triage-heading">{t(locale, "triage.title")}</h1>
            <p className="shell-lede">{t(locale, "triage.lede")}</p>
          </div>
          <div className="triage-header-meta">
            <p data-testid="triage-total">{t(locale, "triage.total", { count: total })}</p>
            <button type="button" className="control" onClick={() => void load("refresh")}>
              <RefreshCw className="size-4" aria-hidden />
              {t(locale, "triage.refresh")}
            </button>
          </div>
        </header>

        {stale ? (
          <p className="triage-banner" data-testid="queue-stale" role="status">
            {t(locale, "triage.stale")}
          </p>
        ) : null}
        {offline ? (
          <p className="triage-banner" data-testid="queue-offline" role="alert">
            {t(locale, "triage.offline")}
          </p>
        ) : null}
        {error !== null ? (
          <p className="triage-banner" role="alert">
            {error}
          </p>
        ) : null}

        {status !== null || undoToken !== null ? (
          <div className="triage-status">
            <span role="status">{status}</span>
            {undoToken !== null ? (
              <button
                type="button"
                className="control"
                disabled={offline}
                onClick={() => void undo()}
              >
                {t(locale, "triage.undo")}
              </button>
            ) : null}
          </div>
        ) : null}

        <form className="triage-filters" onSubmit={(event) => event.preventDefault()}>
          <label>
            <span>{t(locale, "triage.search")}</span>
            <input
              type="text"
              value={filters.q}
              onChange={(event) => changeFilters({ q: event.target.value })}
            />
          </label>
          <label>
            <span>{t(locale, "triage.minScore")}</span>
            <input
              type="number"
              min={0}
              max={100}
              value={filters.minScore}
              onChange={(event) => changeFilters({ minScore: event.target.value })}
            />
          </label>
          <label>
            <span>{t(locale, "triage.source")}</span>
            <select
              value={filters.source}
              onChange={(event) => changeFilters({ source: event.target.value })}
            >
              <option value="">{t(locale, "triage.anySource")}</option>
              <option value="greenhouse">Greenhouse</option>
              <option value="lever">Lever</option>
              <option value="ashby">Ashby</option>
            </select>
          </label>
        </form>

        <div className="triage-bulk" role="group" aria-label={t(locale, "triage.bulk")}>
          <label className="triage-checkbox">
            <input
              type="checkbox"
              checked={selectedAll}
              disabled={offline}
              onChange={(event) => void selectAllMatching(event.target.checked)}
            />
            <span>{t(locale, "triage.selectAllMatching")}</span>
          </label>
          {selectedCount > 0 ? (
            <span className="triage-selected">
              {t(locale, "triage.selected", { count: selectedCount })}
            </span>
          ) : null}
          <button
            type="button"
            className="control"
            disabled={!hasSelection || offline}
            onClick={() => void runAction("applied", currentSelection(), rows)}
          >
            {t(locale, "triage.applySelected")}
          </button>
          <button
            type="button"
            className="control"
            disabled={!hasSelection || offline}
            onClick={() => void runAction("skipped", currentSelection(), rows)}
          >
            {t(locale, "triage.skipSelected")}
          </button>
          <button
            type="button"
            className="control"
            disabled={!hasSelection || offline}
            onClick={() => void runAction("saved", currentSelection(), rows)}
          >
            {t(locale, "triage.saveSelected")}
          </button>
        </div>

        <div
          className="triage-scroll"
          data-testid="triage-scroll"
          ref={scrollRef}
          onScroll={(event) => writeStorage(SCROLL_KEY, String(event.currentTarget.scrollTop))}
        >
          {loading && rows.length === 0 ? (
            <p role="status">{t(locale, "triage.loading")}</p>
          ) : rows.length === 0 ? (
            <p className="empty-state">{t(locale, "triage.empty")}</p>
          ) : (
            <ul className="triage-list" aria-label={t(locale, "triage.queueLabel")}>
              {rows.map((job) => (
                <li key={job.id} className="triage-row" role="listitem">
                  <label className="triage-checkbox">
                    <input
                      type="checkbox"
                      aria-label={t(locale, "triage.selectRow", { title: job.title })}
                      checked={selectedAll || selectedIds.includes(job.id)}
                      disabled={selectedAll}
                      onChange={(event) =>
                        setSelectedIds((current) =>
                          event.target.checked
                            ? [...current, job.id]
                            : current.filter((id) => id !== job.id),
                        )
                      }
                    />
                  </label>
                  <div className="triage-row-main">
                    <h2>{job.title}</h2>
                    <p>
                      {job.company}
                      {job.location !== null ? ` · ${job.location}` : ""}
                    </p>
                  </div>
                  <p className="triage-score">
                    {job.score === null
                      ? t(locale, "jobs.drawer.unscored")
                      : t(locale, "triage.score", { score: job.score })}
                  </p>
                  <div className="triage-row-actions">
                    <a
                      href={job.url}
                      target="_blank"
                      rel="noreferrer"
                      aria-label={t(locale, "triage.originalFor", { title: job.title })}
                    >
                      {t(locale, "triage.original")}
                    </a>
                    <button
                      type="button"
                      className="control"
                      aria-label={t(locale, "triage.openRow", { title: job.title })}
                      onClick={() => openItem(job)}
                    >
                      {t(locale, "triage.actionOpen")}
                    </button>
                    <button
                      type="button"
                      className="control"
                      aria-label={t(locale, "triage.applyRow", { title: job.title })}
                      disabled={offline}
                      onClick={() => void runAction("applied", { kind: "ids", ids: [job.id] }, rows)}
                    >
                      {t(locale, "triage.apply")}
                    </button>
                    <button
                      type="button"
                      className="control"
                      aria-label={t(locale, "triage.skipRow", { title: job.title })}
                      disabled={offline}
                      onClick={() => void runAction("skipped", { kind: "ids", ids: [job.id] }, rows)}
                    >
                      {t(locale, "triage.skip")}
                    </button>
                    <button
                      type="button"
                      className="control"
                      aria-label={t(locale, "triage.saveRow", { title: job.title })}
                      disabled={offline}
                      onClick={() => void runAction("saved", { kind: "ids", ids: [job.id] }, rows)}
                    >
                      {t(locale, "triage.save")}
                    </button>
                  </div>
                </li>
              ))}
            </ul>
          )}
        </div>

        <div className="triage-pager">
          <button
            type="button"
            className="control"
            disabled={page <= 1}
            onClick={() => goPage(page - 1)}
          >
            {t(locale, "triage.previousPage")}
          </button>
          <button
            type="button"
            className="control"
            disabled={!hasNext}
            onClick={() => goPage(page + 1)}
          >
            {t(locale, "triage.nextPage")}
          </button>
        </div>
      </section>

      <Dialog
        modal={false}
        open={openJob !== null}
        onOpenChange={(open) => (open ? undefined : closeItem())}
      >
        <DialogContent className="triage-drawer">
          <DialogTitle>{openJob?.title ?? ""}</DialogTitle>
          <DialogDescription className="sr-only">
            {openJob?.company ?? ""}
          </DialogDescription>
          {openJob !== null ? (
            <>
              <p>
                {openJob.company}
                {openJob.location !== null ? ` · ${openJob.location}` : ""}
              </p>
              <p>
                {openJob.score === null
                  ? t(locale, "jobs.drawer.unscored")
                  : t(locale, "triage.score", { score: openJob.score })}
              </p>
              <a href={openJob.url} target="_blank" rel="noreferrer">
                {t(locale, "triage.original")}
              </a>
            </>
          ) : null}
        </DialogContent>
      </Dialog>

      <CommandPalette
        locale={locale}
        open={paletteOpen}
        onOpenChange={setPaletteOpen}
        commands={paletteCommands}
        shortcutCapture
        context={{ route: "/triage", selectedCount, matchingCount: total, openItemId: openId }}
      />
    </AppShell>
  );
}
