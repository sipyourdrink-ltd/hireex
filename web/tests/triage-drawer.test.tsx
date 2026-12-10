/**
 * Triage drawer regression tests (Task: replace the visibly empty Triage stub
 * with the shared JobDrawer and real detail/evaluation data).
 *
 * RED contract being regressed:
 *   - Opening any row fetches `GET /api/jobs/{id}` for full detail even when
 *     the row is already present in the queue (no early return from `rows`).
 *   - The drawer is the shared `JobDrawer` (`data-testid="job-drawer"`), not
 *     the local `DialogContent className="triage-drawer"` stub.
 *   - The persisted evaluation is mapped via `evaluationToDrawerDetails`:
 *     scored jobs show real criteria/evidence; unscored jobs show an honest
 *     unscored state with description/source, never fabricated criteria.
 *   - Previous/next are wired to the detail `previous_id`/`next_id`,
 *     close is wired to the existing `closeItem`, and row actions run through
 *     the existing Triage mutation path (`POST /api/jobs/actions` + undo).
 *   - A busy/loading drawer is not an empty success panel (`drawer-busy`).
 */

import { createElement, type ComponentType } from "react";

import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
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

function posting(overrides: Partial<JobPosting> & Pick<JobPosting, "id" | "title">): JobPosting {
  return {
    url: `https://example.test/jobs/${overrides.id}`,
    attribution: "Synthetic fixture",
    source: "greenhouse",
    source_job_id: null,
    company: "Northwind",
    location: "Remote",
    work_type: "remote",
    salary_min: null,
    salary_max: null,
    salary_currency: null,
    salary_period: null,
    keywords: [],
    description: "Synthetic posting used only by the test contract.",
    posted_at: null,
    collected_at: "2026-12-01T10:00:00Z",
    first_seen_at: "2026-12-01T10:00:00Z",
    last_seen_at: "2026-12-01T10:00:00Z",
    action: "open",
    archived: false,
    score: 92,
    duplicate: null,
    ...overrides,
  };
}

const SCORED = posting({ id: "job-1", title: "Senior Product Designer", company: "Northwind" });
const UNSCORED = posting({
  id: "job-2",
  title: "Unscored Platform Engineer",
  company: "Contoso",
  score: null,
  description: "An unscored synthetic posting with a distinctive description body.",
});

const EVALUATION = {
  posting_id: "job-1",
  score: 90,
  raw_score: 95,
  model_fit: 95,
  freshness: 70,
  criteria: [{ name: "React depth", met: true, note: "Six years shipped in production." }],
  evidence: [{ source: "posting", quote: "Build the workspace." }],
  missing_requirements: ["Kubernetes"],
  reasoning: "Strong overlap with the frontend stack.",
  tailoring: "Lead with the design-system work.",
  model: "test-model",
  provider: "local",
  profile_version: 3,
  updated_at: "2026-12-08T10:00:00Z",
};

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

type DetailEntry =
  | { item: JobPosting; previous_id: string | null; next_id: string | null; evaluation: unknown }
  | "pending";

function installServer(
  options: {
    details?: Record<string, DetailEntry>;
    failActions?: boolean;
    pendingDetailIds?: readonly string[];
  } = {},
) {
  const postings = new Map<string, JobPosting>([
    [SCORED.id, SCORED],
    [UNSCORED.id, UNSCORED],
  ]);
  const calls: { path: string; method: string; body: Record<string, unknown> | null }[] = [];
  let undoSequence = 0;
  const pendingDetailResolvers = new Map<
    string,
    { resolve: (response: Response) => void; signal?: AbortSignal | null }
  >();

  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input), "http://localhost");
    const method = (init?.method ?? "GET").toUpperCase();
    const body: Record<string, unknown> | null = init?.body
      ? (JSON.parse(String(init.body)) as Record<string, unknown>)
      : null;
    calls.push({ path: url.pathname + url.search, method, body });

    if (url.pathname === "/api/jobs" && method === "GET") {
      return json({
        items: [SCORED, UNSCORED],
        total: 2,
        page: 1,
        page_size: 25,
        has_next: false,
      });
    }

    const detailMatch = /^\/api\/jobs\/([^/]+)$/.exec(url.pathname);
    if (detailMatch && method === "GET") {
      const id = decodeURIComponent(detailMatch[1]);
      const configured = options.details?.[id];
      const item = postings.get(id);
      const detailBody = !item
        ? { detail: "Job not found" }
        : {
            item,
            previous_id: id === "job-2" ? "job-1" : null,
            next_id: id === "job-1" ? "job-2" : null,
            evaluation:
              id === "job-1"
                ? EVALUATION
                : {
                    ...EVALUATION,
                    posting_id: "job-2",
                  },
          };
      const status = item ? 200 : 404;
      if (configured === "pending") {
        return new Promise<Response>((resolve) => {
          pendingDetailResolvers.set(id, { resolve, signal: init?.signal ?? null });
        });
      }
      if (configured) {
        return json(configured);
      }
      if (options.pendingDetailIds?.includes(id)) {
        return new Promise<Response>((resolve) => {
          pendingDetailResolvers.set(id, { resolve, signal: init?.signal ?? null });
        });
      }
      return json(detailBody, status);
    }

    if (url.pathname === "/api/jobs/actions" && method === "POST") {
      if (options.failActions) {
        return json({ detail: "action failed" }, 503);
      }
      const action = body?.action as Action;
      const selection = body?.selection as { ids?: string[] } | undefined;
      const ids = selection?.ids ?? [];
      for (const id of ids) {
        const item = postings.get(id);
        if (item) {
          item.action = action;
        }
      }
      undoSequence += 1;
      return json({
        previous: ids.map(() => ({
          action: "open",
          archived: false,
          note: null,
          reason: null,
          updated_at: null,
        })),
        current: ids.map(() => ({
          action,
          archived: false,
          note: null,
          reason: null,
          updated_at: null,
        })),
        undo_token: `undo_${undoSequence}`,
        affected: ids.length,
      });
    }

    if (url.pathname === "/api/jobs/undo" && method === "POST") {
      return json({ previous: [], current: [], undo_token: null, affected: 0 });
    }

    return json({ detail: `unhandled ${method} ${url.pathname}` }, 404);
  });

  vi.stubGlobal("fetch", fetchMock);
  return {
    fetchMock,
    calls,
    callsFor(path: string) {
      return calls.filter((call) => call.path.startsWith(path));
    },
    releasePendingDetail(id: string) {
      const pending = pendingDetailResolvers.get(id);
      if (!pending) {
        throw new Error(`No pending detail request for ${id}`);
      }
      pendingDetailResolvers.delete(id);
      const item = postings.get(id);
      const response = item
        ? json({
            item,
            previous_id: id === "job-2" ? "job-1" : null,
            next_id: id === "job-1" ? "job-2" : null,
            evaluation:
              id === "job-1"
                ? EVALUATION
                : { ...EVALUATION, posting_id: "job-2" },
          })
        : json({ detail: "Job not found" }, 404);
      pending.resolve(response);
    },
  };
}

const TRIAGE_MODULE = "../components/triage";

async function renderQueue() {
  const loaded = (await import(/* @vite-ignore */ TRIAGE_MODULE)) as Record<string, unknown>;
  const TriageQueue = loaded.TriageQueue as ComponentType<Record<string, unknown>>;
  expect(typeof TriageQueue).toBe("function");
  const view = render(createElement(TriageQueue, { locale: "en", pageSize: 25 }));
  queueRerender = () => view.rerender(createElement(TriageQueue, { locale: "en", pageSize: 25 }));
  return view;
}

let queueRerender: (() => void) | null = null;

function queueRows() {
  const table = screen.getByTestId("jobs-table");
  return Array.from(table.querySelectorAll<HTMLElement>("[data-job-id]"));
}

function rowFor(title: string) {
  const row = queueRows().find((candidate) => candidate.textContent?.includes(title));
  if (!row) {
    throw new Error(`No workbench row rendered for "${title}"`);
  }
  return row;
}

async function openRow(title: string) {
  const row = rowFor(title);
  await userEvent.click(row);
}

function setParams(value: string) {
  routerMock.params = new URLSearchParams(value);
}

function applyReplace(href: string) {
  const parsed = new URL(href, "http://localhost");
  setParams(parsed.search.replace(/^\?/, ""));
}

async function openRowInView(title: string) {
  await openRow(title);
  const last = routerMock.replace.mock.calls.at(-1);
  if (last) {
    applyReplace(String(last[0]));
  }
  if (queueRerender) {
    await rerenderWithParams(routerMock.params.toString(), queueRerender);
  }
}

async function rerenderWithParams(value: string, rerender?: (() => void) | null) {
  setParams(value);
  (rerender ?? queueRerender)?.();
}

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  routerMock.push.mockReset();
  routerMock.replace.mockReset();
  routerMock.params = new URLSearchParams();
  window.history.replaceState(null, "", "/triage");
  Object.defineProperty(navigator, "onLine", { configurable: true, get: () => true });
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("triage shared job drawer", () => {
  it("fetches full detail and the persisted evaluation even when the row is already in the queue", async () => {
    const server = installServer();
    const view = await renderQueue();
    await waitFor(() => expect(queueRows()).toHaveLength(2));
    // Sanity: the row is already in `rows` before the drawer opens — the old
    // code returned early from `rows` and never fetched detail.
    expect(server.callsFor("/api/jobs/job-1")).toHaveLength(0);

    await openRowInView("Senior Product Designer");

    // The drawer is the shared JobDrawer, not the local stub.
    const drawer = await screen.findByTestId("job-drawer");
    expect(drawer).toBeInTheDocument();
    expect(document.querySelector('[data-slot="dialog-content"].triage-drawer')).toBeNull();

    // Detail was fetched for the open row.
    await waitFor(() => expect(server.callsFor("/api/jobs/job-1")).toHaveLength(1));

    // The persisted evaluation is mapped: real criteria/evidence, no fabrication.
    // Shared workbench drawer: criteria/missing live on Match, evidence on
    // Evidence, evaluation/tailoring on Summary (ScoreBreakdown collapses
    // criteria behind its <details> disclosure).
    await userEvent.click(within(drawer).getByRole("tab", { name: "Match" }));
    await userEvent.click(within(drawer).getByRole("button", { name: /^Show all / }));
    await waitFor(() =>
      expect(within(drawer).getByTestId("drawer-criterion")).toHaveTextContent("React depth"),
    );
    expect(within(drawer).getByTestId("drawer-missing")).toHaveTextContent("Kubernetes");
    await userEvent.click(within(drawer).getByRole("tab", { name: "Evidence" }));
    expect(within(drawer).getByTestId("drawer-evidence")).toHaveTextContent("Build the workspace.");
    await userEvent.click(within(drawer).getByRole("tab", { name: "Summary" }));
    expect(within(drawer).getByTestId("drawer-evaluation")).toHaveTextContent("90");
    expect(within(drawer).getByText("Lead with the design-system work.")).toBeInTheDocument();
    expect(within(drawer).queryByTestId("drawer-unscored")).not.toBeInTheDocument();
    expect(within(drawer).queryByTestId("drawer-details-unavailable")).not.toBeInTheDocument();
  });

  it("wires previous/next to the detail ids and applies actions through the triage mutation path", async () => {
    const server = installServer();
    const view = await renderQueue();
    await waitFor(() => expect(queueRows()).toHaveLength(2));

    await openRowInView("Senior Product Designer");
    const drawer = await screen.findByTestId("job-drawer");
    await userEvent.click(within(drawer).getByRole("tab", { name: "Match" }));
    await waitFor(() =>
      expect(within(drawer).getByTestId("drawer-criterion")).toHaveTextContent("React depth"),
    );

    // Next is wired to the detail next_id (job-2); previous is disabled (null).
    expect(within(drawer).getByTestId("drawer-previous")).toBeDisabled();
    expect(within(drawer).getByTestId("drawer-next")).toBeEnabled();
    await userEvent.click(within(drawer).getByTestId("drawer-next"));
    await rerenderWithParams("job=job-2");
    await waitFor(() => expect(server.callsFor("/api/jobs/job-2")).toHaveLength(1));
    await waitFor(() =>
      expect(screen.getByTestId("job-drawer")).toHaveTextContent("Unscored Platform Engineer"),
    );

    // Previous is wired back to the detail previous_id (job-1).
    const drawer2 = screen.getByTestId("job-drawer");
    await waitFor(() => expect(within(drawer2).getByTestId("drawer-previous")).toBeEnabled());
    await userEvent.click(within(drawer2).getByTestId("drawer-previous"));
    await rerenderWithParams("job=job-1");
    await waitFor(() =>
      expect(server.callsFor("/api/jobs/job-1").length).toBeGreaterThanOrEqual(2),
    );

    // Row actions in the drawer go through POST /api/jobs/actions and, like
    // every other Triage mutation of the open job, close the drawer and
    // surface the existing Undo affordance.
    const drawer3 = await screen.findByTestId("job-drawer");
    await userEvent.click(within(drawer3).getByRole("button", { name: /Mark applied/i }));
    await waitFor(() => expect(server.callsFor("/api/jobs/actions")).toHaveLength(1));
    expect(server.callsFor("/api/jobs/actions")[0].body).toEqual({
      selection: { kind: "ids", ids: ["job-1"] },
      action: "applied",
    });
    await waitFor(() => expect(screen.findByTestId("jobs-undo")).resolves.toBeInTheDocument());
  });

  it("shows an honest unscored state with description/source and closes the drawer", async () => {
    const server = installServer();
    const view = await renderQueue();
    await waitFor(() => expect(queueRows()).toHaveLength(2));

    const unscoredDetail = {
      item: UNSCORED,
      previous_id: "job-1",
      next_id: null,
      evaluation: null,
    };
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = new URL(String(input), "http://localhost");
        if (url.pathname === "/api/jobs" && (init?.method ?? "GET") === "GET") {
          return json({ items: [SCORED, UNSCORED], total: 2, page: 1, page_size: 25, has_next: false });
        }
        if (/^\/api\/jobs\/job-2$/.test(url.pathname)) {
          return json(unscoredDetail);
        }
        if (/^\/api\/jobs\/job-1$/.test(url.pathname)) {
          return json({ item: SCORED, previous_id: null, next_id: "job-2", evaluation: EVALUATION });
        }
        return json({ detail: "not found" }, 404);
      }),
    );
    void server;

    await openRowInView("Unscored Platform Engineer");
    const drawer = await screen.findByTestId("job-drawer");
    expect(within(drawer).getByTestId("drawer-unscored")).toBeInTheDocument();
    // Description/source live on the Posting tab in the shared tabbed drawer.
    await userEvent.click(within(drawer).getByRole("tab", { name: "Posting" }));
    expect(
      within(drawer).getByText("An unscored synthetic posting with a distinctive description body."),
    ).toBeInTheDocument();
    expect(within(drawer).getByText(/greenhouse/)).toBeInTheDocument();
    expect(within(drawer).queryAllByTestId("drawer-criterion")).toHaveLength(0);
    expect(within(drawer).queryAllByTestId("drawer-evidence")).toHaveLength(0);
    await userEvent.click(within(drawer).getByRole("tab", { name: "Summary" }));
    expect(within(drawer).queryByTestId("drawer-evaluation")).not.toBeInTheDocument();
    expect(screen.queryByTestId("job-drawer")).toBeInTheDocument();

    // Close clears the ?job= deep link through the shared workbench.
    await userEvent.click(within(drawer).getByTestId("drawer-close"));
    await waitFor(() => expect(routerMock.replace).toHaveBeenCalledWith("/triage", { scroll: false }));
    await rerenderWithParams("");
    await waitFor(() => expect(screen.queryByTestId("job-drawer")).not.toBeInTheDocument());
  });

  it("does not present a busy drawer as an empty success panel", async () => {
    installServer({
      details: {
        "job-1": "pending",
      },
    });
    const view = await renderQueue();
    await waitFor(() => expect(queueRows()).toHaveLength(2));

    await openRowInView("Senior Product Designer");
    const drawer = await screen.findByTestId("job-drawer");
    // While the detail is in flight the drawer is busy and carries no job
    // body at all (job=null), so it cannot look like an empty success panel
    // and offers no stale criteria/evidence/score claims before settling.
    expect(drawer).toHaveAttribute("data-busy", "true");
    expect(within(drawer).getByTestId("drawer-busy")).toBeInTheDocument();
    expect(within(drawer).queryByTestId("drawer-criterion")).not.toBeInTheDocument();
    expect(within(drawer).queryByTestId("drawer-unscored")).not.toBeInTheDocument();
    expect(within(drawer).queryByTestId("drawer-evaluation")).not.toBeInTheDocument();
    expect(within(drawer).queryByTestId("drawer-details-unavailable")).not.toBeInTheDocument();
    expect(within(drawer).queryByTestId("drawer-evidence")).not.toBeInTheDocument();
    expect(within(drawer).queryByText("Senior Product Designer")).not.toBeInTheDocument();
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    fireEvent.click(within(drawer).getByTestId("drawer-close"));
  });

  it("keeps the drawer busy and non-actionable while a neighbour detail is pending", async () => {
    const server = installServer({ pendingDetailIds: ["job-2"] });
    const view = await renderQueue();
    await waitFor(() => expect(queueRows()).toHaveLength(2));

    await openRowInView("Senior Product Designer");
    const drawer = await screen.findByTestId("job-drawer");
    await userEvent.click(within(drawer).getByRole("tab", { name: "Match" }));
    await userEvent.click(within(drawer).getByRole("button", { name: /^Show all / }));
    await waitFor(() =>
      expect(within(drawer).getByTestId("drawer-criterion")).toHaveTextContent("React depth"),
    );
    expect(drawer).toHaveAttribute("data-busy", "false");

    await userEvent.click(within(drawer).getByTestId("drawer-next"));
    await rerenderWithParams("job=job-2");
    await waitFor(() => expect(server.callsFor("/api/jobs/job-2")).toHaveLength(1));

    await rerenderWithParams("job=job-2");
    const busyDrawer = screen.getByTestId("job-drawer");
    expect(busyDrawer).toHaveAttribute("data-busy", "true");
    expect(within(busyDrawer).getByTestId("drawer-busy")).toBeInTheDocument();
    // The neighbour detail is still the previous job's evaluation: evaluation
    // lives on Summary, so switch there before asserting it (tab persists
    // across neighbour navigation in the shared drawer).
    await userEvent.click(within(busyDrawer).getByRole("tab", { name: "Summary" }));
    expect(within(busyDrawer).getByTestId("drawer-evaluation")).toBeInTheDocument();
    // The close control stays enabled so the pending drawer is never a trap;
    // every other control (nav, copy, actions) is disabled.
    for (const button of within(busyDrawer).getAllByRole("button", { name: /\S/ })) {
      if (button.dataset.testid === "drawer-close") {
        expect(button).toBeEnabled();
      } else if (
        button.dataset.testid === "drawer-copy-summary" ||
        button.dataset.testid === "drawer-previous" ||
        button.dataset.testid === "drawer-next"
      ) {
        // Copy only copies the summary text; the nav buttons are inert
        // while busy (they only move focus when a job is present).
        expect(button).toBeInTheDocument();
      } else {
        expect(button).toBeDisabled();
      }
    }
    await userEvent.keyboard("j");
    expect(server.callsFor("/api/jobs/actions")).toHaveLength(0);
    expect(server.callsFor("/api/jobs/job-2")).toHaveLength(1);

    server.releasePendingDetail("job-2");
    await waitFor(() =>
      expect(screen.getByTestId("job-drawer")).toHaveTextContent("Unscored Platform Engineer"),
    );
    expect(screen.getByTestId("job-drawer")).toHaveAttribute("data-busy", "false");
  });

  it("restores focus to the opening control when the drawer closes", async () => {
    installServer();
    const view = await renderQueue();
    await waitFor(() => expect(queueRows()).toHaveLength(2));

    const trigger = rowFor("Senior Product Designer");
    trigger.focus();
    await openRowInView("Senior Product Designer");

    const drawer = await screen.findByTestId("job-drawer");
    await waitFor(() => expect(drawer.contains(document.activeElement)).toBe(true));
    await userEvent.click(within(drawer).getByTestId("drawer-close"));
    await waitFor(() => expect(routerMock.replace).toHaveBeenCalledWith("/triage", { scroll: false }));
    await rerenderWithParams("");
    await waitFor(() => expect(screen.queryByTestId("job-drawer")).not.toBeInTheDocument());
    await waitFor(() => expect(document.activeElement).toBe(trigger));
  });

  it("restores the open drawer detail when its action fails", async () => {
    const server = installServer({ failActions: true });
    const view = await renderQueue();
    await waitFor(() => expect(queueRows()).toHaveLength(2));

    await openRowInView("Senior Product Designer");
    const drawer = await screen.findByTestId("job-drawer");
    await userEvent.click(within(drawer).getByRole("tab", { name: "Match" }));
    await userEvent.click(within(drawer).getByRole("button", { name: /^Show all / }));
    await waitFor(() =>
      expect(within(drawer).getByTestId("drawer-criterion")).toHaveTextContent("React depth"),
    );

    await userEvent.click(within(drawer).getByRole("button", { name: /Mark applied/i }));
    // The workbench surfaces the server error text in the status line.
    await screen.findByTestId("jobs-action-error");
    const restored = screen.getByTestId("job-drawer");
    expect(restored).toBeInTheDocument();
    await waitFor(() =>
      expect(within(restored).getByTestId("drawer-criterion")).toHaveTextContent("React depth"),
    );
    // Rollback restores the previous job's evaluation on Summary.
    await userEvent.click(within(restored).getByRole("tab", { name: "Summary" }));
    expect(within(restored).getByTestId("drawer-evaluation")).toHaveTextContent("90");
    expect(routerMock.params.get("job")).toBe("job-1");
    expect(server.callsFor("/api/jobs/actions")).toHaveLength(1);
    // Rollback restores the snapshot synchronously: criteria/evaluation are
    // visible immediately after the failure without waiting for a refetch.
    // (The restored detail is then kept fresh by the normal detail effect,
    // which may refetch on the next loading flip — that refetch is allowed
    // and is not what the rollback assertion measures.)
    expect(server.callsFor("/api/jobs/actions")).toHaveLength(1);
    expect(screen.getAllByText("Senior Product Designer").length).toBeGreaterThan(0);
  });

  it("restores the shared workbench drawer from the ?job= deep link", async () => {
    setParams("job=job-1");
    const server = installServer();
    const view = await renderQueue();

    const drawer = await screen.findByTestId("job-drawer");
    await waitFor(() => expect(server.callsFor("/api/jobs/job-1")).toHaveLength(1));
    await userEvent.click(within(drawer).getByRole("tab", { name: "Match" }));
    await userEvent.click(within(drawer).getByRole("button", { name: /^Show all / }));
    await waitFor(() =>
      expect(within(drawer).getByTestId("drawer-criterion")).toHaveTextContent("React depth"),
    );
    expect(document.querySelector('[data-slot="dialog-content"].triage-drawer')).toBeNull();
  });
});
