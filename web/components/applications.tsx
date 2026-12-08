"use client";

import { useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";

import { AppShell } from "@/components/app-shell";
import { useAccount } from "@/lib/account";
import { localePath, stripLocalePrefix, type Locale } from "@/i18n";
import {
  jobFilterFromSearchParams,
  jobFilterToSearchParams,
} from "@/lib/job-filters";
import {
  createSavedView,
  deleteSavedView,
  getJobState,
  listJobs,
  listSavedViews,
  updateJobNote,
  type JobAction,
  type JobFilter,
  type JobPostingDTO,
  type SavedViewDTO,
} from "@/lib/jobs-api";

export const APPLICATION_STATUSES = [
  "next",
  "applied",
  "interview",
  "offer",
  "rejected",
  "skipped",
  "archived",
] as const;

export type ApplicationStatus = (typeof APPLICATION_STATUSES)[number];

const ALIAS_STATUSES = ["applied", "skipped", "rejected", "archived"] as const;
const HISTORY_STATUSES = ["applied", "skipped", "rejected", "archived"] as const;

export function isApplicationStatus(value: unknown): value is ApplicationStatus {
  return (
    typeof value === "string" &&
    (APPLICATION_STATUSES as readonly string[]).includes(value)
  );
}

function isAliasStatus(
  value: string,
): value is "applied" | "skipped" | "rejected" | "archived" {
  return (ALIAS_STATUSES as readonly string[]).includes(value);
}

function isHistoryStatus(
  value: unknown,
): value is "applied" | "skipped" | "rejected" | "archived" {
  return (
    typeof value === "string" &&
    (HISTORY_STATUSES as readonly string[]).includes(value)
  );
}

/**
 * Resolve one of the legal application/history URLs into a status tab.
 *
 * Only `/applied`, `/skipped`, `/rejected`, and `/archived` are path aliases.
 * `next`/`interview`/`offer` are exposed only through `/applications?tab=`.
 * Unknown history statuses fall back to `applied`; an unknown surface falls
 * back to the open `next` queue.
 */
export function resolveApplicationsStatus(pathname: string): ApplicationStatus {
  const url = new URL(String(pathname), "http://localhost");
  const segments = stripLocalePrefix(url.pathname).split("/").filter(Boolean);
  if (segments.length !== 1) {
    return "next";
  }
  const [segment] = segments;
  if (isAliasStatus(segment)) {
    return segment;
  }
  if (segment === "applications") {
    const tab = url.searchParams.get("tab");
    return isApplicationStatus(tab) ? tab : "next";
  }
  if (segment === "history") {
    const status = url.searchParams.get("status");
    return isHistoryStatus(status) ? status : "applied";
  }
  return "next";
}

function statusFilter(status: ApplicationStatus): JobFilter {
  if (status === "archived") {
    return { archived: true };
  }
  if (status === "next") {
    return { action: "open" };
  }
  return { action: status };
}

export function applicationsHref(locale: Locale, status: ApplicationStatus): string {
  return localePath(
    locale,
    status === "next" ? "/applications" : `/applications?tab=${status}`,
  );
}

const EN_COPY = {
  title: "Applications",
  lede: "Every status you have recorded, with private notes and saved filters.",
  statusLabel: "Application status",
  tabNext: "Next",
  tabApplied: "Applied",
  tabInterview: "Interview",
  tabOffer: "Offer",
  tabRejected: "Rejected",
  tabSkipped: "Skipped",
  tabArchived: "Archived",
  searchLabel: "Search applications",
  search: "Search",
  viewName: "View name",
  saveView: "Save view",
  savedViews: "Saved views",
  noSavedViews: "No saved views yet.",
  apply: "Apply",
  deleteView: "Delete",
  loading: "Loading applications",
  empty: "No applications in this view.",
  error: "Applications could not load.",
  retry: "Retry",
  editNote: "Edit note",
  noteLabel: "Private note",
  noteHint: "Only you can see this note.",
  reasonLabel: "Reason",
  saveNote: "Save note",
  cancelNote: "Cancel",
  noteError: "The note could not be saved.",
  savedViewsError: "Saved views could not load.",
  saveViewError: "The view could not be saved.",
  deleteViewError: "The view could not be deleted.",
  openOriginal: "Open original posting",
  archivedBadge: "Archived",
  actionOpen: "Open",
  actionSaved: "Saved",
} as const;

type CopyKey = keyof typeof EN_COPY;

const COPY: Record<Locale, Record<CopyKey, string>> = {
  en: EN_COPY,
  ru: {
    title: "Отклики",
    lede: "Все записанные статусы, личные заметки и сохранённые фильтры.",
    statusLabel: "Статус отклика",
    tabNext: "Далее",
    tabApplied: "Отправлено",
    tabInterview: "Интервью",
    tabOffer: "Оффер",
    tabRejected: "Отказ",
    tabSkipped: "Пропущено",
    tabArchived: "В архиве",
    searchLabel: "Поиск откликов",
    search: "Найти",
    viewName: "Название фильтра",
    saveView: "Сохранить фильтр",
    savedViews: "Сохранённые фильтры",
    noSavedViews: "Сохранённых фильтров пока нет.",
    apply: "Применить",
    deleteView: "Удалить",
    loading: "Загружаем отклики",
    empty: "В этом представлении пока нет откликов.",
    error: "Не удалось загрузить отклики.",
    retry: "Повторить",
    editNote: "Изменить заметку",
    noteLabel: "Личная заметка",
    noteHint: "Заметку видите только вы.",
    reasonLabel: "Причина",
    saveNote: "Сохранить заметку",
    cancelNote: "Отмена",
    noteError: "Не удалось сохранить заметку.",
    savedViewsError: "Не удалось загрузить сохранённые фильтры.",
    saveViewError: "Не удалось сохранить фильтр.",
    deleteViewError: "Не удалось удалить фильтр.",
    openOriginal: "Открыть исходную вакансию",
    archivedBadge: "В архиве",
    actionOpen: "Открыто",
    actionSaved: "Сохранено",
  },
  he: {
    title: "מועמדויות",
    lede: "כל הסטטוסים שנרשמו, הערות פרטיות ומסננים שמורים.",
    statusLabel: "סטטוס מועמדות",
    tabNext: "הבא",
    tabApplied: "הוגש",
    tabInterview: "ראיון",
    tabOffer: "הצעה",
    tabRejected: "נדחה",
    tabSkipped: "דולג",
    tabArchived: "בארכיון",
    searchLabel: "חיפוש מועמדויות",
    search: "חיפוש",
    viewName: "שם המסנן",
    saveView: "שמירת מסנן",
    savedViews: "מסננים שמורים",
    noSavedViews: "אין עדיין מסננים שמורים.",
    apply: "החלה",
    deleteView: "מחיקה",
    loading: "טוען מועמדויות",
    empty: "אין מועמדויות בתצוגה זו.",
    error: "לא ניתן היה לטעון מועמדויות.",
    retry: "ניסיון חוזר",
    editNote: "עריכת הערה",
    noteLabel: "הערה פרטית",
    noteHint: "רק אתה רואה את ההערה.",
    reasonLabel: "סיבה",
    saveNote: "שמירת הערה",
    cancelNote: "ביטול",
    noteError: "לא ניתן היה לשמור את ההערה.",
    savedViewsError: "לא ניתן היה לטעון מסננים שמורים.",
    saveViewError: "לא ניתן היה לשמור את המסנן.",
    deleteViewError: "לא ניתן היה למחוק את המסנן.",
    openOriginal: "פתיחת המשרה המקורית",
    archivedBadge: "בארכיון",
    actionOpen: "פתוח",
    actionSaved: "נשמר",
  },
};

/** Catalog keys the coordinator can mirror into `messages/{en,ru,he}.json`. */
export const APPLICATIONS_MESSAGE_KEYS: Record<CopyKey, string> = {
  title: "applications.title",
  lede: "applications.lede",
  statusLabel: "applications.statusLabel",
  tabNext: "applications.tab.next",
  tabApplied: "applications.tab.applied",
  tabInterview: "applications.tab.interview",
  tabOffer: "applications.tab.offer",
  tabRejected: "applications.tab.rejected",
  tabSkipped: "applications.tab.skipped",
  tabArchived: "applications.tab.archived",
  searchLabel: "applications.searchLabel",
  search: "applications.search",
  viewName: "applications.viewName",
  saveView: "applications.saveView",
  savedViews: "applications.savedViews",
  noSavedViews: "applications.noSavedViews",
  apply: "applications.apply",
  deleteView: "applications.deleteView",
  loading: "applications.loading",
  empty: "applications.empty",
  error: "applications.error",
  retry: "applications.retry",
  editNote: "applications.editNote",
  noteLabel: "applications.noteLabel",
  noteHint: "applications.noteHint",
  reasonLabel: "applications.reasonLabel",
  saveNote: "applications.saveNote",
  cancelNote: "applications.cancelNote",
  noteError: "applications.noteError",
  savedViewsError: "applications.savedViewsError",
  saveViewError: "applications.saveViewError",
  deleteViewError: "applications.deleteViewError",
  openOriginal: "applications.openOriginal",
  archivedBadge: "applications.archivedBadge",
  actionOpen: "applications.action.open",
  actionSaved: "applications.action.saved",
};

type LoadState = "loading" | "ready" | "error";
type NoteEditor = {
  id: string;
  note: string;
  reason: string;
  status: "loading" | "ready" | "saving" | "error";
};

function isAbort(error: unknown): boolean {
  return error instanceof Error && error.name === "AbortError";
}

function copyFor(locale: Locale): Record<CopyKey, string> {
  return COPY[locale];
}

function actionLabel(copy: Record<CopyKey, string>, status: ApplicationStatus): string {
  switch (status) {
    case "next":
      return copy.tabNext;
    case "applied":
      return copy.tabApplied;
    case "interview":
      return copy.tabInterview;
    case "offer":
      return copy.tabOffer;
    case "rejected":
      return copy.tabRejected;
    case "skipped":
      return copy.tabSkipped;
    case "archived":
      return copy.tabArchived;
  }
}

function postingActionLabel(
  copy: Record<CopyKey, string>,
  action: JobAction,
): string {
  switch (action) {
    case "open":
      return copy.actionOpen;
    case "saved":
      return copy.actionSaved;
    case "applied":
      return copy.tabApplied;
    case "interview":
      return copy.tabInterview;
    case "offer":
      return copy.tabOffer;
    case "rejected":
      return copy.tabRejected;
    case "skipped":
      return copy.tabSkipped;
  }
}

function statusFromQuery(params: URLSearchParams): ApplicationStatus | null {
  if (params.get("archived") === "true") {
    return "archived";
  }
  const action = params.get("action");
  if (action === "open") {
    return "next";
  }
  return isApplicationStatus(action) ? action : null;
}

export type ApplicationsProps = {
  locale: Locale;
  status: ApplicationStatus | string;
  /** Raw URL query (without `?`) supplied by the route; the filter source. */
  query?: string;
  onNavigate?: (href: string) => void;
};

/** Canonical `/applications` URL with the status tab and all preserved params. */
function canonicalApplicationsHref(
  locale: Locale,
  status: ApplicationStatus,
  params: URLSearchParams,
): string {
  const next = new URLSearchParams(params);
  next.delete("action");
  next.delete("archived");
  next.delete("status");
  if (status === "next") {
    next.delete("tab");
  } else {
    next.set("tab", status);
  }
  const base = localePath(locale, "/applications");
  const query = next.toString();
  return query === "" ? base : `${base}?${query}`;
}

export default function Applications({
  locale,
  status,
  query = "",
  onNavigate,
}: ApplicationsProps) {
  const resolved = isApplicationStatus(status) ? status : "next";
  const copy = copyFor(locale);
  const account = useAccount();
  const urlParams = useMemo(() => new URLSearchParams(query), [query]);
  const routeQuery = urlParams.get("q") ?? "";
  const urlFilter = useMemo(
    () => jobFilterFromSearchParams(urlParams),
    [urlParams],
  );
  const [searchDraft, setSearchDraft] = useState({
    route: routeQuery,
    value: routeQuery,
  });
  if (searchDraft.route !== routeQuery) {
    setSearchDraft({ route: routeQuery, value: routeQuery });
  }
  const search = searchDraft.value;

  const [jobs, setJobs] = useState<JobPostingDTO[]>([]);
  const [listState, setListState] = useState<LoadState>("loading");
  const [listToken, setListToken] = useState(0);
  const [views, setViews] = useState<SavedViewDTO[]>([]);
  const [viewsState, setViewsState] = useState<LoadState>("loading");
  const [viewsError, setViewsError] = useState<"load" | "save" | "delete" | null>(null);
  const [viewName, setViewName] = useState("");

  const [noteEditor, setNoteEditor] = useState<NoteEditor | null>(null);
  const [noteSaveError, setNoteSaveError] = useState(false);
  const noteRequest = useRef(0);
  const noteController = useRef<AbortController | null>(null);

  useEffect(
    () => () => {
      noteController.current?.abort();
    },
    [],
  );

  useEffect(() => {
    let cancelled = false;
    const controller = new AbortController();
    const statusPart = statusFilter(resolved);
    const filter: JobFilter = {
      ...urlFilter,
      action: statusPart.action ?? null,
      archived: statusPart.archived ?? null,
    };
    listJobs(filter, { signal: controller.signal })
      .then((page) => {
        if (cancelled) {
          return;
        }
        setJobs(page.items);
        setListState("ready");
      })
      .catch((error: unknown) => {
        if (cancelled || isAbort(error)) {
          return;
        }
        setListState("error");
      });
    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [resolved, urlFilter, listToken]);

  useEffect(() => {
    let cancelled = false;
    const controller = new AbortController();
    listSavedViews({ signal: controller.signal })
      .then((result) => {
        if (cancelled) {
          return;
        }
        setViews(result.views);
        setViewsState("ready");
        setViewsError(null);
      })
      .catch((error: unknown) => {
        if (cancelled || isAbort(error)) {
          return;
        }
        setViewsState("error");
        setViewsError("load");
      });
    return () => {
      cancelled = true;
      controller.abort();
    };
  }, []);

  const tabs = useMemo(
    () =>
      APPLICATION_STATUSES.map((tab) => ({
        status: tab,
        label: actionLabel(copy, tab),
        href: applicationsHref(locale, tab),
      })),
    [copy, locale],
  );

  function submitSearch(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const params = new URLSearchParams(query);
    const trimmed = search.trim();
    if (trimmed === "") {
      params.delete("q");
    } else {
      params.set("q", trimmed);
    }
    params.delete("page");
    setListState("loading");
    // A submit must refetch even when the canonical URL is unchanged.
    setListToken((value) => value + 1);
    if (onNavigate) {
      onNavigate(canonicalApplicationsHref(locale, resolved, params));
    }
  }

  async function saveView(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const name = viewName.trim();
    if (name === "") {
      return;
    }
    // Persist only the canonical JobFilter fields. Route state such as
    // `status`/`tab` and unrelated params (utm, links) must never reach the
    // strict backend validator.
    const storedFilter = jobFilterFromSearchParams(new URLSearchParams(query));
    const params = jobFilterToSearchParams({
      ...storedFilter,
      ...statusFilter(resolved),
    });
    try {
      const view = await createSavedView({ name, query: params.toString() });
      setViews((current) => [...current, view]);
      setViewsState("ready");
      setViewsError(null);
      setViewName("");
    } catch {
      setViewsError("save");
    }
  }

  function applyView(view: SavedViewDTO) {
    const params = new URLSearchParams(view.query);
    const target = statusFromQuery(params) ?? resolved;
    const href = canonicalApplicationsHref(locale, target, params);
    setListState("loading");
    setListToken((value) => value + 1);
    if (onNavigate) {
      onNavigate(href);
    }
  }

  async function removeView(view: SavedViewDTO) {
    try {
      await deleteSavedView(view.id);
      setViews((current) => current.filter((entry) => entry.id !== view.id));
      setViewsError(null);
    } catch {
      setViewsError("delete");
    }
  }

  async function openNote(item: JobPostingDTO) {
    const request = noteRequest.current + 1;
    noteRequest.current = request;
    noteController.current?.abort();
    const controller = new AbortController();
    noteController.current = controller;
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
          return current.status === "loading"
            ? { ...current, status: "ready" }
            : current;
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
        current !== null && current.id === item.id
          ? { ...current, status: "error" }
          : current,
      );
    }
  }

  async function saveNote(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (noteEditor === null || noteEditor.status !== "ready") {
      return;
    }
    const target = noteEditor.id;
    setNoteSaveError(false);
    setNoteEditor((current) =>
      current !== null && current.id === target
        ? { ...current, status: "saving" }
        : current,
    );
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
      setNoteEditor((current) =>
        current !== null && current.id === target
          ? { ...current, status: "ready" }
          : current,
      );
    }
  }

  const currentPath = applicationsHref(locale, resolved);

  return (
    <AppShell
      locale={locale}
      user={account.user}
      accountStatus={account.status}
      currentPath={currentPath}
    >
      <section className="shell-page" aria-labelledby="applications-heading">
        <div>
          <h1 id="applications-heading">{copy.title}</h1>
          <p className="shell-lede">{copy.lede}</p>
        </div>

        <nav aria-label={copy.statusLabel} className="application-tabs">
          {tabs.map((tab) => (
            <Link
              key={tab.status}
              href={tab.href}
              aria-current={tab.status === resolved ? "page" : undefined}
            >
              {tab.label}
            </Link>
          ))}
        </nav>

        <form role="search" onSubmit={submitSearch} className="application-search">
          <label htmlFor="applications-search">{copy.searchLabel}</label>
          <input
            id="applications-search"
            type="search"
            value={search}
            onChange={(event) =>
              setSearchDraft({ route: routeQuery, value: event.target.value })
            }
          />
          <button type="submit" className="control">
            {copy.search}
          </button>
        </form>

        {listState === "loading" ? (
          <p className="shell-panel" role="status" aria-busy="true">
            {copy.loading}
          </p>
        ) : null}

        {listState === "error" ? (
          <div className="shell-panel error" role="alert" data-testid="applications-error">
            <p>{copy.error}</p>
            <button
              type="button"
              className="control"
              onClick={() => {
                setListState("loading");
                setListToken((value) => value + 1);
              }}
            >
              {copy.retry}
            </button>
          </div>
        ) : null}

        {listState === "ready" && jobs.length === 0 ? (
          <p className="empty-state" data-testid="applications-empty">
            {copy.empty}
          </p>
        ) : null}

        {listState === "ready" && jobs.length > 0 ? (
          <ul className="application-list">
            {jobs.map((item) => (
              <li key={item.id} className="application-list-item">
                <article
                  className="shell-panel application-row"
                  data-testid={`application-row-${item.id}`}
                >
                  <header>
                    <h2>{item.title}</h2>
                    <p>
                      {item.company}
                      {item.location ? ` · ${item.location}` : ""}
                    </p>
                    <p className="application-badges">
                      <span>{postingActionLabel(copy, item.action)}</span>
                      {item.archived ? <span>{copy.archivedBadge}</span> : null}
                    </p>
                  </header>
                  <div className="application-row-actions">
                    <a href={item.url} target="_blank" rel="noreferrer">
                      {copy.openOriginal}
                    </a>
                    <button
                      type="button"
                      className="control"
                      onClick={() => {
                        void openNote(item);
                      }}
                    >
                      {copy.editNote}
                    </button>
                  </div>

                  {noteEditor?.id === item.id ? (
                    <form className="application-note" onSubmit={saveNote}>
                      <label htmlFor={`note-${item.id}`}>{copy.noteLabel}</label>
                      <textarea
                        id={`note-${item.id}`}
                        value={noteEditor.note}
                        onChange={(event) =>
                          setNoteEditor({ ...noteEditor, note: event.target.value })
                        }
                        disabled={noteEditor.status !== "ready"}
                      />
                      <p className="application-note-hint">{copy.noteHint}</p>
                      <label htmlFor={`reason-${item.id}`}>{copy.reasonLabel}</label>
                      <textarea
                        id={`reason-${item.id}`}
                        value={noteEditor.reason}
                        onChange={(event) =>
                          setNoteEditor({ ...noteEditor, reason: event.target.value })
                        }
                        disabled={noteEditor.status !== "ready"}
                      />
                      {noteEditor.status === "loading" ? (
                        <p role="status">{copy.loading}</p>
                      ) : null}
                      {noteEditor.status === "error" || noteSaveError ? (
                        <p role="alert" className="error">
                          {copy.noteError}
                        </p>
                      ) : null}
                      <div className="application-note-actions">
                        <button
                          type="submit"
                          className="control"
                          disabled={noteEditor.status !== "ready"}
                        >
                          {copy.saveNote}
                        </button>
                        <button
                          type="button"
                          className="control"
                          onClick={() => setNoteEditor(null)}
                        >
                          {copy.cancelNote}
                        </button>
                      </div>
                    </form>
                  ) : null}
                </article>
              </li>
            ))}
          </ul>
        ) : null}

        <section className="shell-panel" aria-labelledby="saved-views-heading">
          <h2 id="saved-views-heading">{copy.savedViews}</h2>

          {viewsState === "loading" ? <p role="status">{copy.loading}</p> : null}

          {viewsError !== null ? (
            <p className="error" role="alert">
              {viewsError === "load"
                ? copy.savedViewsError
                : viewsError === "save"
                  ? copy.saveViewError
                  : copy.deleteViewError}
            </p>
          ) : null}

          {viewsState === "ready" && views.length === 0 ? (
            <p className="empty-state">{copy.noSavedViews}</p>
          ) : null}

          {views.length > 0 ? (
            <ul className="saved-view-list">
              {views.map((view) => (
                <li key={view.id} data-testid={`saved-view-${view.id}`}>
                  <span>{view.name}</span>
                  <button
                    type="button"
                    className="control"
                    onClick={() => applyView(view)}
                  >
                    {copy.apply}
                  </button>
                  <button
                    type="button"
                    className="control"
                    onClick={() => {
                      void removeView(view);
                    }}
                  >
                    {copy.deleteView}
                  </button>
                </li>
              ))}
            </ul>
          ) : null}

          <form className="saved-view-form" onSubmit={saveView}>
            <label htmlFor="saved-view-name">{copy.viewName}</label>
            <input
              id="saved-view-name"
              value={viewName}
              onChange={(event) => setViewName(event.target.value)}
            />
            <button type="submit" className="control">
              {copy.saveView}
            </button>
          </form>
        </section>
      </section>
    </AppShell>
  );
}

/** Locale-complete loading shell used by the static route Suspense boundaries. */
export function ApplicationsLoading({ locale }: { locale: Locale }) {
  const copy = copyFor(locale);
  return (
    <section className="shell-page" aria-busy="true" aria-live="polite">
      <h1>{copy.title}</h1>
      <p role="status">{copy.loading}</p>
    </section>
  );
}

/**
 * Client resolver for thin history/applications wrappers. `useSearchParams`
 * keeps the static page prerenderable inside the wrapper's Suspense boundary.
 */
export function ApplicationsRoute({ locale }: { locale: Locale }) {
  const pathname = usePathname();
  const router = useRouter();
  const searchParams = useSearchParams();
  const suffix = searchParams.toString();
  const status = resolveApplicationsStatus(`${pathname}${suffix ? `?${suffix}` : ""}`);
  return (
    <Applications
      locale={locale}
      status={status}
      query={suffix}
      onNavigate={(href) => router.push(href)}
    />
  );
}
