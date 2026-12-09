import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const navigation = vi.hoisted(() => ({
  replace: vi.fn(),
  push: vi.fn(),
  params: new URLSearchParams(),
}));

vi.mock("next/navigation", () => ({
  usePathname: () => "/jobs",
  useRouter: () => navigation,
  useSearchParams: () => navigation.params,
}));

vi.mock("next/link", () => ({
  default: ({ href, children, ...props }: { href: string; children: React.ReactNode }) => (
    <a href={href} {...props}>
      {children}
    </a>
  ),
}));

import JobsPage, { JobsWorkbench } from "@/components/jobs-page";
import {
  JobsRequestError,
  getJobDetail,
  parseJobEvaluation,
  parseScoreResult,
  type JobPostingDTO,
} from "@/lib/jobs-api";

function posting(overrides: Partial<JobPostingDTO> & Pick<JobPostingDTO, "id" | "title">): JobPostingDTO {
  return {
    url: `https://boards.example.com/jobs/${overrides.id}`,
    attribution: "Northwind",
    source: "greenhouse",
    source_job_id: null,
    company: "Northwind",
    location: "Berlin, Germany",
    work_type: "remote",
    salary_min: 90000,
    salary_max: 110000,
    salary_currency: "EUR",
    salary_period: "year",
    keywords: ["react"],
    description: "Build the workspace.",
    posted_at: "2026-12-01T09:00:00Z",
    collected_at: "2026-12-02T06:30:00Z",
    first_seen_at: "2026-12-02T06:30:00Z",
    last_seen_at: "2026-12-07T06:30:00Z",
    action: "open",
    archived: false,
    score: 87,
    duplicate: null,
    ...overrides,
  };
}

const first = posting({ id: "j-1", title: "Senior Frontend Engineer" });
const second = posting({ id: "j-2", title: "Staff Platform Engineer", action: "saved" });

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

type Calls = {
  list: string[];
  selection: unknown[];
  actions: unknown[];
  undo: unknown[];
  detail: string[];
  score: string[];
};

const evaluationBody = {
  posting_id: "j-1",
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

const scoreBody = {
  ...evaluationBody,
  usage: {
    prompt_tokens: 100,
    completion_tokens: 40,
    total_tokens: 140,
    cost_usd: null,
    measured: true,
  },
  cost_usd: null,
  created_at: "2026-12-08T09:00:00Z",
};

function installFetch(
  options: {
    items?: JobPostingDTO[];
    total?: number;
    listError?: "network" | number;
    detail?: {
      item: JobPostingDTO;
      previous_id: string | null;
      next_id: string | null;
      evaluation?: unknown;
    } | "404";
    detailPendingId?: string;
    detailMap?: Record<
      string,
      | {
          item: JobPostingDTO;
          previous_id: string | null;
          next_id: string | null;
          evaluation?: unknown;
        }
      | "404"
    >;
    actionResult?: unknown;
    actionStatus?: number;
    undoStatus?: number;
    scoreResult?: unknown;
    scoreStatus?: number;
    scorePending?: boolean;
  } = {},
) {
  const calls: Calls = {
    list: [],
    selection: [],
    actions: [],
    undo: [],
    detail: [],
    score: [],
  };
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (url.endsWith("/account")) {
      return json({ role: "owner" });
    }
    if (/\/jobs\/[^/?]+\/score$/.test(url) && init?.method === "POST") {
      calls.score.push(url);
      if (options.scorePending) {
        return new Promise<Response>(() => undefined);
      }
      return json(
        options.scoreResult ?? scoreBody,
        options.scoreStatus ?? 200,
      );
    }
    if (url.endsWith("/jobs/selection") && init?.method === "POST") {
      calls.selection.push(JSON.parse(String(init.body)));
      return json({ token: "sel-token", expires_at: "2026-12-08T10:00:00Z" });
    }
    if (url.endsWith("/jobs/actions") && init?.method === "POST") {
      calls.actions.push(JSON.parse(String(init.body)));
      return json(
        options.actionResult ?? {
          previous: [{ action: "open", archived: false }],
          current: [{ action: "applied", archived: false }],
          undo_token: "undo-token",
          affected: 1,
        },
        options.actionStatus ?? 200,
      );
    }
    if (url.endsWith("/jobs/undo") && init?.method === "POST") {
      calls.undo.push(JSON.parse(String(init.body)));
      return json(
        {
          previous: [{ action: "applied", archived: false }],
          current: [{ action: "open", archived: false }],
          undo_token: null,
          affected: 1,
        },
        options.undoStatus ?? 200,
      );
    }
    if (/\/jobs\/[^/?]+(\?|$)/.test(url)) {
      calls.detail.push(url);
      if (options.detailPendingId && url.includes(`/jobs/${options.detailPendingId}`)) {
        return new Promise<Response>(() => undefined);
      }
      if (options.detailMap) {
        const match = Object.keys(options.detailMap).find((id) => url.includes(`/jobs/${id}`));
        if (match) {
          const entry = options.detailMap[match];
          return entry === "404" ? json({ detail: "Job not found" }, 404) : json(entry);
        }
      }
      if (options.detail === "404") {
        return json({ detail: "Job not found" }, 404);
      }
      return json(
        options.detail ?? { item: first, previous_id: null, next_id: "j-2" },
      );
    }
    if (/\/jobs(\?|$)/.test(url)) {
      calls.list.push(url);
      if (options.listError === "network") {
        throw new TypeError("fetch failed");
      }
      if (typeof options.listError === "number") {
        return json({ detail: "boom" }, options.listError);
      }
      const items = options.items ?? [first, second];
      const total = options.total ?? items.length;
      return json({
        items,
        total,
        page: 1,
        page_size: 20,
        has_next: total > items.length,
      });
    }
    return new Promise<Response>(() => undefined);
  });
  vi.stubGlobal("fetch", fetchMock);
  return calls;
}

beforeEach(() => {
  localStorage.clear();
  navigation.replace.mockReset();
  navigation.push.mockReset();
  navigation.params = new URLSearchParams();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

function renderPage() {
  return render(<JobsPage locale="en" />);
}

async function clickRowApplied(
  user: ReturnType<typeof userEvent.setup>,
  row: HTMLElement,
) {
  await user.click(within(row).getByRole("button", { name: "Actions" }));
  const menu = await screen.findByRole("menu");
  const item = within(menu).getByRole("menuitemcheckbox", {
    name: "Mark applied",
  });
  await user.click(item);
  await waitFor(() => expect(menu).not.toBeVisible());
}

describe("jobs page", () => {
  it("renders real list data and keeps the filter in the URL", async () => {
    const calls = installFetch();
    renderPage();

    expect(await screen.findByText("Senior Frontend Engineer")).toBeInTheDocument();
    expect(screen.getByText("Staff Platform Engineer")).toBeInTheDocument();
    expect(calls.list[0]).toContain("/jobs");
    expect(screen.queryByTestId("jobs-empty")).not.toBeInTheDocument();
  });

  it("requests sort and direction from the URL and keeps other params", async () => {
    navigation.params = new URLSearchParams("sort=posted&direction=asc&q=react");
    const calls = installFetch();
    renderPage();

    await screen.findByText("Senior Frontend Engineer");
    expect(calls.list[0]).toContain("q=react");
    expect(calls.list[0]).toContain("sort=posted");
    expect(calls.list[0]).toContain("direction=asc");
  });

  it("shows honest empty, error and offline states", async () => {
    const emptyCalls = installFetch({ items: [], total: 0 });
    const view = renderPage();
    expect(await screen.findByTestId("jobs-empty")).toBeInTheDocument();
    view.unmount();
    vi.unstubAllGlobals();

    installFetch({ listError: 500 });
    const errorView = renderPage();
    expect(await screen.findByTestId("jobs-error")).toBeInTheDocument();
    errorView.unmount();
    vi.unstubAllGlobals();

    installFetch({ listError: "network" });
    renderPage();
    expect(await screen.findByTestId("jobs-offline")).toBeInTheDocument();
    expect(emptyCalls.list.length).toBeGreaterThan(0);
  });

  it("applies a single action through the server and exposes a real Undo", async () => {
    const calls = installFetch();
    const user = userEvent.setup();
    renderPage();
    await screen.findByText("Senior Frontend Engineer");

    const row = screen
      .getByTestId("jobs-table")
      .querySelector('[data-job-id="j-1"]') as HTMLElement;
    await clickRowApplied(user, row);

    await waitFor(() => expect(calls.actions).toHaveLength(1));
    expect(calls.actions[0]).toEqual({
      selection: { kind: "ids", ids: ["j-1"] },
      action: "applied",
    });
    const status = await screen.findByTestId("jobs-action-status");
    expect(status).toBeInTheDocument();

    await user.click(screen.getByTestId("jobs-undo"));
    await waitFor(() => expect(calls.undo).toHaveLength(1));
    expect(calls.undo[0]).toEqual({ token: "undo-token" });
  });

  it("shows visible conflicts and errors instead of fake success", async () => {
    const calls = installFetch({ actionStatus: 500 });
    const user = userEvent.setup();
    const view = renderPage();
    await screen.findByText("Senior Frontend Engineer");
    const row = screen
      .getByTestId("jobs-table")
      .querySelector('[data-job-id="j-1"]') as HTMLElement;
    await clickRowApplied(user, row);
    expect(await screen.findByTestId("jobs-action-error")).toBeInTheDocument();
    expect(screen.queryByTestId("jobs-undo")).not.toBeInTheDocument();
    expect(calls.actions).toHaveLength(1);
    view.unmount();
    vi.unstubAllGlobals();

    installFetch({ undoStatus: 409 });
    const conflictView = renderPage();
    await screen.findByText("Senior Frontend Engineer");
    const conflictRow = screen
      .getByTestId("jobs-table")
      .querySelector('[data-job-id="j-1"]') as HTMLElement;
    await clickRowApplied(user, conflictRow);
    await screen.findByTestId("jobs-undo");
    await user.click(screen.getByTestId("jobs-undo"));
    const conflict = await screen.findByTestId("jobs-action-error");
    expect(conflict.textContent).toMatch(/conflicts with a newer update/i);
    conflictView.unmount();
  });

  it("mints an all-matching token from the current filter, never local ids", async () => {
    navigation.params = new URLSearchParams("q=react&sort=adjusted&direction=desc");
    const calls = installFetch({ total: 40 });
    const user = userEvent.setup();
    renderPage();
    await screen.findByText("Senior Frontend Engineer");

    await user.click(
      within(screen.getByTestId("jobs-table")).getByRole("checkbox", {
        name: "Select all rows",
      }),
    );
    await user.click(await screen.findByTestId("select-all-matching"));
    await waitFor(() => expect(calls.selection).toHaveLength(1));
    expect(calls.selection[0]).toEqual({
      filter: { q: "react", direction: "desc" },
    });

    await user.click(await screen.findByTestId("bulk-applied"));
    await waitFor(() => expect(calls.actions).toHaveLength(1));
    expect(calls.actions[0]).toEqual({
      selection: { kind: "all_matching", token: "sel-token" },
      action: "applied",
    });
  });

  it("loads an off-page detail with the current filter and follows neighbor ids", async () => {
    navigation.params = new URLSearchParams("job=j-1");
    const calls = installFetch({
      detail: { item: first, previous_id: null, next_id: "j-2" },
    });
    const user = userEvent.setup();
    renderPage();

    const drawer = await screen.findByRole("dialog");
    expect(within(drawer).getByText("Senior Frontend Engineer")).toBeInTheDocument();
    expect(calls.detail[0]).toContain("/jobs/j-1");
    await user.click(within(drawer).getByTestId("drawer-next"));
    expect(navigation.replace).toHaveBeenCalledWith("/jobs?job=j-2", { scroll: false });
  });

  it("reports detail failures without inventing a posting", async () => {
    navigation.params = new URLSearchParams("job=j-missing");
    installFetch({ detail: "404" });
    renderPage();
    expect(await screen.findByTestId("jobs-detail-error")).toBeInTheDocument();
    const shell = screen.getByRole("dialog");
    expect(shell.querySelectorAll("[data-job-action]")).toHaveLength(0);
    expect(within(shell).queryByText("Senior Frontend Engineer")).not.toBeInTheDocument();
  });

  it("switches presentation without losing the records", async () => {
    installFetch();
    const user = userEvent.setup();
    renderPage();
    await screen.findByText("Senior Frontend Engineer");
    await user.click(screen.getByTestId("presentation-cards"));
    expect(screen.getByTestId("jobs-cards")).toBeInTheDocument();
    expect(screen.getByText("Senior Frontend Engineer")).toBeInTheDocument();
  });
});

describe("jobs page final spec regressions", () => {
  it("drops direction only for a non-sortable canonical sort", async () => {
    navigation.params = new URLSearchParams("direction=asc");
    const calls = installFetch();
    const view = renderPage();
    await screen.findByText("Senior Frontend Engineer");
    // The default sort is sortable, so an explicit direction is honoured.
    expect(calls.list[0]).toContain("direction=asc");
    expect(calls.list[0]).not.toContain("sort=");

    view.unmount();
    vi.unstubAllGlobals();
    navigation.params = new URLSearchParams("sort=recent&direction=desc");
    const second = installFetch();
    renderPage();
    await screen.findByText("Senior Frontend Engineer");
    // "recent" is not a sortable token; the direction cannot apply.
    expect(second.list[0]).toContain("sort=recent");
    expect(second.list[0]).not.toContain("direction=");
  });

  it("does not refetch the list when only the drawer job param changes", async () => {
    const calls = installFetch();
    const view = renderPage();
    await screen.findByText("Senior Frontend Engineer");
    expect(calls.list).toHaveLength(1);

    navigation.params = new URLSearchParams("job=j-1");
    view.rerender(<JobsPage locale="en" />);
    await screen.findByRole("dialog");
    expect(calls.list).toHaveLength(1);
    expect(calls.detail).toHaveLength(1);
  });

  it("refreshes the open drawer detail after an action instead of leaving it stale", async () => {
    navigation.params = new URLSearchParams("job=j-1");
    const calls = installFetch();
    const user = userEvent.setup();
    renderPage();
    await screen.findByRole("dialog");
    expect(calls.detail).toHaveLength(1);

    const drawer = await screen.findByRole("dialog");
    await user.click(within(drawer).getByRole("button", { name: "Mark applied" }));
    await waitFor(() => expect(calls.detail.length).toBeGreaterThanOrEqual(2));
  });

  it("shows details-unavailable for a scored job instead of unscored claims", async () => {
    navigation.params = new URLSearchParams("job=j-1");
    installFetch();
    const user = userEvent.setup();
    renderPage();
    const drawer = await screen.findByRole("dialog");
    await user.click(within(drawer).getByRole("tab", { name: "Summary" }));
    expect(within(drawer).getByTestId("drawer-evaluation")).toHaveTextContent("87");
    expect(within(drawer).getByTestId("drawer-details-unavailable")).toBeInTheDocument();
    expect(within(drawer).queryByTestId("drawer-unscored")).not.toBeInTheDocument();
  });
});

describe("jobs nonblocking refresh and drawer continuity", () => {
  it("keeps the table, open drawer, focus and scroll mounted across an action reload", async () => {
    navigation.params = new URLSearchParams("job=j-1");
    const calls = installFetch();
    const user = userEvent.setup();
    renderPage();
    const drawer = await screen.findByRole("dialog");
    const table = screen.getByTestId("jobs-table");
    const viewport = screen.getByTestId("jobs-viewport");
    viewport.scrollTop = 120;
    const close = within(drawer).getByTestId("drawer-close");
    close.focus();

    await user.click(within(drawer).getByRole("button", { name: "Mark applied" }));
    await waitFor(() => expect(calls.actions).toHaveLength(1));
    await waitFor(() => expect(screen.queryByTestId("jobs-refreshing")).not.toBeInTheDocument());

    expect(screen.getByTestId("jobs-table")).toBe(table);
    expect(drawer.isConnected).toBe(true);
    expect(screen.queryByTestId("jobs-loading")).not.toBeInTheDocument();
    expect(drawer.contains(document.activeElement)).toBe(true);
    expect(screen.getByTestId("jobs-viewport").scrollTop).toBe(120);
  });

  it("keeps the same mounted modal with a busy state while a neighbour detail loads", async () => {
    navigation.params = new URLSearchParams("job=j-1");
    const calls = installFetch({ detailPendingId: "j-2" });
    const user = userEvent.setup();
    const view = renderPage();
    const drawer = await screen.findByRole("dialog");
    expect(drawer).toHaveAttribute("data-busy", "false");

    await user.click(within(drawer).getByTestId("drawer-next"));
    expect(navigation.replace).toHaveBeenCalledWith("/jobs?job=j-2", { scroll: false });
    navigation.params = new URLSearchParams("job=j-2");
    view.rerender(<JobsPage locale="en" />);
    await waitFor(() => expect(calls.detail.length).toBeGreaterThanOrEqual(2));
    const stillOpen = screen.getByRole("dialog");
    expect(stillOpen).toBe(drawer);
    expect(stillOpen).toHaveAttribute("data-busy", "true");
    expect(stillOpen).toHaveAttribute("aria-modal", "true");
    expect(within(stillOpen).getByText("Senior Frontend Engineer")).toBeInTheDocument();
    expect(within(stillOpen).getByTestId("drawer-busy")).toBeInTheDocument();
    for (const action of within(stillOpen).getAllByRole("button", { name: /Mark applied|Interview|Offer|Reject|Skip|Save|Mark open/ })) {
      expect(action).toBeDisabled();
    }
  });
});

describe("jobs drawer identity binding", () => {
  it("clears an unrelated retained detail and never offers stale actions on failure", async () => {
    navigation.params = new URLSearchParams("job=j-1");
    const detailA = { item: first, previous_id: null, next_id: null };
    installFetch({ detailMap: { "j-1": detailA, "j-missing": "404" } });
    const user = userEvent.setup();
    const view = renderPage();
    const drawer = await screen.findByRole("dialog");
    expect(within(drawer).getByText("Senior Frontend Engineer")).toBeInTheDocument();

    await user.click(within(drawer).getByTestId("drawer-close"));
    navigation.params = new URLSearchParams();
    view.rerender(<JobsPage locale="en" />);
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());

    navigation.params = new URLSearchParams("job=j-missing");
    view.rerender(<JobsPage locale="en" />);
    expect(await screen.findByTestId("jobs-detail-error")).toBeInTheDocument();
    const shell = screen.getByRole("dialog");
    expect(within(shell).queryByText("Senior Frontend Engineer")).not.toBeInTheDocument();
    expect(within(shell).queryByText("Northwind")).not.toBeInTheDocument();
    expect(within(shell).queryByText("Build the workspace.")).not.toBeInTheDocument();
    expect(shell.querySelectorAll("[data-job-action]")).toHaveLength(0);
    expect(within(shell).queryByTestId("drawer-busy")).not.toBeInTheDocument();
  });
});

describe("jobs scoring API contract", () => {
  it("parses a strict ScoreResult and refuses incomplete criteria or usage", () => {
    const parsed = parseScoreResult(scoreBody);
    expect(parsed.posting_id).toBe("j-1");
    expect(parsed.score).toBe(90);
    expect(parsed.raw_score).toBe(95);
    expect(parsed.freshness).toBe(70);
    expect(parsed.criteria[0]).toEqual({
      name: "React depth",
      met: true,
      note: "Six years shipped in production.",
    });
    expect(parsed.evidence[0]).toEqual({ source: "posting", quote: "Build the workspace." });
    expect(parsed.usage.total_tokens).toBe(140);

    expect(() =>
      parseScoreResult({ ...scoreBody, criteria: [{ name: "React depth" }] }),
    ).toThrow(JobsRequestError);
    expect(() => parseScoreResult({ ...scoreBody, usage: undefined })).toThrow(
      JobsRequestError,
    );
    expect(() =>
      parseScoreResult({ ...scoreBody, evidence: [{ source: "cv", quote: "x" }] }),
    ).toThrow(JobsRequestError);
  });

  it("parses a job evaluation and rejects a malformed one", () => {
    const evaluation = parseJobEvaluation(evaluationBody);
    expect(evaluation.score).toBe(90);
    expect(evaluation.missing_requirements).toEqual(["Kubernetes"]);
    expect(() =>
      parseJobEvaluation({ ...evaluationBody, freshness: "high" }),
    ).toThrow(JobsRequestError);
  });

  it("returns the real evaluation from getJobDetail and null when unscored", async () => {
    installFetch({
      detail: { item: first, previous_id: null, next_id: null, evaluation: evaluationBody },
    });
    const detail = await getJobDetail("j-1", {});
    expect(detail.evaluation?.score).toBe(90);
    expect(detail.evaluation?.tailoring).toBe("Lead with the design-system work.");

    vi.unstubAllGlobals();
    installFetch({ detail: { item: first, previous_id: null, next_id: null, evaluation: null } });
    const unscored = await getJobDetail("j-1", {});
    expect(unscored.evaluation).toBeNull();

    vi.unstubAllGlobals();
    installFetch({
      detail: {
        item: first,
        previous_id: null,
        next_id: null,
        evaluation: { ...evaluationBody, criteria: "none" },
      },
    });
    await expect(getJobDetail("j-1", {})).rejects.toBeInstanceOf(JobsRequestError);
  });
});

describe("jobs scoring flow", () => {
  it("shows a real evaluation instead of details-unavailable", async () => {
    navigation.params = new URLSearchParams("job=j-1");
    installFetch({
      detail: { item: first, previous_id: null, next_id: null, evaluation: evaluationBody },
    });
    renderPage();
    const user = userEvent.setup();
    const drawer = await screen.findByRole("dialog");
    expect(within(drawer).queryByTestId("drawer-details-unavailable")).not.toBeInTheDocument();
    await user.click(within(drawer).getByRole("tab", { name: "Match" }));
    expect(within(drawer).getByTestId("drawer-criterion")).toHaveTextContent("React depth");
    await user.click(within(drawer).getByRole("tab", { name: "Evidence" }));
    expect(within(drawer).getByTestId("drawer-evidence")).toHaveTextContent("Build the workspace.");
    await user.click(within(drawer).getByRole("tab", { name: "Match" }));
    expect(within(drawer).getByTestId("drawer-missing")).toHaveTextContent("Kubernetes");
    await user.click(within(drawer).getByRole("tab", { name: "Summary" }));
    expect(within(drawer).getByText("Lead with the design-system work.")).toBeInTheDocument();
    expect(within(drawer).queryByTestId("drawer-unscored")).not.toBeInTheDocument();
  });

  it("scores the current posting through the real endpoint and updates the drawer", async () => {
    navigation.params = new URLSearchParams("job=j-1");
    const calls = installFetch();
    const user = userEvent.setup();
    renderPage();
    const drawer = await screen.findByRole("dialog");
    await user.click(within(drawer).getByRole("tab", { name: "Summary" }));
    expect(within(drawer).getByTestId("drawer-evaluation")).toHaveTextContent("87");

    await user.click(within(drawer).getByTestId("drawer-score"));
    await waitFor(() => expect(calls.score).toHaveLength(1));
    expect(calls.score[0]).toMatch(/\/jobs\/j-1\/score$/);

    expect(within(drawer).getByTestId("drawer-raw-score")).toHaveTextContent("95");
    expect(within(drawer).getByTestId("drawer-freshness")).toHaveTextContent("70");
    expect(await within(drawer).findByTestId("drawer-evaluation")).toHaveTextContent("90");
    await user.click(within(drawer).getByRole("tab", { name: "Match" }));
    expect(await within(drawer).findByTestId("drawer-criterion")).toHaveTextContent(
      "React depth",
    );
    expect(within(drawer).getByTestId("drawer-missing")).toHaveTextContent("Kubernetes");
    expect(within(drawer).queryByTestId("drawer-score-error")).not.toBeInTheDocument();
    await user.click(within(drawer).getByRole("tab", { name: "Summary" }));
    const rescore = within(drawer).getByTestId("drawer-score");
    expect(rescore).toBeEnabled();
    expect(rescore).toHaveAccessibleName("Rescore");
  });

  it("guards duplicate clicks with one call and one busy label", async () => {
    navigation.params = new URLSearchParams("job=j-1");
    const calls = installFetch({ scorePending: true });
    const user = userEvent.setup();
    renderPage();
    const drawer = await screen.findByRole("dialog");
    const button = within(drawer).getByTestId("drawer-score");

    await user.click(button);
    await user.click(button);
    await waitFor(() => expect(calls.score).toHaveLength(1));
    expect(within(drawer).getByTestId("drawer-score")).toBeDisabled();
    expect(within(drawer).getByTestId("drawer-score")).toHaveTextContent("Scoring…");
  });

  it("shows an honest missing-model error and never invents a score", async () => {
    navigation.params = new URLSearchParams("job=j-1");
    const calls = installFetch({
      scoreStatus: 422,
      scoreResult: { detail: "no model provider is configured" },
    });
    const user = userEvent.setup();
    renderPage();
    const drawer = await screen.findByRole("dialog");

    await user.click(within(drawer).getByTestId("drawer-score"));
    await waitFor(() => expect(calls.score).toHaveLength(1));

    const error = await within(drawer).findByTestId("drawer-score-error");
    expect(error).toHaveTextContent(/no model/i);
    expect(within(drawer).getByTestId("drawer-evaluation")).toHaveTextContent("87");
    expect(within(drawer).getByTestId("drawer-score")).toBeEnabled();
    expect(within(drawer).queryByTestId("drawer-criterion")).not.toBeInTheDocument();
  });
});

describe("shared jobs workbench consolidation", () => {
  it("pins a filter view from the route and switches it inside the same table", async () => {
    navigation.params = new URLSearchParams();
    const calls = installFetch();
    const user = userEvent.setup();
    render(<JobsWorkbench locale="en" basePath="/triage" initialView="review" rootPath="/jobs" />);

    await screen.findByText("Senior Frontend Engineer");
    expect(screen.getByTestId("jobs-table")).toBeInTheDocument();
    expect(calls.list[0]).toContain("archived=false");
    expect(calls.list[0]).toContain("action=open");

    await user.click(screen.getByRole("tab", { name: "Applied" }));
    expect(navigation.replace).toHaveBeenCalledWith("/triage?view=applied", { scroll: false });
  });

  it("keeps the canonical /jobs route on an unfiltered default view", async () => {
    navigation.params = new URLSearchParams();
    const calls = installFetch();
    render(<JobsWorkbench locale="en" basePath="/jobs" initialView="all" rootPath="/jobs" />);

    await screen.findByText("Senior Frontend Engineer");
    expect(screen.getByTestId("jobs-table")).toBeInTheDocument();
    expect(calls.list[0]).not.toContain("archived=false");
    expect(calls.list[0]).not.toContain("action=open");
  });
});
