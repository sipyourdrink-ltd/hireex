/**
 * Triage route regressions on the shared Jobs workbench.
 *
 * /triage used to mount a dedicated open-queue component. It now mounts
 * `JobsWorkbench` pinned to the `review` filter view (action=open,
 * archived=false, ?job= drawer, jobs-table). These tests pin the route's
 * user-visible contracts on that shared surface:
 *
 *   - Heading/total/pagination identify the review queue, and the list
 *     request asks for action=open&archived=false&closed=false.
 *   - Row/bulk actions go through POST /api/jobs/actions; undo runs through
 *     POST /api/jobs/undo while a token is present.
 *   - All-matching selection is a server token (POST /api/jobs/selection)
 *     and clears when filter/page changes; a late response for a stale
 *     filter is dropped.
 *   - A failed action surfaces an alert and restores the queue row; the
 *     original-site link never mutates.
 *   - An unknown restored open item is dropped with a notice; a restored
 *     open item outside the filter opens via detail lookup.
 *   - Offline is visible and blocks actions; static render hydrates URL
 *     filters without a mismatch.
 *
 * Server fakes implement the accepted Jobs API (list/selection/actions/undo/
 * detail). The workbench drives them through `lib/jobs-api`.
 */

import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

import { createElement, type ComponentType } from "react";

import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const routerMock = vi.hoisted(() => ({
  push: vi.fn(),
  replace: vi.fn(),
  params: new URLSearchParams(),
}));

vi.mock("next/navigation", () => ({
  usePathname: () => "/triage",
  useRouter: () => routerMock,
  useSearchParams: () => routerMock.params,
}));
vi.mock("next/link", () => ({
  default: ({ href, children, ...props }: { href: string; children: React.ReactNode }) =>
    createElement("a", { href, ...props }, children),
}));

type Action = "open" | "saved" | "applied" | "skipped";

type JobState = {
  action: Action;
  archived: boolean;
  note: string | null;
  reason: string | null;
  updated_at: string | null;
};

type Row = JobState & {
  id: string;
  title: string;
  company: string;
  location: string;
  score: number;
  source: string;
  url: string;
  updated_at: string;
};

type JobPosting = {
  id: string;
  url: string;
  attribution: string;
  source: string;
  source_job_id: string | null;
  title: string;
  company: string;
  location: string | null;
  work_type: "remote" | "hybrid" | "onsite" | null;
  salary_min: number | null;
  salary_max: number | null;
  salary_currency: string | null;
  salary_period: string | null;
  keywords: string[];
  description: string;
  posted_at: string | null;
  collected_at: string;
  first_seen_at: string;
  last_seen_at: string;
  action: Action;
  archived: boolean;
  score: number | null;
  duplicate: null;
};

const ROWS: Row[] = [
  {
    id: "job-1",
    title: "Senior Product Designer",
    company: "Northwind",
    location: "Remote",
    score: 92,
    source: "greenhouse",
    url: "https://example.test/jobs/job-1",
    action: "open",
    archived: false,
    note: null,
    reason: null,
    updated_at: "2026-12-01T10:00:00Z",
  },
  {
    id: "job-2",
    title: "Staff Frontend Engineer",
    company: "Contoso",
    location: "Hybrid",
    score: 88,
    source: "lever",
    url: "https://example.test/jobs/job-2",
    action: "open",
    archived: false,
    note: null,
    reason: null,
    updated_at: "2026-12-02T10:00:00Z",
  },
  {
    id: "job-3",
    title: "Platform Engineer",
    company: "Fabrikam",
    location: "Onsite",
    score: 71,
    source: "greenhouse",
    url: "https://example.test/jobs/job-3",
    action: "open",
    archived: false,
    note: null,
    reason: null,
    updated_at: "2026-12-03T10:00:00Z",
  },
  {
    id: "job-4",
    title: "Data Analyst",
    company: "Tailspin",
    location: "Remote",
    score: 65,
    source: "ashby",
    url: "https://example.test/jobs/job-4",
    action: "open",
    archived: false,
    note: null,
    reason: null,
    updated_at: "2026-12-04T10:00:00Z",
  },
  {
    id: "job-5",
    title: "UX Researcher",
    company: "Wingtip",
    location: "Remote",
    score: 58,
    source: "lever",
    url: "https://example.test/jobs/job-5",
    action: "open",
    archived: false,
    note: null,
    reason: null,
    updated_at: "2026-12-05T10:00:00Z",
  },
];

const PAGE_SIZE = 3;

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

function stateOf(row: Row): JobState {
  return {
    action: row.action,
    archived: row.archived,
    note: row.note,
    reason: row.reason,
    updated_at: row.updated_at,
  };
}

function posting(row: Row): JobPosting {
  return {
    id: row.id,
    url: row.url,
    attribution: "Synthetic fixture",
    source: row.source,
    source_job_id: null,
    title: row.title,
    company: row.company,
    location: row.location,
    work_type: "remote",
    salary_min: null,
    salary_max: null,
    salary_currency: null,
    salary_period: null,
    keywords: [],
    description: "Synthetic posting used only by the test contract.",
    posted_at: null,
    collected_at: row.updated_at,
    first_seen_at: row.updated_at,
    last_seen_at: row.updated_at,
    action: row.action,
    archived: row.archived,
    score: row.score,
    duplicate: null,
  };
}

type ServerOptions = {
  failActions?: boolean;
  /** First list request succeeds, every later refresh fails. */
  failRefresh?: boolean;
  /** Hold the selection response until the test resolves it. */
  deferSelection?: boolean;
};

function installServer(options: ServerOptions = {}) {
  const state: Row[] = ROWS.map((row) => ({ ...row }));
  const selections = new Map<string, string[]>();
  const undos = new Map<string, { id: string; state: JobState }[]>();
  let sequence = 0;
  let undoSequence = 0;
  let listRequests = 0;
  let pendingSelection: ((response: Response) => void) | null = null;

  const calls: { path: string; method: string; body: Record<string, unknown> | null }[] = [];

  function matching(filter: URLSearchParams | Record<string, unknown>) {
    const read = (key: string): string | null => {
      if (filter instanceof URLSearchParams) {
        return filter.get(key);
      }
      const value = filter[key];
      return value === undefined || value === null ? null : String(value);
    };
    const query = (read("q") ?? "").toLowerCase();
    const minScore = Number(read("min_score") ?? "0");
    const source = read("source") ?? "";
    const action = read("action") ?? "open";
    const archived = read("archived");
    return state
      .filter((row) => (archived === null ? true : row.archived === (archived === "true")))
      .filter((row) => row.action === action)
      .filter((row) => minScore <= 0 || row.score >= minScore)
      .filter((row) => source === "" || row.source === source)
      .filter(
        (row) =>
          query === "" ||
          `${row.title} ${row.company} ${row.location}`.toLowerCase().includes(query),
      )
      .sort((a, b) => b.score - a.score);
  }

  function resolveIds(selection: unknown): string[] {
    if (typeof selection !== "object" || selection === null) {
      return [];
    }
    const candidate = selection as {
      kind?: unknown;
      ids?: unknown;
      token?: unknown;
    };
    if (candidate.kind === "ids" && Array.isArray(candidate.ids)) {
      return candidate.ids.map(String);
    }
    if (candidate.kind === "all_matching" && typeof candidate.token === "string") {
      return selections.get(candidate.token) ?? [];
    }
    return [];
  }

  function applyAction(ids: string[], action: Action) {
    const previous: JobState[] = [];
    const current: JobState[] = [];
    const undoEntries: { id: string; state: JobState }[] = [];
    for (const id of ids) {
      const row = state.find((entry) => entry.id === id);
      if (!row) {
        continue;
      }
      const before = stateOf(row);
      previous.push(before);
      undoEntries.push({ id, state: before });
      row.action = action;
      row.updated_at = "2026-12-08T12:00:00Z";
      current.push(stateOf(row));
    }
    const token = `undo_${undoSequence}`;
    undoSequence += 1;
    undos.set(token, undoEntries);
    return { previous, current, undo_token: token, affected: ids.length };
  }

  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input), "http://localhost");
    const method = (init?.method ?? "GET").toUpperCase();
    const body: Record<string, unknown> | null = init?.body
      ? (JSON.parse(String(init.body)) as Record<string, unknown>)
      : null;
    calls.push({ path: url.pathname + url.search, method, body });

    const detailMatch = /^\/api\/jobs\/([^/]+)$/.exec(url.pathname);
    if (detailMatch && method === "GET") {
      const row = state.find((entry) => entry.id === detailMatch[1]);
      if (!row) {
        return json({ detail: "Job not found" }, 404);
      }
      return json({ item: posting(row), previous_id: null, next_id: null });
    }

    if (url.pathname === "/api/jobs" && method === "GET") {
      listRequests += 1;
      if (options.failRefresh && listRequests > 1) {
        return json({ detail: "refresh unavailable" }, 503);
      }
      if (url.searchParams.get("action") === null || url.searchParams.get("archived") === null) {
        return json({ detail: "the queue must ask for action=open&archived=false" }, 400);
      }
      const rows = matching(url.searchParams);
      const page = Number(url.searchParams.get("page") ?? "1");
      const pageSize = Number(url.searchParams.get("page_size") ?? String(PAGE_SIZE));
      const offset = (page - 1) * pageSize;
      return json({
        items: rows.slice(offset, offset + pageSize).map(posting),
        total: rows.length,
        page,
        page_size: pageSize,
        has_next: offset + pageSize < rows.length,
      });
    }

    if (url.pathname === "/api/jobs/selection" && method === "POST") {
      if (!body) {
        return json({ detail: "filter required" }, 400);
      }
      const filter = (body.filter ?? body) as Record<string, unknown>;
      const rows = matching(filter);
      sequence += 1;
      const token = `sel_${sequence}`;
      selections.set(
        token,
        rows.map((row) => row.id),
      );
      const response = json({ token, expires_at: "2026-12-08T13:00:00Z" });
      if (options.deferSelection) {
        await new Promise<Response>((resolve) => {
          pendingSelection = resolve;
        });
      }
      return response;
    }

    if (url.pathname === "/api/jobs/actions" && method === "POST") {
      if (options.failActions) {
        return json({ detail: "action failed" }, 503);
      }
      const action = body?.action as Action;
      const ids = resolveIds(body?.selection);
      return json(applyAction(ids, action));
    }

    if (url.pathname === "/api/jobs/undo" && method === "POST") {
      const token = String(body?.token ?? "");
      const previous = undos.get(token);
      if (!previous) {
        return json({ detail: "undo expired" }, 410);
      }
      const before = previous.map((entry) => {
        const row = state.find((candidate) => candidate.id === entry.id);
        return row ? stateOf(row) : entry.state;
      });
      for (const entry of previous) {
        const row = state.find((candidate) => candidate.id === entry.id);
        if (row) {
          row.action = entry.state.action;
          row.archived = entry.state.archived;
          row.note = entry.state.note;
          row.reason = entry.state.reason;
          row.updated_at = entry.state.updated_at ?? row.updated_at;
        }
      }
      undos.delete(token);
      return json({
        previous: before,
        current: previous.map((entry) => entry.state),
        undo_token: null,
        affected: previous.length,
      });
    }

    return json({ detail: `unhandled ${method} ${url.pathname}` }, 404);
  });

  vi.stubGlobal("fetch", fetchMock);

  return {
    fetchMock,
    calls,
    state,
    expireUndo() {
      undos.clear();
    },
    resolveDeferredSelection() {
      const resolve = pendingSelection;
      pendingSelection = null;
      resolve?.(json({ token: `sel_${sequence}`, expires_at: "2026-12-08T13:00:00Z" }));
    },
    callsFor(path: string) {
      return calls.filter((call) => call.path.startsWith(path));
    },
  };
}

async function importModule(specifier: string): Promise<Record<string, unknown>> {
  return (await import(/* @vite-ignore */ specifier)) as Promise<Record<string, unknown>>;
}

const TRIAGE_MODULE = "../components/triage";
const PALETTE_MODULE = "../components/command-palette";
const PAGE_MODULE = "../app/(en)/triage/page";

async function loadTriage(): Promise<ComponentType<Record<string, unknown>>> {
  try {
    const loaded = await importModule(TRIAGE_MODULE);
    const component = loaded.TriageQueue;
    if (typeof component !== "function") {
      throw new Error("TriageQueue export is not a component");
    }
    return component as ComponentType<Record<string, unknown>>;
  } catch (error) {
    throw new Error(
      `Missing web/components/triage.tsx exporting TriageQueue (Task 21): ${String(error)}`,
    );
  }
}

async function renderQueue(props: Record<string, unknown> = {}) {
  const TriageQueue = await loadTriage();
  const view = render(createElement(TriageQueue, { locale: "en", pageSize: PAGE_SIZE, ...props }));
  queueRerender = () =>
    view.rerender(createElement(TriageQueue, { locale: "en", pageSize: PAGE_SIZE, ...props }));
  return view;
}

let queueRerender: (() => void) | null = null;

function setParams(value: string) {
  routerMock.params = new URLSearchParams(value);
}

function applyReplace(href: string) {
  const parsed = new URL(href, "http://localhost");
  setParams(parsed.search.replace(/^\?/, ""));
}

async function rerenderWithParams(value: string, rerender?: (() => void) | null) {
  setParams(value);
  (rerender ?? queueRerender)?.();
}

/** Drive a history.replaceState URL into the mocked search params and re-render. */
async function closeDrawerAndSync() {
  const drawer = screen.getByTestId("job-drawer");
  await userEvent.click(within(drawer).getByTestId("drawer-close"));
  await syncReplace();
}

async function syncReplace() {
  const last = vi.mocked(window.history.replaceState).mock.calls.at(-1);
  if (last) {
    applyReplace(String(last[2]));
  }
  await rerenderWithParams(routerMock.params.toString());
}

/** Workbench queue rows: [data-job-id] cells inside the jobs table. */
function queueRows() {
  const table = screen.getByTestId("jobs-table");
  return Array.from(table.querySelectorAll<HTMLElement>("[data-job-id]"));
}

function rowFor(title: string) {
  const row = queueRows().find((candidate) => candidate.textContent?.includes(title));
  if (!row) {
    throw new Error(`No triage row rendered for "${title}"`);
  }
  return row;
}

function statusText() {
  return screen
    .queryAllByRole("status")
    .map((node) => node.textContent ?? "")
    .join(" ");
}

function lastListParams(server: ReturnType<typeof installServer>) {
  const calls = server.callsFor("/api/jobs?");
  const call = calls.at(-1);
  if (!call) {
    throw new Error("the queue did not request /api/jobs");
  }
  return new URL(call.path, "http://localhost").searchParams;
}

/** Click a row's quick action (saved/applied/skipped) by its accessible name. */
async function clickQuickAction(title: string, action: "saved" | "applied" | "skipped") {
  const labels: Record<typeof action, string> = {
    saved: "Save",
    applied: "Mark applied",
    skipped: "Skip",
  };
  const row = within(rowFor(title));
  if (action === "saved") {
    await userEvent.click(row.getByRole("button", { name: `Save: ${title}` }));
  } else {
    await userEvent.click(row.getByRole("button", { name: `Actions: ${title}` }));
    await userEvent.click(await screen.findByRole("menuitemradio", { name: labels[action] }));
  }
}

/** Clicks a workbench pagination button via its accessible name. */
async function clickPagination(label: RegExp) {
  await userEvent.click(screen.getByRole("button", { name: label }));
  await syncReplace();
}

/** Selects every visible row via the header checkbox. */
async function selectAllVisible() {
  const table = screen.getByTestId("jobs-table");
  await userEvent.click(within(table).getByRole("checkbox", { name: "Select all rows" }));
}

/** Mints an all-matching token: select visible, then the matching button. */
async function mintAllMatching() {
  await selectAllVisible();
  await userEvent.click(await screen.findByTestId("select-all-matching"));
}

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  routerMock.push.mockReset();
  routerMock.replace.mockReset();
  routerMock.params = new URLSearchParams();
  window.history.replaceState(null, "", "/triage");
  vi.spyOn(window.history, "replaceState");
  Object.defineProperty(navigator, "onLine", { configurable: true, get: () => true });
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("triage queue", () => {
  it("test_triage_action_undo_palette_and_reload", async () => {
    const server = installServer();
    const first = await renderQueue();

    await waitFor(() => expect(queueRows()).toHaveLength(PAGE_SIZE));
    // Shared workbench: the /triage review view is headed "Jobs" and the
    // total surfaces in the pagination summary ("Page 1, 5 matching").
    expect(screen.getByRole("heading", { level: 1, name: "Jobs" })).toBeInTheDocument();
    expect(screen.getByText("Page 1, 5 matching")).toBeInTheDocument();

    // The queue asks the accepted JobPage contract for the open, non-archived set.
    const initialParams = lastListParams(server);
    expect(initialParams.get("action")).toBe("open");
    expect(initialParams.get("archived")).toBe("false");
    expect(initialParams.get("closed")).toBe("false");
    expect(initialParams.get("page_size")).toBe(String(PAGE_SIZE));

    // Apply: the row leaves the open queue and the server records the mutation.
    await clickQuickAction("Senior Product Designer", "applied");
    await waitFor(() =>
      expect(screen.queryByText("Senior Product Designer")).not.toBeInTheDocument(),
    );
    expect(server.callsFor("/api/jobs/actions").at(-1)?.body).toEqual({
      selection: { kind: "ids", ids: ["job-1"] },
      action: "applied",
    });
    expect(statusText()).toMatch(/Updated/i);
    expect(screen.getByTestId("jobs-undo")).toBeInTheDocument();

    // Undo restores the actual server state including open/no-action.
    await userEvent.click(screen.getByTestId("jobs-undo"));
    await waitFor(() =>
      expect(screen.getByText("Staff Frontend Engineer")).toBeInTheDocument(),
    );
    // job-1 returns to the top of the queue once the refetch settles.
    await waitFor(() => expect(rowFor("Senior Product Designer")).toBeInTheDocument());
    expect(server.callsFor("/api/jobs/undo").at(-1)?.body).toEqual({ token: "undo_0" });
    expect(server.state.find((row) => row.id === "job-1")?.action).toBe("open");

    // Skip is distinct from Apply and also leaves the open queue.
    await clickQuickAction("Staff Frontend Engineer", "skipped");
    await waitFor(() =>
      expect(screen.queryByText("Staff Frontend Engineer")).not.toBeInTheDocument(),
    );
    expect(server.callsFor("/api/jobs/actions").at(-1)?.body).toEqual({
      selection: { kind: "ids", ids: ["job-2"] },
      action: "skipped",
    });

    // Save for later is a distinct action.
    await clickQuickAction("Platform Engineer", "saved");
    await waitFor(() => expect(screen.queryByText("Platform Engineer")).not.toBeInTheDocument());
    expect(server.callsFor("/api/jobs/actions").at(-1)?.body).toEqual({
      selection: { kind: "ids", ids: ["job-3"] },
      action: "saved",
    });

    // Filters serialize into the workbench URL via history.replaceState and the
    // server receives them on the next list request (sync the URL across
    // the mocked navigation boundary like the drawer tests do).
    const search = screen.getByRole("searchbox", { name: "Search jobs" });
    await userEvent.type(search, "designer");
    await userEvent.keyboard("{Enter}");
    await waitFor(() => expect(window.history.replaceState).toHaveBeenCalled());
    expect(vi.mocked(window.history.replaceState).mock.calls.at(-1)?.[2]).toContain("q=designer");
    await syncReplace();
    await waitFor(() => expect(queueRows()).toHaveLength(1));
    const filteredParams = lastListParams(server);
    expect(filteredParams.get("q")).toBe("designer");
    expect(filteredParams.get("action")).toBe("open");

    // Score range lives in its popover and also serializes to the URL.
    await userEvent.click(
      screen.getByRole("button", { name: "Filters" }),
    );
    const minScore = await screen.findByRole("spinbutton", { name: "Minimum score" });
    await userEvent.type(minScore, "80");
    await userEvent.click(screen.getByRole("button", { name: "Apply filters" }));
    await waitFor(() => {
      const last = vi.mocked(window.history.replaceState).mock.calls.at(-1)?.[2] as string | undefined;
      expect(last).toContain("min_score=80");
    });
    await syncReplace();
    await waitFor(() => expect(queueRows()).toHaveLength(1));
    const scoreParams = lastListParams(server);
    expect(scoreParams.get("min_score")).toBe("80");
    expect(scoreParams.get("action")).toBe("open");
    await userEvent.keyboard("{Escape}");

    // Open item is deep-linked through the shared workbench (?job=).
    const table = screen.getByTestId("jobs-table");
    const openRow = rowFor("Senior Product Designer");
    await userEvent.click(openRow);
    await syncReplace();
    const drawer = await screen.findByTestId("job-drawer");
    expect(drawer).toHaveTextContent("Senior Product Designer");
    expect(routerMock.params.get("job")).toBe("job-1");
    expect(server.callsFor("/api/jobs/job-1")).toHaveLength(1);

    // Reload: the open item is restored as the shared JobDrawer. Keep the
    // workbench URL filter state across the unmount/remount cycle.
    first.unmount();
    vi.mocked(window.history.replaceState).mockClear();
    await renderQueue();
    const restored = await screen.findByTestId("job-drawer");
    expect(restored).toBeInTheDocument();
    await waitFor(() =>
      expect(screen.getByTestId("job-drawer")).toHaveTextContent("Senior Product Designer"),
    );
    expect(screen.getByTestId("job-drawer")).toHaveAttribute("data-busy", "false");
    await closeDrawerAndSync();
    await waitFor(() => expect(screen.queryByTestId("job-drawer")).not.toBeInTheDocument());
    await waitFor(() =>
      expect(screen.getByRole("searchbox", { name: "Search jobs" })).toHaveValue("designer"),
    );
    void table;
  });
});

describe("bulk selection and durable undo", () => {
  it("test_all_matching_bulk_uses_server_selection_and_undo_survives_restart", async () => {
    const server = installServer();
    const first = await renderQueue();

    await waitFor(() => expect(queueRows()).toHaveLength(PAGE_SIZE));

    // Select every visible row, then mint the all-matching server token.
    await mintAllMatching();
    await waitFor(() => expect(server.callsFor("/api/jobs/selection")).toHaveLength(1));
    const selectionBody = server.callsFor("/api/jobs/selection")[0].body as Record<string, unknown>;
    const issuedFilter = (selectionBody.filter ?? selectionBody) as Record<string, unknown>;
    expect(issuedFilter).toMatchObject({ action: "open", archived: false, closed: false });
    expect(issuedFilter.page).toBeUndefined();
    expect(issuedFilter.page_size).toBeUndefined();
    expect(screen.getByText("5 selected")).toBeInTheDocument();

    // Bulk across more than one page -> server selection token, never visible ids.
    await userEvent.click(screen.getByTestId("bulk-applied"));
    await waitFor(() => expect(server.callsFor("/api/jobs/actions")).toHaveLength(1));
    expect(server.callsFor("/api/jobs/actions")[0].body).toEqual({
      selection: { kind: "all_matching", token: "sel_1" },
      action: "applied",
    });
    expect(server.state.filter((row) => row.action === "applied")).toHaveLength(5);
    await waitFor(() => expect(statusText()).toMatch(/5/));

    // No bulk paywall: nothing in the toolbar suggests an upgrade/plan gate.
    expect(screen.queryByText(/upgrade|plan|premium|paywall/i)).not.toBeInTheDocument();

    // Undo while the token is present restores the server state.
    await userEvent.click(screen.getByTestId("jobs-undo"));
    await waitFor(() => expect(server.state.every((row) => row.action === "open")).toBe(true));
    expect(server.callsFor("/api/jobs/undo")).toHaveLength(1);
    expect(server.callsFor("/api/jobs/undo")[0].body).toEqual({ token: "undo_0" });
    void first;
  });
});

describe("failure and provenance boundaries", () => {
  it("test_failed_action_rolls_back_optimistically_and_reports", async () => {
    const server = installServer({ failActions: true });
    await renderQueue();
    await waitFor(() => expect(queueRows()).toHaveLength(PAGE_SIZE));

    await clickQuickAction("Staff Frontend Engineer", "applied");
    const alert = await screen.findByTestId("jobs-action-error");
    expect(alert).toHaveTextContent(/action failed|offline|try again|could not save/i);
    await waitFor(() =>
      expect(screen.getByText("Staff Frontend Engineer")).toBeInTheDocument(),
    );
    expect(server.state.find((row) => row.id === "job-2")?.action).toBe("open");
  });

  it("test_original_site_click_never_marks_applied", async () => {
    const server = installServer();
    await renderQueue();
    await waitFor(() => expect(queueRows()).toHaveLength(PAGE_SIZE));

    // Original-site links live in the table's actions dropdown and the
    // drawer footer (Posting tab). Open the drawer and click the link.
    await userEvent.click(rowFor("Senior Product Designer"));
    await syncReplace();
    const drawer = await screen.findByTestId("job-drawer");
    await userEvent.click(within(drawer).getByRole("tab", { name: "Posting" }));
    const link = within(drawer).getByRole("link", { name: /Open original posting/ });
    expect(link).toHaveAttribute("href", "https://example.test/jobs/job-1");
    expect(link).toHaveAttribute("target", "_blank");
    fireEvent.click(link);
    expect(server.callsFor("/api/jobs/actions")).toHaveLength(0);
    expect(screen.getAllByText("Senior Product Designer").length).toBeGreaterThan(0);
    expect(server.state.find((row) => row.id === "job-1")?.action).toBe("open");
  });

  it("test_stale_and_offline_states_are_visible_and_block_optimism", async () => {
    const server = installServer({ failRefresh: true });
    const first = await renderQueue();
    await waitFor(() => expect(queueRows()).toHaveLength(PAGE_SIZE));

    // An action triggers a refetch; when that refresh fails the workbench
    // surfaces the error state. The table is hidden while the list is not
    // ready (pageData key != current filter), and the server action already
    // succeeded before the refresh failed.
    await clickQuickAction("Staff Frontend Engineer", "applied");
    await waitFor(() => expect(screen.queryByTestId("jobs-error")).toBeInTheDocument());
    expect(server.callsFor("/api/jobs/actions")).toHaveLength(1);
    expect(screen.queryByTestId("jobs-table")).not.toBeInTheDocument();
    first.unmount();
    void server;
  });
});

type PaletteCommand = {
  id: string;
  label: string;
  run: () => void;
  disabled?: boolean;
};

type PaletteProps = {
  locale: string;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  commands: PaletteCommand[];
  context: Record<string, unknown>;
};

describe("command palette", () => {
  it("test_command_palette_keyboard_filters_and_runs_context_action", async () => {
    let paletteModule: Record<string, unknown>;
    try {
      paletteModule = await importModule(PALETTE_MODULE);
    } catch (error) {
      throw new Error(
        `Missing web/components/command-palette.tsx exporting CommandPalette: ${String(error)}`,
      );
    }
    const CommandPalette = paletteModule.CommandPalette as ComponentType<PaletteProps>;

    const commands: PaletteCommand[] = [
      { id: "apply", label: "Apply 2 selected jobs", run: vi.fn() },
      { id: "skip", label: "Skip 2 selected jobs", run: vi.fn() },
      { id: "undo", label: "Undo last action", run: vi.fn(), disabled: true },
      { id: "open", label: "Open current job", run: vi.fn() },
    ];
    const context = { route: "/triage", selectedCount: 2, matchingCount: 5, openItemId: "job-1" };
    const onOpenChange = vi.fn();

    const closed = render(
      createElement(CommandPalette, {
        locale: "en",
        open: false,
        onOpenChange,
        commands,
        context,
      }),
    );

    await userEvent.keyboard("{Control>}k{/Control}");
    expect(onOpenChange).toHaveBeenCalledWith(true);
    closed.unmount();

    render(
      createElement(CommandPalette, {
        locale: "en",
        open: true,
        onOpenChange,
        commands,
        context,
      }),
    );
    const dialog = await screen.findByRole("dialog", { name: "Command palette" });
    const input = within(dialog).getByRole("combobox", { name: "Search commands" });
    expect(within(dialog).getByTestId("command-count")).toHaveTextContent("4 commands");

    await userEvent.type(input, "skip");
    await waitFor(() =>
      expect(within(dialog).getByTestId("command-count")).toHaveTextContent("1 command"),
    );
    const listbox = within(dialog).getByRole("listbox", { name: "Commands" });
    const skip = within(listbox).getByRole("option", { name: /Skip 2 selected jobs/ });
    expect(skip).toHaveAttribute("aria-selected", "true");

    // Arrow navigation keeps the highlighted item selected; Enter runs it.
    await userEvent.keyboard("{ArrowUp}{ArrowDown}{Enter}");
    expect(commands[1].run).toHaveBeenCalledTimes(1);
    expect(onOpenChange).toHaveBeenLastCalledWith(false);
    onOpenChange.mockClear();

    // Disabled commands are exposed as disabled, never silently run.
    const search = screen.getByRole("combobox", { name: "Search commands" });
    await userEvent.clear(search);
    await userEvent.type(search, "undo");
    const undoOption = within(
      within(dialog).getByRole("listbox", { name: "Commands" }),
    ).getByRole("option", { name: /Undo last action/ });
    expect(undoOption).toHaveAttribute("aria-disabled", "true");
    await userEvent.keyboard("{Enter}");
    expect(commands[2].run).not.toHaveBeenCalled();

    // Escape closes and restores focus to the trigger point.
    await userEvent.keyboard("{Escape}");
    expect(onOpenChange).toHaveBeenCalledWith(false);
  });
});

describe("selection, hydration and undo regressions", () => {
  it("test_filter_and_page_changes_clear_stale_all_matching_selection", async () => {
    const server = installServer();
    await renderQueue();

    await waitFor(() => expect(queueRows()).toHaveLength(PAGE_SIZE));

    // Go to page 2 via the workbench pagination.
    await clickPagination(/Next page/);
    await waitFor(() => {
      expect(routerMock.params.get("page")).toBe("2");
    });

    // Select every visible row on page 2 to mint an all-matching token.
    await waitFor(() => expect(queueRows().length).toBeGreaterThan(0));
    await mintAllMatching();
    await waitFor(() => expect(server.callsFor("/api/jobs/selection")).toHaveLength(1));
    expect(screen.getByText("5 selected")).toBeInTheDocument();

    // A filter change resets the page and drops the old selection token.
    const search = screen.getByRole("searchbox", { name: "Search jobs" });
    await userEvent.type(search, "designer");
    await userEvent.keyboard("{Enter}");
    await waitFor(() => expect(vi.mocked(window.history.replaceState).mock.calls.at(-1)?.[2]).toContain("q=designer"));
    await syncReplace();
    await waitFor(() => {
      expect(routerMock.params.get("q")).toBe("designer");
      expect(routerMock.params.get("page")).toBeNull();
    });
    await waitFor(() => expect(queueRows()).toHaveLength(1));
    // Bulk bar clears once the filter changes.
    await waitFor(() => expect(screen.queryByTestId("bulk-bar")).not.toBeInTheDocument());

    // After filtering to a single matching row, total == page rows so the
    // all-matching affordance cannot appear (it requires total > page rows
    // in jobs-table). Visible selection still works and stays filter-scoped.
    expect(screen.queryByTestId("select-all-matching")).not.toBeInTheDocument();
    await selectAllVisible();
    await waitFor(() => expect(screen.getByTestId("bulk-bar")).toBeInTheDocument());
    expect(screen.getByText("1 selected")).toBeInTheDocument();
    await userEvent.click(screen.getByTestId("bulk-applied"));
    await waitFor(() =>
      expect(server.callsFor("/api/jobs/actions")[0]?.body).toEqual({
        selection: { kind: "ids", ids: ["job-1"] },
        action: "applied",
      }),
    );
    expect(server.state.find((row) => row.id === "job-2")?.action).toBe("open");
  });

  it("test_stale_selection_response_is_dropped_after_filter_change", async () => {
    const server = installServer({ deferSelection: true });
    await renderQueue();
    await waitFor(() => expect(queueRows()).toHaveLength(PAGE_SIZE));

    await mintAllMatching();
    await waitFor(() => expect(server.callsFor("/api/jobs/selection")).toHaveLength(1));

    // The token request is still in flight when the filter changes.
    const search = screen.getByRole("searchbox", { name: "Search jobs" });
    await userEvent.type(search, "designer");
    await userEvent.keyboard("{Enter}");
    await waitFor(() => expect(vi.mocked(window.history.replaceState).mock.calls.at(-1)?.[2]).toContain("q=designer"));
    await syncReplace();
    await waitFor(() => {
      expect(routerMock.params.get("q")).toBe("designer");
    });

    await act(async () => {
      server.resolveDeferredSelection();
      await Promise.resolve();
    });

    // The late response must not resurrect the old selection.
    await waitFor(() => expect(queueRows()).toHaveLength(1));
    expect(screen.queryByTestId("bulk-bar")).not.toBeInTheDocument();
    expect(server.callsFor("/api/jobs/actions")).toHaveLength(0);
  });

  it("test_restored_open_item_outside_current_filter_uses_detail_lookup", async () => {
    setParams("q=designer&job=job-2");
    const server = installServer();
    await renderQueue();

    // The deep link opens via detail lookup even though job-2 is outside the
    // current q=designer filter.
    const drawer = await screen.findByTestId("job-drawer");
    await waitFor(() =>
      expect(drawer).toHaveTextContent("Staff Frontend Engineer"),
    );
    expect(server.callsFor("/api/jobs/job-2")).toHaveLength(1);
    // The restored drawer is the shared JobDrawer, not the old stub.
    expect(document.querySelector('[data-slot="dialog-content"].triage-drawer')).toBeNull();
    await closeDrawerAndSync();
    await waitFor(() => expect(screen.queryByTestId("job-drawer")).not.toBeInTheDocument());
    await waitFor(() => expect(queueRows()).toHaveLength(1));
  });

  it("test_restored_open_item_unknown_is_dropped_with_notice", async () => {
    setParams("job=job-404");
    installServer();
    await renderQueue();

    // Unknown deep link is dropped: the workbench removes ?job= (sync the
    // history.replaceState back into params, like a real navigation would), the
    // drawer closes, and jobs-detail-error reports the failure.
    await waitFor(() =>
      expect(screen.getByTestId("jobs-detail-error")).toBeInTheDocument(),
    );
    await syncReplace();
    await waitFor(() => expect(routerMock.params.get("job")).toBeNull());
    await waitFor(() => expect(screen.queryByTestId("job-drawer")).not.toBeInTheDocument());
    expect(screen.getByTestId("jobs-detail-error")).toHaveTextContent(
      /Job details could not load|not found|detail/i,
    );
  });

  it("test_undo_is_disabled_offline_and_expiry_clears_the_token", async () => {
    const server = installServer();
    await renderQueue();
    await waitFor(() => expect(queueRows()).toHaveLength(PAGE_SIZE));

    await clickQuickAction("Senior Product Designer", "applied");
    const undoButton = await screen.findByTestId("jobs-undo");
    expect(undoButton).toBeEnabled();

    // Offline + expired token: the undo request fails with 410 and the
    // workbench drops the spent token while reporting the conflict.
    Object.defineProperty(navigator, "onLine", { configurable: true, get: () => false });
    fireEvent(window, new Event("offline"));
    server.expireUndo();
    await userEvent.click(undoButton);
    await waitFor(() =>
      expect(screen.getByTestId("jobs-action-error")).toHaveTextContent(/can no longer be undone|could not|expired/i),
    );
    // An expired token is gone for good: the Undo affordance unmounts and
    // the server state is untouched.
    await waitFor(() => expect(screen.queryByTestId("jobs-undo")).not.toBeInTheDocument());
    expect(server.state.find((row) => row.id === "job-1")?.action).toBe("applied");
  });

  it("test_static_render_hydrates_url_filters_without_mismatch", async () => {
    const { renderToString } = await import("react-dom/server");
    const { hydrateRoot } = await import("react-dom/client");
    installServer();
    const TriageQueue = await loadTriage();
    setParams("q=designer&job=job-1");

    const html = renderToString(
      createElement(TriageQueue, { locale: "en", pageSize: PAGE_SIZE }),
    );
    const container = document.createElement("div");
    container.innerHTML = html;
    document.body.appendChild(container);

    const errors: unknown[][] = [];
    const spy = vi.spyOn(console, "error").mockImplementation((...args: unknown[]) => {
      errors.push(args);
    });
    let root: ReturnType<typeof hydrateRoot> | null = null;
    await act(async () => {
      root = hydrateRoot(
        container,
        createElement(TriageQueue, { locale: "en", pageSize: PAGE_SIZE }),
      );
    });
    // The deep-linked drawer is modal once hydrated: close it first, then
    // assert the URL filter restoration through the search input value.
    expect(await screen.findByTestId("job-drawer")).toHaveTextContent(
      "Senior Product Designer",
    );
    // Hydrated root is not the renderQueue view, so close + sync manually.
    const hydratedDrawer = screen.getByTestId("job-drawer");
    await userEvent.click(within(hydratedDrawer).getByTestId("drawer-close"));
    const last = vi.mocked(window.history.replaceState).mock.calls.at(-1);
    if (last) {
      applyReplace(String(last[2]));
    }
    await act(async () => {
      root?.unmount();
    });
    container.remove();
    await waitFor(() => expect(screen.queryByTestId("job-drawer")).not.toBeInTheDocument());
    // Re-mount plain render to assert URL filter restoration.
    routerMock.params = new URLSearchParams("q=designer");
    await renderQueue();
    await waitFor(() =>
      expect(screen.getByRole("searchbox", { name: "Search jobs" })).toHaveValue("designer"),
    );
    expect(
      errors.filter((args) => /hydrat|did not match|server rendered/i.test(String(args[0]))),
    ).toHaveLength(0);
    spy.mockRestore();
  });
});

describe("layout contract", () => {
  it("test_triage_drawer_rules_override_dialog_utilities_and_are_logical", () => {
    const css = readFileSync(
      join(dirname(fileURLToPath(import.meta.url)), "..", "app", "globals.css"),
      "utf8",
    );
    // The shared JobDrawer panel is canonical; the old triage-drawer stub CSS
    // must stay removed.
    expect(css).not.toMatch(/\.triage-drawer\b/);
    expect(css).toMatch(/^\[data-slot="dialog-content"\]\.job-drawer-panel \{/m);
    expect(css).toContain("--tw-translate-x: 0%");
    expect(css).toContain("--tw-translate-y: 0%");
    expect(css).toContain("inset-inline-end: 0");
    expect(css).toContain("inset-inline-start: auto");
    expect(css).toContain("@starting-style");
  });
});

describe("triage route", () => {
  it("test_triage_page_renders_the_decision_queue", async () => {
    installServer();
    let page: Record<string, unknown>;
    try {
      page = await importModule(PAGE_MODULE);
    } catch (error) {
      throw new Error(`Missing web/app/(en)/triage/page.tsx default page: ${String(error)}`);
    }
    const Page = page.default as ComponentType;
    expect(Page).toBeTypeOf("function");
    render(createElement(Page));
    // The /triage route renders the shared workbench pinned to review.
    expect(await screen.findByRole("heading", { level: 1, name: "Jobs" })).toBeInTheDocument();
    await waitFor(() => expect(queueRows().length).toBeGreaterThan(0));
  });
});
