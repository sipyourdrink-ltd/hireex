import { createElement, Suspense, useState, type ReactNode } from "react";

import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

import type { Locale } from "@/i18n";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const routerMock = vi.hoisted(() => ({ push: vi.fn(), replace: vi.fn() }));

vi.mock("next/navigation", () => ({
  usePathname: () => "/applications",
  useRouter: () => routerMock,
  useSearchParams: () => new URLSearchParams(),
  notFound: () => {
    throw new Error("NEXT_NOT_FOUND");
  },
}));
vi.mock("next/link", () => ({
  default: ({ href, children }: { href: string; children?: ReactNode }) =>
    createElement("a", { href }, children),
}));

import EnglishApplicationsPage from "@/app/(en)/applications/page";
import EnglishAppliedPage from "@/app/(en)/applied/page";
import EnglishArchivedPage from "@/app/(en)/archived/page";
import EnglishHistoryPage from "@/app/(en)/history/page";
import EnglishRejectedPage from "@/app/(en)/rejected/page";
import EnglishSkippedPage from "@/app/(en)/skipped/page";
import LocalizedApplicationsPage from "@/app/(localized)/[lang]/applications/page";
import LocalizedHistoryPage from "@/app/(localized)/[lang]/history/page";
import LocalizedStatusPage, {
  generateStaticParams as localizedAliasParams,
} from "@/app/(localized)/[lang]/[status]/page";
import Applications, {
  ApplicationsLoading,
  ApplicationsRoute,
  resolveApplicationsStatus,
  type ApplicationStatus,
} from "@/components/applications";
import type {
  JobAction,
  JobActionState,
  JobPostingDTO,
} from "@/lib/jobs-api";

type SavedView = { id: string; name: string; query: string };

type RecordedCall = {
  method: string;
  url: URL;
  body: Record<string, unknown> | null;
};

const COLLECTED_AT = "2026-12-01T09:00:00Z";

function job(id: string, overrides: Partial<JobPostingDTO> = {}): JobPostingDTO {
  return {
    id,
    url: `https://boards.example.test/jobs/${id}`,
    attribution: "synthetic fixture",
    source: "greenhouse",
    source_job_id: `source-${id}`,
    title: `Synthetic role ${id}`,
    company: "Synthetic Labs",
    location: "Tel Aviv",
    work_type: "remote",
    salary_min: "120000",
    salary_max: "160000",
    salary_currency: "ILS",
    salary_period: "year",
    keywords: ["typescript", "testing"],
    description: "A complete synthetic posting used only by the test contract.",
    posted_at: "2026-11-30T09:00:00Z",
    collected_at: COLLECTED_AT,
    first_seen_at: COLLECTED_AT,
    last_seen_at: COLLECTED_AT,
    action: "applied",
    archived: false,
    score: null,
    duplicate: null,
    ...overrides,
  };
}

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

function requestURL(input: RequestInfo | URL): URL {
  const raw =
    typeof input === "string"
      ? input
      : input instanceof URL
        ? input.toString()
        : input.url;
  return new URL(raw, "http://localhost");
}

/**
 * A complete in-memory stand-in for the endpoints the applications view reads
 * and writes. It is a real HTTP-boundary fake: no module mocking, no sleeps, and
 * every list response is a full JobPage DTO.
 */
class FakeApplicationsApi {
  readonly calls: RecordedCall[] = [];
  readonly states = new Map<string, JobActionState>();
  readonly views: SavedView[] = [];
  readonly failStateIds = new Set<string>();
  readonly deferredStateIds = new Set<string>();
  failNextList = false;
  failNextNotePut = false;
  private viewSequence = 0;
  private stateResolvers = new Map<string, (note: string) => void>();

  constructor(public items: JobPostingDTO[]) {
    for (const item of items) {
      this.states.set(item.id, {
        action: item.action,
        archived: item.archived,
        note: null,
        reason: null,
        updated_at: null,
      });
    }
  }

  resolveState(id: string, note: string) {
    const resolver = this.stateResolvers.get(id);
    if (!resolver) {
      throw new Error(`no deferred state request for ${id}`);
    }
    this.stateResolvers.delete(id);
    resolver(note);
  }

  readonly fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = requestURL(input);
    const method = (init?.method ?? "GET").toUpperCase();
    const body = init?.body ? (JSON.parse(String(init.body)) as Record<string, unknown>) : null;
    this.calls.push({ method, url, body });

    if (url.pathname === "/api/jobs" && method === "GET") {
      if (this.failNextList) {
        this.failNextList = false;
        return json({ detail: "listing unavailable" }, 503);
      }
      const action = url.searchParams.get("action");
      const archived = url.searchParams.get("archived");
      const query = url.searchParams.get("q");
      let rows = this.items;
      if (action !== null) {
        rows = rows.filter((item) => item.action === action);
      }
      if (archived === "true") {
        rows = rows.filter((item) => item.archived);
      } else if (archived === "false") {
        rows = rows.filter((item) => !item.archived);
      }
      if (query) {
        const needle = query.toLowerCase();
        rows = rows.filter((item) =>
          `${item.title} ${item.company}`.toLowerCase().includes(needle),
        );
      }
      return json({
        items: rows,
        total: rows.length,
        page: 1,
        page_size: 20,
        has_next: false,
      });
    }

    const stateMatch = /^\/api\/jobs\/([^/]+)\/state$/.exec(url.pathname);
    if (stateMatch && method === "GET") {
      const id = stateMatch[1];
      const state = this.states.get(id);
      if (!state) {
        return json({ detail: "Job not found" }, 404);
      }
      if (this.failStateIds.has(id)) {
        this.failStateIds.delete(id);
        return json({ detail: "state unavailable" }, 503);
      }
      if (this.deferredStateIds.has(id)) {
        this.deferredStateIds.delete(id);
        return new Promise<Response>((resolve) => {
          this.stateResolvers.set(id, (note) => {
            const current = this.states.get(id);
            if (current) {
              current.note = note;
              current.updated_at = "2026-12-08T10:00:00Z";
            }
            resolve(json(current ?? state));
          });
        });
      }
      return json(state);
    }

    const noteMatch = /^\/api\/jobs\/([^/]+)\/note$/.exec(url.pathname);
    if (noteMatch && method === "PUT") {
      if (this.failNextNotePut) {
        this.failNextNotePut = false;
        return json({ detail: "note unavailable" }, 503);
      }
      const state = this.states.get(noteMatch[1]);
      if (!state) {
        return json({ detail: "Job not found" }, 404);
      }
      const updated: JobActionState = {
        ...state,
        note: typeof body?.note === "string" ? body.note : null,
        reason:
          typeof body?.reason === "string" ? body.reason : state.reason ?? null,
        updated_at: "2026-12-08T10:00:00Z",
      };
      this.states.set(noteMatch[1], updated);
      return json(updated);
    }

    if (url.pathname === "/api/saved-views" && method === "GET") {
      return json({ views: this.views });
    }
    if (url.pathname === "/api/saved-views" && method === "POST") {
      this.viewSequence += 1;
      const view: SavedView = {
        id: `view-${this.viewSequence}`,
        name: typeof body?.name === "string" ? body.name : "",
        query: typeof body?.query === "string" ? body.query : "",
      };
      this.views.push(view);
      return json({ view }, 201);
    }
    const viewMatch = /^\/api\/saved-views\/([^/]+)$/.exec(url.pathname);
    if (viewMatch && method === "DELETE") {
      const index = this.views.findIndex((view) => view.id === viewMatch[1]);
      if (index >= 0) {
        this.views.splice(index, 1);
      }
      return new Response(null, { status: 204 });
    }

    return json({ detail: `unexpected ${method} ${url.pathname}` }, 500);
  });
}

function jobsCalls(api: FakeApplicationsApi): URL[] {
  return api.calls
    .filter((call) => call.method === "GET" && call.url.pathname === "/api/jobs")
    .map((call) => call.url);
}

function lastJobsCall(api: FakeApplicationsApi): URL {
  const calls = jobsCalls(api);
  const last = calls.at(-1);
  if (!last) {
    throw new Error("the applications view made no listing request");
  }
  return last;
}

async function waitForJobsQuery(
  api: FakeApplicationsApi,
  predicate: (params: URLSearchParams) => boolean,
): Promise<void> {
  await waitFor(() => {
    expect(predicate(lastJobsCall(api).searchParams)).toBe(true);
  });
}

function expectedMapping(status: ApplicationStatus): {
  action: JobAction | null;
  archived: string | null;
} {
  if (status === "archived") {
    return { action: null, archived: "true" };
  }
  const action: JobAction = status === "next" ? "open" : status;
  return { action, archived: null };
}

function ApplicationsHarness({
  locale,
  initialUrl,
  onPush,
}: {
  locale: Locale;
  initialUrl: string;
  onPush?: (href: string) => void;
}) {
  const [url, setUrl] = useState(initialUrl);
  const parsed = new URL(url, "http://localhost");
  return createElement(Applications, {
    locale,
    status: resolveApplicationsStatus(url),
    query: parsed.search.replace(/^\?/, ""),
    onNavigate: (href: string) => {
      onPush?.(href);
      setUrl(href);
    },
  });
}

describe("applications history, aliases, notes and saved views", () => {
  beforeEach(() => {
    localStorage.clear();
    document.documentElement.lang = "en";
    document.documentElement.dir = "ltr";
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("test_history_aliases_notes_and_saved_views", async () => {
    const user = userEvent.setup();
    const appliedOpen = job("job-1", {
      title: "Senior Engineer",
      action: "applied",
      archived: false,
    });
    const appliedArchived = job("job-2", {
      title: "Staff Engineer",
      action: "applied",
      archived: true,
    });
    const stillOpen = job("job-3", {
      title: "Open Decision",
      action: "open",
      archived: false,
    });
    const api = new FakeApplicationsApi([appliedOpen, appliedArchived, stillOpen]);
    vi.stubGlobal("fetch", api.fetch);

    // Legacy aliases and status tabs all resolve to the same locked slices.
    expect(resolveApplicationsStatus("/applied")).toBe("applied");
    expect(resolveApplicationsStatus("/skipped")).toBe("skipped");
    expect(resolveApplicationsStatus("/rejected")).toBe("rejected");
    expect(resolveApplicationsStatus("/archived")).toBe("archived");
    expect(resolveApplicationsStatus("/history?status=applied")).toBe("applied");
    expect(resolveApplicationsStatus("/history?status=skipped")).toBe("skipped");
    expect(resolveApplicationsStatus("/history?status=rejected")).toBe("rejected");
    expect(resolveApplicationsStatus("/history?status=archived")).toBe("archived");
    expect(resolveApplicationsStatus("/applications")).toBe("next");
    expect(resolveApplicationsStatus("/applications?tab=next")).toBe("next");
    expect(resolveApplicationsStatus("/applications?tab=applied")).toBe("applied");
    expect(resolveApplicationsStatus("/applications?tab=interview")).toBe("interview");
    expect(resolveApplicationsStatus("/applications?tab=offer")).toBe("offer");
    expect(resolveApplicationsStatus("/applications?tab=rejected")).toBe("rejected");
    expect(resolveApplicationsStatus("/applications?tab=skipped")).toBe("skipped");
    expect(resolveApplicationsStatus("/applications?tab=archived")).toBe("archived");

    // Unknown legacy statuses fall back safely instead of erroring or 404ing.
    // `/next`, `/interview`, and `/offer` are deliberately not path aliases;
    // only `/applications?tab=` exposes those views.
    expect(resolveApplicationsStatus("/next")).toBe("next");
    expect(resolveApplicationsStatus("/interview")).toBe("next");
    expect(resolveApplicationsStatus("/offer")).toBe("next");
    expect(resolveApplicationsStatus("/history?status=ghosted")).toBe("applied");
    expect(resolveApplicationsStatus("/history")).toBe("applied");
    expect(resolveApplicationsStatus("/applications?tab=ghosted")).toBe("next");
    expect(resolveApplicationsStatus("/unexpected")).toBe("next");

    const statuses: ApplicationStatus[] = [
      "next",
      "applied",
      "interview",
      "offer",
      "rejected",
      "skipped",
      "archived",
    ];
    for (const status of statuses) {
      const rendered = render(createElement(Applications, { locale: "en", status }));
      const expected = expectedMapping(status);
      await waitForJobsQuery(api, (params) => {
        const action = params.get("action");
        const archived = params.get("archived");
        return action === expected.action && archived === expected.archived;
      });
      // Action slices never quietly exclude archived rows; only /archived
      // selects the independent archive flag.
      if (status !== "archived") {
        expect(lastJobsCall(api).searchParams.has("archived")).toBe(false);
      }
      rendered.unmount();
    }

    // `/applied` includes archived rows and the locked action excludes others.
    const appliedView = render(
      createElement(ApplicationsHarness, {
        locale: "en",
        initialUrl: "/applications?tab=applied",
      }),
    );
    await waitForJobsQuery(api, (params) => params.get("action") === "applied");
    expect(await screen.findByText("Senior Engineer")).toBeInTheDocument();
    expect(screen.getByText("Staff Engineer")).toBeInTheDocument();
    expect(screen.queryByText("Open Decision")).not.toBeInTheDocument();

    // Private note: the full per-user JobState supplies the current note and
    // reason, a PUT replaces them, and the value survives a reload.
    const appliedRow = screen.getByTestId("application-row-job-1");
    await user.click(within(appliedRow).getByRole("button", { name: "Edit note" }));
    await waitFor(() =>
      expect(
        api.calls.some(
          (call) =>
            call.method === "GET" &&
            call.url.pathname === "/api/jobs/job-1/state",
        ),
      ).toBe(true),
    );
    const noteInput = within(appliedRow).getByLabelText("Private note");
    await waitFor(() => expect(noteInput).toBeEnabled());
    await user.type(noteInput, "Met at the synthetic meetup");
    await user.click(within(appliedRow).getByRole("button", { name: "Save note" }));
    await waitFor(() => {
      const put = api.calls.find(
        (call) =>
          call.method === "PUT" && call.url.pathname === "/api/jobs/job-1/note",
      );
      expect(put?.body?.note).toBe("Met at the synthetic meetup");
    });

    appliedView.unmount();
    const reloadedView = render(
      createElement(ApplicationsHarness, {
        locale: "en",
        initialUrl: "/applications?tab=applied",
      }),
    );
    await waitForJobsQuery(api, (params) => params.get("action") === "applied");
    const reloadedRow = screen.getByTestId("application-row-job-1");
    await user.click(within(reloadedRow).getByRole("button", { name: "Edit note" }));
    await waitFor(() =>
      expect(within(reloadedRow).getByLabelText("Private note")).toHaveValue(
        "Met at the synthetic meetup",
      ),
    );

    // A filter change survives the same view: search narrows the action slice
    // while the status stays locked.
    await user.type(screen.getByLabelText("Search applications"), "engineer");
    await user.click(screen.getByRole("button", { name: "Search" }));
    await waitForJobsQuery(
      api,
      (params) =>
        params.get("action") === "applied" && params.get("q") === "engineer",
    );

    // Named saved view: the agreed per-user backend boundary persists views
    // through SettingsStore, so a reload must read the saved name and query
    // back from GET /api/saved-views rather than local storage.
    await user.type(screen.getByLabelText("View name"), "Applied engineer");
    await user.click(screen.getByRole("button", { name: "Save view" }));
    await waitFor(() => {
      const post = api.calls.find(
        (call) => call.method === "POST" && call.url.pathname === "/api/saved-views",
      );
      expect(post?.body?.name).toBe("Applied engineer");
      expect(typeof post?.body?.query).toBe("string");
      const saved = new URLSearchParams(String(post?.body?.query));
      expect(saved.get("action")).toBe("applied");
      expect(saved.get("q")).toBe("engineer");
    });

    const savedRow = await screen.findByTestId("saved-view-view-1");
    expect(within(savedRow).getByText("Applied engineer")).toBeInTheDocument();

    reloadedView.unmount();
    render(
      createElement(ApplicationsHarness, {
        locale: "en",
        initialUrl: "/applications?tab=applied",
      }),
    );
    await waitForJobsQuery(api, (params) => params.get("action") === "applied");
    const persistedSavedRow = await screen.findByTestId("saved-view-view-1");
    expect(within(persistedSavedRow).getByText("Applied engineer")).toBeInTheDocument();

    const search = screen.getByLabelText("Search applications");
    await user.clear(search);
    await user.click(screen.getByRole("button", { name: "Search" }));
    await waitForJobsQuery(
      api,
      (params) =>
        params.get("action") === "applied" && (params.get("q") ?? "") === "",
    );

    await user.click(within(persistedSavedRow).getByRole("button", { name: "Apply" }));
    await waitForJobsQuery(
      api,
      (params) =>
        params.get("action") === "applied" && params.get("q") === "engineer",
    );

    await user.click(within(persistedSavedRow).getByRole("button", { name: "Delete" }));
    await waitFor(() =>
      expect(
        api.calls.some(
          (call) =>
            call.method === "DELETE" && call.url.pathname === "/api/saved-views/view-1",
        ),
      ).toBe(true),
    );
    await waitFor(() => expect(screen.queryByTestId("saved-view-view-1")).not.toBeInTheDocument());
  });

  it("test_static_alias_routes_enumerate_only_legal_paths", async () => {
    const localized = localizedAliasParams();
    expect(localized).toHaveLength(8);
    expect(new Set(localized.map((entry) => entry.lang))).toEqual(
      new Set(["ru", "he"]),
    );
    expect(
      localized.every((entry) =>
        ["applied", "skipped", "rejected", "archived"].includes(entry.status),
      ),
    ).toBe(true);
    for (const illegal of ["next", "interview", "offer"]) {
      expect(localized.some((entry) => entry.status === illegal)).toBe(false);
    }

    const englishAliases = [
      [EnglishAppliedPage, "applied"],
      [EnglishSkippedPage, "skipped"],
      [EnglishRejectedPage, "rejected"],
      [EnglishArchivedPage, "archived"],
    ] as const;
    for (const [Page] of englishAliases) {
      const element = Page();
      expect(element.type).toBe(Suspense);
      expect(element.props.fallback.type).toBe(ApplicationsLoading);
      expect(element.props.fallback.props).toMatchObject({ locale: "en" });
      expect(element.props.children.type).toBe(ApplicationsRoute);
      expect(element.props.children.props).toMatchObject({ locale: "en" });
    }

    const hebrewRejected = await LocalizedStatusPage({
      params: Promise.resolve({ lang: "he", status: "rejected" }),
    });
    expect(hebrewRejected.type).toBe(Suspense);
    expect(hebrewRejected.props.fallback.props).toMatchObject({ locale: "he" });
    expect(hebrewRejected.props.children.type).toBe(ApplicationsRoute);
    expect(hebrewRejected.props.children.props).toMatchObject({ locale: "he" });
  });

  it("test_same_query_submit_and_retry_are_not_stuck_loading", async () => {
    const user = userEvent.setup();
    const api = new FakeApplicationsApi([
      job("job-1", { title: "Engineer role", action: "applied" }),
    ]);
    vi.stubGlobal("fetch", api.fetch);

    render(
      createElement(ApplicationsHarness, {
        locale: "en",
        initialUrl: "/applications?tab=applied",
      }),
    );
    await waitForJobsQuery(api, (params) => params.get("action") === "applied");

    const search = screen.getByLabelText("Search applications");
    await user.type(search, "engineer");
    await user.click(screen.getByRole("button", { name: "Search" }));
    await waitForJobsQuery(
      api,
      (params) =>
        params.get("action") === "applied" && params.get("q") === "engineer",
    );
    const afterFirst = jobsCalls(api).length;

    // The same trimmed query must still trigger a fresh request and leave the
    // view ready instead of a permanent loading state.
    await user.click(screen.getByRole("button", { name: "Search" }));
    await waitFor(() => expect(jobsCalls(api).length).toBeGreaterThan(afterFirst));
    expect(await screen.findByText("Engineer role")).toBeInTheDocument();
    expect(screen.queryByTestId("applications-error")).not.toBeInTheDocument();

    // A failed same-query request must expose the retryable error state, and
    // Retry must refetch the same query.
    api.failNextList = true;
    await user.click(screen.getByRole("button", { name: "Search" }));
    await waitFor(() =>
      expect(screen.getByTestId("applications-error")).toBeInTheDocument(),
    );
    await user.click(screen.getByRole("button", { name: "Retry" }));
    await waitForJobsQuery(
      api,
      (params) =>
        params.get("action") === "applied" && params.get("q") === "engineer",
    );
    expect(await screen.findByText("Engineer role")).toBeInTheDocument();
  });

  it("test_note_load_failure_disables_draft_and_blocks_empty_put", async () => {
    const user = userEvent.setup();
    const api = new FakeApplicationsApi([
      job("job-1", { title: "Engineer role", action: "applied" }),
    ]);
    api.failStateIds.add("job-1");
    vi.stubGlobal("fetch", api.fetch);

    render(createElement(Applications, { locale: "en", status: "applied" }));
    await waitForJobsQuery(api, (params) => params.get("action") === "applied");

    const row = screen.getByTestId("application-row-job-1");
    await user.click(within(row).getByRole("button", { name: "Edit note" }));
    await waitFor(() =>
      expect(within(row).getByRole("alert")).toHaveTextContent(
        "The note could not be saved.",
      ),
    );
    const save = within(row).getByRole("button", { name: "Save note" });
    expect(save).toBeDisabled();
    expect(within(row).getByLabelText("Private note")).toBeDisabled();

    await user.click(save);
    expect(api.calls.some((call) => call.method === "PUT")).toBe(false);
  });

  it("test_stale_note_load_cannot_overwrite_current_row", async () => {
    const user = userEvent.setup();
    const api = new FakeApplicationsApi([
      job("job-1", { title: "First role", action: "applied" }),
      job("job-2", { title: "Second role", action: "applied" }),
    ]);
    const secondState = api.states.get("job-2");
    if (secondState) {
      secondState.note = "Second row note";
    }
    api.deferredStateIds.add("job-1");
    vi.stubGlobal("fetch", api.fetch);

    render(createElement(Applications, { locale: "en", status: "applied" }));
    await waitForJobsQuery(api, (params) => params.get("action") === "applied");

    const firstRow = screen.getByTestId("application-row-job-1");
    const secondRow = screen.getByTestId("application-row-job-2");
    await user.click(within(firstRow).getByRole("button", { name: "Edit note" }));
    await waitFor(() =>
      expect(
        api.calls.some(
          (call) =>
            call.method === "GET" &&
            call.url.pathname === "/api/jobs/job-1/state",
        ),
      ).toBe(true),
    );

    await user.click(within(secondRow).getByRole("button", { name: "Edit note" }));
    const secondNote = within(secondRow).getByLabelText("Private note");
    await waitFor(() => expect(secondNote).toHaveValue("Second row note"));
    await user.clear(secondNote);
    await user.type(secondNote, "Fresh second note");
    expect(within(firstRow).queryByLabelText("Private note")).not.toBeInTheDocument();

    // The first row's late response must not replace the current row's editor.
    api.resolveState("job-1", "Stale first note");
    await user.click(within(secondRow).getByRole("button", { name: "Save note" }));
    await waitFor(() => {
      const put = api.calls.find(
        (call) =>
          call.method === "PUT" && call.url.pathname === "/api/jobs/job-2/note",
      );
      expect(put?.body?.note).toBe("Fresh second note");
    });
    expect(
      api.calls.some(
        (call) =>
          call.method === "PUT" && call.url.pathname === "/api/jobs/job-1/note",
      ),
    ).toBe(false);
  });

  it("test_route_wrappers_use_localized_loading_and_404_invalid_status", async () => {
    const englishApplications = EnglishApplicationsPage();
    expect(englishApplications.type).toBe(Suspense);
    expect(englishApplications.props.fallback.type).toBe(ApplicationsLoading);
    expect(englishApplications.props.fallback.props).toMatchObject({
      locale: "en",
    });
    expect(englishApplications.props.children.props).toMatchObject({
      locale: "en",
    });

    const englishHistory = EnglishHistoryPage();
    expect(englishHistory.type).toBe(Suspense);
    expect(englishHistory.props.fallback.type).toBe(ApplicationsLoading);
    expect(englishHistory.props.children.props).toMatchObject({ locale: "en" });

    const russianApplications = await LocalizedApplicationsPage({
      params: Promise.resolve({ lang: "ru" }),
    });
    expect(russianApplications.type).toBe(Suspense);
    expect(russianApplications.props.fallback.props).toMatchObject({
      locale: "ru",
    });
    expect(russianApplications.props.children.props).toMatchObject({
      locale: "ru",
    });

    const hebrewHistory = await LocalizedHistoryPage({
      params: Promise.resolve({ lang: "he" }),
    });
    expect(hebrewHistory.type).toBe(Suspense);
    expect(hebrewHistory.props.fallback.props).toMatchObject({ locale: "he" });
    expect(hebrewHistory.props.children.props).toMatchObject({ locale: "he" });

    const loading = render(
      createElement(ApplicationsLoading, { locale: "ru" }),
    );
    expect(
      screen.getByRole("heading", { name: "Отклики" }),
    ).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent("Загружаем отклики");
    loading.unmount();

    await expect(
      LocalizedStatusPage({
        params: Promise.resolve({ lang: "ru", status: "next" }),
      }),
    ).rejects.toThrow("NEXT_NOT_FOUND");
  });

  it("test_saved_view_apply_from_other_tab_preserves_full_query", async () => {
    const user = userEvent.setup();
    const api = new FakeApplicationsApi([
      job("job-1", { title: "Applied role", action: "applied" }),
      job("job-2", { title: "Staff interview role", action: "interview" }),
    ]);
    api.views.push({
      id: "view-1",
      name: "Interview view",
      query:
        "action=interview&q=staff&sort=posted&page=2&page_size=10&direction=desc",
    });
    vi.stubGlobal("fetch", api.fetch);
    const pushed: string[] = [];

    render(
      createElement(ApplicationsHarness, {
        locale: "en",
        initialUrl: "/applications?tab=applied&q=engineer",
        onPush: (href: string) => pushed.push(href),
      }),
    );
    await waitForJobsQuery(
      api,
      (params) =>
        params.get("action") === "applied" && params.get("q") === "engineer",
    );

    const savedRow = await screen.findByTestId("saved-view-view-1");
    await user.click(within(savedRow).getByRole("button", { name: "Apply" }));

    await waitFor(() => {
      const params = lastJobsCall(api).searchParams;
      expect(params.get("action")).toBe("interview");
      expect(params.get("q")).toBe("staff");
      expect(params.get("sort")).toBe("posted");
      expect(params.get("page")).toBe("2");
      expect(params.get("page_size")).toBe("10");
    });
    expect(pushed).toHaveLength(1);
    const href = new URL(pushed[0], "http://localhost");
    expect(href.pathname).toBe("/applications");
    expect(href.searchParams.get("tab")).toBe("interview");
    expect(href.searchParams.get("action")).toBeNull();
    expect(href.searchParams.get("archived")).toBeNull();
    expect(href.searchParams.get("q")).toBe("staff");
    expect(href.searchParams.get("sort")).toBe("posted");
    expect(href.searchParams.get("page")).toBe("2");
    expect(href.searchParams.get("page_size")).toBe("10");
    expect(href.searchParams.get("direction")).toBe("desc");
    expect(await screen.findByText("Staff interview role")).toBeInTheDocument();
  });

  it("test_url_query_drives_reload_and_back_forward", async () => {
    const api = new FakeApplicationsApi([
      job("job-1", { title: "Engineer role", action: "applied" }),
      job("job-2", { title: "Staff role", action: "applied" }),
    ]);
    vi.stubGlobal("fetch", api.fetch);

    const reloaded = render(
      createElement(ApplicationsHarness, {
        locale: "en",
        initialUrl: "/applications?tab=applied&q=engineer&sort=posted&page_size=5",
      }),
    );
    await waitForJobsQuery(
      api,
      (params) =>
        params.get("action") === "applied" &&
        params.get("q") === "engineer" &&
        params.get("sort") === "posted" &&
        params.get("page_size") === "5",
    );
    expect(screen.getByLabelText("Search applications")).toHaveValue("engineer");
    reloaded.unmount();

    const historyView = render(
      createElement(Applications, {
        locale: "en",
        status: "applied",
        query: "tab=applied&q=engineer",
      }),
    );
    await waitForJobsQuery(
      api,
      (params) => params.get("q") === "engineer",
    );
    expect(screen.getByLabelText("Search applications")).toHaveValue("engineer");

    historyView.rerender(
      createElement(Applications, {
        locale: "en",
        status: "applied",
        query: "tab=applied&q=staff&sort=posted",
      }),
    );
    await waitForJobsQuery(
      api,
      (params) => params.get("q") === "staff" && params.get("sort") === "posted",
    );
    expect(screen.getByLabelText("Search applications")).toHaveValue("staff");
  });

  it("test_saved_view_query_is_canonical_job_filter_only", async () => {
    const user = userEvent.setup();
    const api = new FakeApplicationsApi([
      job("job-1", { title: "Engineer role", action: "applied" }),
    ]);
    vi.stubGlobal("fetch", api.fetch);

    render(
      createElement(ApplicationsHarness, {
        locale: "en",
        initialUrl:
          "/history?status=applied&q=engineer&utm_source=newsletter&tab=ghost",
      }),
    );
    await waitForJobsQuery(
      api,
      (params) =>
        params.get("action") === "applied" && params.get("q") === "engineer",
    );

    await user.type(screen.getByLabelText("View name"), "Canonical view");
    await user.click(screen.getByRole("button", { name: "Save view" }));

    await waitFor(() => {
      const post = api.calls.find(
        (call) => call.method === "POST" && call.url.pathname === "/api/saved-views",
      );
      expect(post?.body?.name).toBe("Canonical view");
      expect(post?.body?.query).toBe("q=engineer&action=applied");
    });
    const post = api.calls.find(
      (call) => call.method === "POST" && call.url.pathname === "/api/saved-views",
    );
    const saved = new URLSearchParams(String(post?.body?.query));
    for (const forbidden of ["status", "tab", "utm_source"]) {
      expect(saved.has(forbidden)).toBe(false);
    }
    expect(saved.get("q")).toBe("engineer");
    expect(saved.get("action")).toBe("applied");
  });

  it("test_note_put_failure_keeps_draft_and_retry_succeeds", async () => {
    const user = userEvent.setup();
    const api = new FakeApplicationsApi([
      job("job-1", { title: "Engineer role", action: "applied" }),
    ]);
    vi.stubGlobal("fetch", api.fetch);

    render(createElement(Applications, { locale: "en", status: "applied" }));
    await waitForJobsQuery(api, (params) => params.get("action") === "applied");

    const row = screen.getByTestId("application-row-job-1");
    await user.click(within(row).getByRole("button", { name: "Edit note" }));
    const note = within(row).getByLabelText("Private note");
    await waitFor(() => expect(note).toBeEnabled());
    await user.type(note, "Draft survives");

    api.failNextNotePut = true;
    await user.click(within(row).getByRole("button", { name: "Save note" }));
    await waitFor(() =>
      expect(within(row).getByRole("alert")).toHaveTextContent(
        "The note could not be saved.",
      ),
    );
    expect(note).toBeEnabled();
    expect(note).toHaveValue("Draft survives");
    const save = within(row).getByRole("button", { name: "Save note" });
    expect(save).toBeEnabled();

    await user.type(note, " retry");
    const before = api.calls.filter((call) => call.method === "PUT").length;
    await user.click(save);
    await waitFor(() =>
      expect(api.calls.filter((call) => call.method === "PUT").length).toBe(
        before + 1,
      ),
    );
    const puts = api.calls.filter((call) => call.method === "PUT");
    expect(puts.at(-1)?.body?.note).toBe("Draft survives retry");
  });
});
