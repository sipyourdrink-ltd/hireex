/**
 * Task 21 test contract (RED). Executable before the production modules exist:
 *
 *   web/components/triage.tsx          -> export function TriageQueue
 *   web/components/command-palette.tsx -> export function CommandPalette
 *   web/app/triage/page.tsx            -> default page rendering TriageQueue
 *
 * Wire contract (accepted Jobs / Task 18 boundary, synthetic fakes only):
 *   GET  /api/jobs?action=open&archived=false&q=&min_score=&source=&page=&page_size=
 *        -> JobPage { items: JobPostingDTO[], total, page, page_size, has_next }
 *   POST /api/jobs/selection  <filter>
 *        -> { token, expires_at }
 *   POST /api/jobs/actions
 *        { selection: { kind: "ids", ids } | { kind: "all_matching", token }, action }
 *        -> ActionResult { previous: JobState[], current: JobState[], undo_token, affected }
 *   POST /api/jobs/undo  { token }
 *        -> ActionResult
 *
 * JobState carries action, archived, note, reason and updated_at. Undo state
 * lives on the server: the browser may cache only the opaque token. Scoring
 * (`/api/jobs/score`) is a future Task 32 boundary and must not be presented
 * as live here.
 *
 * Persistence contract (reload/restart restoration):
 *   URL query       q, min_score, source, open
 *   sessionStorage  hireex.triage.scroll, hireex.triage.undo (token/UI cache)
 *
 * Accessible names and test ids below are part of the contract; the
 * implementation must expose them rather than rely on styling hooks.
 */

import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

import { createElement, type ComponentType } from "react";

import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const routerMock = vi.hoisted(() => ({ push: vi.fn(), replace: vi.fn() }));

vi.mock("next/navigation", () => ({
  usePathname: () => "/triage",
  useRouter: () => routerMock,
  useSearchParams: () => new URLSearchParams(window.location.search),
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
    /** Simulates a server restart: selections vanish, undo history survives. */
    restart() {
      selections.clear();
    },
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

// Paths stay variables so a missing module is a per-test failure; the modules
// are intentionally absent in this RED commit.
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
  return render(createElement(TriageQueue, { locale: "en", pageSize: PAGE_SIZE, ...props }));
}

function queue() {
  return screen.getByRole("list", { name: "Open queue" });
}

function queueRows() {
  return within(queue()).getAllByRole("listitem");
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

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  routerMock.push.mockReset();
  routerMock.replace.mockReset();
  window.history.replaceState(null, "", "/triage");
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
    expect(screen.getByRole("heading", { level: 1, name: "Triage" })).toBeInTheDocument();
    expect(screen.getByTestId("triage-total")).toHaveTextContent("5");

    // The queue asks the accepted JobPage contract for the open, non-archived set.
    const initialParams = lastListParams(server);
    expect(initialParams.get("action")).toBe("open");
    expect(initialParams.get("archived")).toBe("false");
    expect(initialParams.get("page_size")).toBe(String(PAGE_SIZE));

    // Apply: the row leaves the open queue and the server records the mutation.
    await userEvent.click(
      within(rowFor("Senior Product Designer")).getByRole("button", { name: /^Apply/ }),
    );
    await waitFor(() =>
      expect(screen.queryByText("Senior Product Designer")).not.toBeInTheDocument(),
    );
    expect(server.callsFor("/api/jobs/actions").at(-1)?.body).toEqual({
      selection: { kind: "ids", ids: ["job-1"] },
      action: "applied",
    });
    expect(statusText()).toMatch(/Applied/i);
    expect(screen.getByRole("button", { name: "Undo" })).toBeInTheDocument();
    await waitFor(() => expect(sessionStorage.getItem("hireex.triage.undo")).toBe("undo_0"));

    // Undo restores the actual server state including open/no-action.
    await userEvent.click(screen.getByRole("button", { name: "Undo" }));
    await waitFor(() =>
      expect(
        within(rowFor("Senior Product Designer")).getByRole("button", { name: /^Apply/ }),
      ).toBeInTheDocument(),
    );
    expect(server.callsFor("/api/jobs/undo").at(-1)?.body).toEqual({ token: "undo_0" });
    expect(server.state.find((row) => row.id === "job-1")?.action).toBe("open");

    // Skip is distinct from Apply and also leaves the open queue.
    await userEvent.click(
      within(rowFor("Staff Frontend Engineer")).getByRole("button", { name: /^Skip/ }),
    );
    await waitFor(() =>
      expect(screen.queryByText("Staff Frontend Engineer")).not.toBeInTheDocument(),
    );
    expect(server.callsFor("/api/jobs/actions").at(-1)?.body).toEqual({
      selection: { kind: "ids", ids: ["job-2"] },
      action: "skipped",
    });

    // Save for later is a distinct action.
    await userEvent.click(
      within(rowFor("Platform Engineer")).getByRole("button", { name: /^Save/ }),
    );
    await waitFor(() => expect(screen.queryByText("Platform Engineer")).not.toBeInTheDocument());
    expect(server.callsFor("/api/jobs/actions").at(-1)?.body).toEqual({
      selection: { kind: "ids", ids: ["job-3"] },
      action: "saved",
    });

    // Filters are serialized into the URL and survive a reload.
    await userEvent.type(screen.getByRole("textbox", { name: "Search jobs" }), "designer");
    await waitFor(() => expect(window.location.search).toContain("q=designer"));
    await waitFor(() => expect(queueRows()).toHaveLength(1));
    const minScore = screen.getByRole("spinbutton", { name: "Minimum score" });
    await userEvent.clear(minScore);
    await userEvent.type(minScore, "80");
    await waitFor(() =>
      expect(new URLSearchParams(window.location.search).get("min_score")).toBe("80"),
    );
    const filteredParams = lastListParams(server);
    expect(filteredParams.get("q")).toBe("designer");
    expect(filteredParams.get("min_score")).toBe("80");
    expect(filteredParams.get("action")).toBe("open");

    // Scroll position is remembered.
    const scroller = screen.getByTestId("triage-scroll");
    scroller.scrollTop = 240;
    fireEvent.scroll(scroller);
    await waitFor(() => expect(sessionStorage.getItem("hireex.triage.scroll")).toBe("240"));

    // Open item is deep-linked and remembered.
    await userEvent.click(
      within(rowFor("Senior Product Designer")).getByRole("button", {
        name: /^Open Senior Product Designer/,
      }),
    );
    const drawer = await screen.findByRole("dialog", { name: "Senior Product Designer" });
    expect(drawer).toBeInTheDocument();
    expect(new URLSearchParams(window.location.search).get("open")).toBe("job-1");
    expect(sessionStorage.getItem("hireex.triage.open")).toBe("job-1");

    // Reload: filters, scroll and open item are restored from URL/session storage.
    first.unmount();
    await renderQueue();
    await waitFor(() =>
      expect(screen.getByRole("textbox", { name: "Search jobs" })).toHaveValue("designer"),
    );
    await waitFor(() => expect(screen.getByTestId("triage-scroll").scrollTop).toBe(240));
    expect(
      await screen.findByRole("dialog", { name: "Senior Product Designer" }),
    ).toBeInTheDocument();

    // Command palette is context-aware on /triage and runs the queue action.
    await userEvent.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    await userEvent.keyboard("{Meta>}k{/Meta}");
    const palette = await screen.findByRole("dialog", { name: "Command palette" });
    const paletteInput = within(palette).getByRole("textbox", { name: "Search commands" });
    expect(within(palette).getByTestId("command-count")).toHaveTextContent(/\d+ commands?/);
    await userEvent.type(paletteInput, "undo");
    await waitFor(() =>
      expect(within(palette).getByTestId("command-count")).toHaveTextContent("1 command"),
    );
    const options = within(palette).getByRole("listbox", { name: "Commands" });
    expect(
      within(options).getByRole("option", { name: /Undo last action/ }),
    ).toHaveAttribute("aria-selected", "true");
    await userEvent.keyboard("{Enter}");
    await waitFor(() => expect(server.callsFor("/api/jobs/undo")).toHaveLength(2));
    expect(server.callsFor("/api/jobs/undo").at(-1)?.body).toEqual({ token: "undo_2" });
    await waitFor(() =>
      expect(server.state.find((row) => row.id === "job-3")?.action).toBe("open"),
    );

    // Scoring is a future Task 32 boundary and must not be presented as live.
    expect(screen.queryByText(/rescore/i)).not.toBeInTheDocument();
  });
});

describe("bulk selection and durable undo", () => {
  it("test_all_matching_bulk_uses_server_selection_and_undo_survives_restart", async () => {
    const server = installServer();
    const first = await renderQueue();

    await waitFor(() => expect(queueRows()).toHaveLength(PAGE_SIZE));
    const bulk = screen.getByRole("group", { name: "Bulk actions" });
    expect(within(bulk).getByRole("checkbox", { name: "Select all matching" })).not.toBeDisabled();
    await userEvent.click(within(bulk).getByRole("checkbox", { name: "Select all matching" }));
    expect(within(bulk).getByText(/5 selected/)).toBeInTheDocument();

    // All-matching tokens come from the server, issued for the actual filter.
    await waitFor(() => expect(server.callsFor("/api/jobs/selection")).toHaveLength(1));
    const selectionBody = server.callsFor("/api/jobs/selection")[0].body as Record<string, unknown>;
    const issuedFilter = (selectionBody.filter ?? selectionBody) as Record<string, unknown>;
    expect(issuedFilter).toMatchObject({ action: "open", archived: false });
    // Page boundaries belong to the server, so the token request omits them.
    expect(issuedFilter.page).toBeUndefined();
    expect(issuedFilter.page_size).toBeUndefined();

    // Bulk across more than one page -> server selection token, never visible ids.
    await userEvent.click(within(bulk).getByRole("button", { name: "Apply selected" }));
    await waitFor(() => expect(server.callsFor("/api/jobs/actions")).toHaveLength(1));
    expect(server.callsFor("/api/jobs/actions")[0].body).toEqual({
      selection: { kind: "all_matching", token: "sel_1" },
      action: "applied",
    });
    expect(server.state.filter((row) => row.action === "applied")).toHaveLength(5);
    await waitFor(() => expect(statusText()).toMatch(/5/));

    // No bulk paywall: nothing in the toolbar suggests an upgrade/plan gate.
    expect(within(bulk).queryByText(/upgrade|plan|premium|paywall/i)).not.toBeInTheDocument();

    // Restart: server-side undo history survives even when selection tokens do
    // not, and the client only replays the opaque token.
    const listCallsBeforeRestart = server.callsFor("/api/jobs?").length;
    server.restart();
    first.unmount();
    await renderQueue();
    await waitFor(() =>
      expect(server.callsFor("/api/jobs?").length).toBeGreaterThan(listCallsBeforeRestart),
    );

    const undo = await screen.findByRole("button", { name: "Undo" });
    await userEvent.click(undo);
    await waitFor(() => expect(server.state.every((row) => row.action === "open")).toBe(true));
    expect(server.callsFor("/api/jobs/undo")).toHaveLength(1);
    expect(server.callsFor("/api/jobs/undo")[0].body).toEqual({ token: "undo_0" });
  });
});

describe("failure and provenance boundaries", () => {
  it("test_failed_action_rolls_back_optimistically_and_reports", async () => {
    const server = installServer({ failActions: true });
    await renderQueue();
    await waitFor(() => expect(queueRows()).toHaveLength(PAGE_SIZE));

    await userEvent.click(
      within(rowFor("Staff Frontend Engineer")).getByRole("button", { name: /^Apply/ }),
    );
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(/could not save|rolled back|try again/i);
    await waitFor(() =>
      expect(
        within(rowFor("Staff Frontend Engineer")).getByRole("button", { name: /^Apply/ }),
      ).toBeInTheDocument(),
    );
    expect(server.state.find((row) => row.id === "job-2")?.action).toBe("open");
  });

  it("test_original_site_click_never_marks_applied", async () => {
    const server = installServer();
    await renderQueue();
    await waitFor(() => expect(queueRows()).toHaveLength(PAGE_SIZE));

    const link = within(rowFor("Senior Product Designer")).getByRole("link", {
      name: /original posting/i,
    });
    expect(link).toHaveAttribute("href", "https://example.test/jobs/job-1");
    expect(link).toHaveAttribute("target", "_blank");
    fireEvent.click(link);
    expect(server.callsFor("/api/jobs/actions")).toHaveLength(0);
    expect(
      within(rowFor("Senior Product Designer")).getByRole("button", { name: /^Apply/ }),
    ).toBeEnabled();
    expect(server.state.find((row) => row.id === "job-1")?.action).toBe("open");
  });

  it("test_stale_and_offline_states_are_visible_and_block_optimism", async () => {
    installServer({ failRefresh: true });
    await renderQueue();
    await waitFor(() => expect(queueRows()).toHaveLength(PAGE_SIZE));

    await userEvent.click(screen.getByRole("button", { name: "Refresh queue" }));
    expect(await screen.findByTestId("queue-stale")).toHaveTextContent(
      /stale|could not refresh/i,
    );
    expect(queueRows()).toHaveLength(PAGE_SIZE);

    Object.defineProperty(navigator, "onLine", { configurable: true, get: () => false });
    fireEvent(window, new Event("offline"));
    expect(await screen.findByTestId("queue-offline")).toHaveTextContent(/offline/i);
    expect(
      within(rowFor("Staff Frontend Engineer")).getByRole("button", { name: /^Apply/ }),
    ).toBeDisabled();
    expect(
      within(screen.getByRole("group", { name: "Bulk actions" })).getByRole("checkbox", {
        name: "Select all matching",
      }),
    ).toBeDisabled();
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
    const input = within(dialog).getByRole("textbox", { name: "Search commands" });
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
    const search = screen.getByRole("textbox", { name: "Search commands" });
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
    const bulk = screen.getByRole("group", { name: "Bulk actions" });

    await userEvent.click(screen.getByRole("button", { name: "Next" }));
    await waitFor(() =>
      expect(new URLSearchParams(window.location.search).get("page")).toBe("2"),
    );
    await userEvent.click(within(bulk).getByRole("checkbox", { name: "Select all matching" }));
    await waitFor(() => expect(server.callsFor("/api/jobs/selection")).toHaveLength(1));
    expect(within(bulk).getByText(/5 selected/)).toBeInTheDocument();

    // A filter change resets the page and drops the old selection token.
    await userEvent.type(screen.getByRole("textbox", { name: "Search jobs" }), "designer");
    await waitFor(() =>
      expect(new URLSearchParams(window.location.search).get("q")).toBe("designer"),
    );
    expect(new URLSearchParams(window.location.search).get("page")).toBeNull();
    await waitFor(() =>
      expect(within(bulk).getByRole("checkbox", { name: "Select all matching" })).not.toBeChecked(),
    );
    expect(within(bulk).queryByText(/^\d+ selected$/)).not.toBeInTheDocument();
    expect(within(bulk).getByRole("button", { name: "Apply selected" })).toBeDisabled();

    // Re-selecting mints a fresh token for the new filter only.
    await userEvent.click(within(bulk).getByRole("checkbox", { name: "Select all matching" }));
    await waitFor(() => expect(server.callsFor("/api/jobs/selection")).toHaveLength(2));
    await userEvent.click(within(bulk).getByRole("button", { name: "Apply selected" }));
    await waitFor(() =>
      expect(server.callsFor("/api/jobs/actions")[0]?.body).toEqual({
        selection: { kind: "all_matching", token: "sel_2" },
        action: "applied",
      }),
    );
    expect(server.state.find((row) => row.id === "job-2")?.action).toBe("open");
  });

  it("test_stale_selection_response_is_dropped_after_filter_change", async () => {
    const server = installServer({ deferSelection: true });
    await renderQueue();
    await waitFor(() => expect(queueRows()).toHaveLength(PAGE_SIZE));

    const bulk = screen.getByRole("group", { name: "Bulk actions" });
    const selectAll = within(bulk).getByRole("checkbox", { name: "Select all matching" });
    await userEvent.click(selectAll);
    await waitFor(() => expect(server.callsFor("/api/jobs/selection")).toHaveLength(1));

    // The token request is still in flight when the filter changes.
    await userEvent.type(screen.getByRole("textbox", { name: "Search jobs" }), "designer");
    await waitFor(() =>
      expect(new URLSearchParams(window.location.search).get("q")).toBe("designer"),
    );
    expect(selectAll).not.toBeChecked();

    await act(async () => {
      server.resolveDeferredSelection();
      await Promise.resolve();
    });

    // The late response must not resurrect the old selection.
    await waitFor(() => expect(queueRows()).toHaveLength(1));
    expect(
      within(bulk).getByRole("checkbox", { name: "Select all matching" }),
    ).not.toBeChecked();
    expect(within(bulk).queryByText(/^\d+ selected$/)).not.toBeInTheDocument();
    expect(within(bulk).getByRole("button", { name: "Apply selected" })).toBeDisabled();
    expect(server.callsFor("/api/jobs/actions")).toHaveLength(0);
  });

  it("test_restored_open_item_outside_current_filter_uses_detail_lookup", async () => {
    window.history.replaceState(null, "", "/triage?q=designer&open=job-2");
    const server = installServer();
    await renderQueue();

    expect(
      await screen.findByRole("dialog", { name: "Staff Frontend Engineer" }),
    ).toBeInTheDocument();
    expect(server.callsFor("/api/jobs/job-2")).toHaveLength(1);
    expect(queueRows()).toHaveLength(1);
    expect(document.querySelector('[data-slot="dialog-content"].triage-drawer')).not.toBeNull();
  });

  it("test_restored_open_item_unknown_is_dropped_with_notice", async () => {
    window.history.replaceState(null, "", "/triage?open=job-404");
    installServer();
    await renderQueue();

    await waitFor(() =>
      expect(screen.getByText(/no longer available/i)).toBeInTheDocument(),
    );
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(new URLSearchParams(window.location.search).get("open")).toBeNull();
    expect(sessionStorage.getItem("hireex.triage.open")).toBeNull();
  });

  it("test_undo_is_disabled_offline_and_expiry_clears_the_token", async () => {
    const server = installServer();
    await renderQueue();
    await waitFor(() => expect(queueRows()).toHaveLength(PAGE_SIZE));

    await userEvent.click(
      within(rowFor("Senior Product Designer")).getByRole("button", { name: /^Apply/ }),
    );
    const undoButton = await screen.findByRole("button", { name: "Undo" });
    expect(undoButton).toBeEnabled();

    Object.defineProperty(navigator, "onLine", { configurable: true, get: () => false });
    fireEvent(window, new Event("offline"));
    await waitFor(() => expect(screen.getByRole("button", { name: "Undo" })).toBeDisabled());

    Object.defineProperty(navigator, "onLine", { configurable: true, get: () => true });
    fireEvent(window, new Event("online"));
    await waitFor(() => expect(screen.getByRole("button", { name: "Undo" })).toBeEnabled());

    server.expireUndo();
    await userEvent.click(screen.getByRole("button", { name: "Undo" }));
    await waitFor(() =>
      expect(screen.getByText(/undo window has expired/i)).toBeInTheDocument(),
    );
    expect(screen.queryByRole("button", { name: "Undo" })).not.toBeInTheDocument();
    expect(sessionStorage.getItem("hireex.triage.undo")).toBeNull();
  });

  it("test_static_render_hydrates_url_filters_without_mismatch", async () => {
    const { renderToString } = await import("react-dom/server");
    const { hydrateRoot } = await import("react-dom/client");
    installServer();
    const TriageQueue = await loadTriage();
    window.history.replaceState(null, "", "/triage?q=designer&open=job-1");
    sessionStorage.setItem("hireex.triage.undo", "undo_seed");
    Object.defineProperty(navigator, "onLine", { configurable: true, get: () => false });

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
    await waitFor(() =>
      expect(screen.getByRole("textbox", { name: "Search jobs" })).toHaveValue("designer"),
    );
    expect(screen.getByTestId("queue-offline")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Undo" })).toBeDisabled();
    expect(
      errors.filter((args) => /hydrat|did not match|server rendered/i.test(String(args[0]))),
    ).toHaveLength(0);
    spy.mockRestore();
    await act(async () => {
      root?.unmount();
    });
    container.remove();
  });
});

describe("layout contract", () => {
  it("test_triage_drawer_rules_override_dialog_utilities_and_are_logical", () => {
    const css = readFileSync(
      join(dirname(fileURLToPath(import.meta.url)), "..", "app", "globals.css"),
      "utf8",
    );
    expect(css).toMatch(/^\[data-slot="dialog-content"\]\.triage-drawer \{/m);
    expect(css).not.toMatch(/^  \.triage-drawer \{/m);
    expect(css).toContain("--tw-translate-x: 0%");
    expect(css).toContain("--tw-translate-y: 0%");
    expect(css).toContain("inset-inline-end: 0");
    expect(css).toContain("inset-inline-start: auto");
    expect(css).toContain("max-block-size: 80dvh");
    expect(css).toContain('@starting-style');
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
    expect(await screen.findByRole("heading", { level: 1, name: "Triage" })).toBeInTheDocument();
    await waitFor(() => expect(queueRows().length).toBeGreaterThan(0));
  });
});
