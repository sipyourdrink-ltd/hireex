import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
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
import drawerCopy from "@/messages/lanes/drawer.json";
import { evidence, requirement } from "./fixtures/review-jobs";
import { formatDate } from "@/i18n";
import { ExperienceProvider } from "@/lib/use-experience";
import {
  JobsRequestError,
  getJobDetail,
  parseJobEvaluation,
  parseScoreResult,
  type JobPostingDTO,
  type PublicJobCard,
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
const demoCatalog = Array.from({ length: 100 }, (_, index) => posting({
  id: `example-${String(index).padStart(2, "0")}`, source: "demo-seed", title: `Example role ${index}`, score: null,
  work_type: (["remote", "onsite", "hybrid"] as const)[index % 3],
}));

function visibleIds() {
  return Array.from(screen.getByTestId("jobs-table").querySelectorAll<HTMLElement>("[data-job-id]"),
    (row) => row.dataset.jobId!);
}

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
    demoStatus?: Response | Promise<Response>;
    experienceMode?: "guided" | "standard" | "power";
    items?: JobPostingDTO[];
    itemsByPage?: Record<number, JobPostingDTO[]>;
    total?: number;
    listError?: "network" | number;
    detail?: {
      item: JobPostingDTO;
      previous_id: string | null;
      next_id: string | null;
      evaluation?: unknown;
      public_check?: PublicJobCard;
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
    selectionReply?: Promise<Response>;
    actionResult?: unknown;
    actionStatus?: number;
    undoStatus?: number;
    scoreResult?: unknown;
    scoreStatus?: number;
    scorePending?: boolean;
    profile?: () => Response | Promise<Response>;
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
    if (url.endsWith("/demo/status")) return (await (options.demoStatus ?? json({}, 404))).clone();
    if (url.endsWith("/evidence")) return json({ profile_version: 2, requirements: [requirement], links: [evidence] });
    if (url.endsWith("/settings/profile")) return options.profile ? options.profile() : json({ version: 1, profile: { headline: "Synthetic engineer" } });
    if (url.endsWith("/settings") && options.experienceMode) {
      return json({ experience_mode: options.experienceMode, auto_pipeline: false });
    }
    if (url.endsWith("/account")) {
      return json({ role: options.demoStatus ? "member" : "owner" });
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
      if (options.selectionReply) return options.selectionReply;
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
      const page = Number(new URL(url, "http://localhost").searchParams.get("page") ?? 1);
      const items = options.itemsByPage?.[page] ?? options.items ?? [first, second];
      const total = options.total ?? items.length;
      return json({
        items,
        total,
        page,
        page_size: 20,
        has_next: options.itemsByPage ? Boolean(options.itemsByPage[page + 1]) : total > items.length,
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
  await user.click(within(row).getByRole("button", { name: /^Actions: / }));
  const menu = await screen.findByRole("menu");
  const item = within(menu).getByRole("menuitemradio", {
    name: "Mark applied",
  });
  await user.click(item);
  await waitFor(() => expect(menu).not.toBeVisible());
}

describe("jobs page", () => {
  it("mixes all 100 examples across five local pages and reshuffles without an API call", async () => {
    const calls = installFetch({ demoStatus: json({ available: true }), items: demoCatalog });
    const user = userEvent.setup();
    const view = renderPage();
    const shuffle = await screen.findByRole("button", { name: "Shuffle examples" });
    const request = new URL(calls.list.at(-1)!, "http://localhost");
    expect(request.searchParams.get("source")).toBe("demo-seed");
    expect(request.searchParams.get("page_size")).toBe("100");
    const before = visibleIds();
    expect(before).toHaveLength(20);
    expect(screen.getByTestId("jobs-table").querySelector('[aria-sort="descending"]')).toBeNull();
    const requests = vi.mocked(fetch).mock.calls.length;
    shuffle.focus();
    await user.keyboard("{Enter}");
    expect(shuffle).toHaveFocus();
    const after = visibleIds();
    expect(after).toHaveLength(20);
    expect(after.some((id) => before.includes(id))).toBe(false);
    expect(navigation.replace).not.toHaveBeenCalled();
    const seen = new Set(after);
    for (let page = 2; page <= 5; page++) {
      await user.click(screen.getByRole("button", { name: "Next page" }));
      navigation.params = new URL(navigation.replace.mock.calls.at(-1)![0], "http://localhost").searchParams;
      expect(navigation.params.get("page")).toBe(String(page));
      view.rerender(<JobsPage locale="en" />);
      const ids = visibleIds();
      expect(ids).toHaveLength(20);
      expect(new Set(demoCatalog.filter((job) => ids.includes(job.id)).map((job) => job.work_type)).size).toBe(3);
      ids.forEach((id) => seen.add(id));
    }
    expect(screen.getByRole("button", { name: "Next page" })).toBeDisabled();
    expect(seen).toEqual(new Set(demoCatalog.map((job) => job.id)));
    navigation.params = new URLSearchParams();
    view.rerender(<JobsPage locale="en" />);
    expect(visibleIds()).toEqual(after);
    expect(vi.mocked(fetch)).toHaveBeenCalledTimes(requests);
  });

  it("keeps the mixed order and restores keyboard focus across a drawer page boundary", async () => {
    const detailMap = Object.fromEntries(demoCatalog.map((item) =>
      [item.id, { item, previous_id: null, next_id: null }]));
    const calls = installFetch({ demoStatus: json({ available: true }), items: demoCatalog, detailMap });
    const user = userEvent.setup();
    const view = renderPage();
    const shuffle = await screen.findByRole("button", { name: "Shuffle examples" });
    const rows = () => screen.getByTestId("jobs-table").querySelectorAll<HTMLElement>("[data-job-id]");
    const firstPage = visibleIds();
    const lists = calls.list.length;
    navigation.params = new URLSearchParams("page=2");
    view.rerender(<JobsPage locale="en" />);
    const nextId = visibleIds()[0];
    const selected = firstPage[19];
    navigation.params = new URLSearchParams();
    view.rerender(<JobsPage locale="en" />);
    rows()[0].focus();
    await user.keyboard("{End}{Enter}");
    navigation.params = new URL(navigation.replace.mock.calls.at(-1)![0], "http://localhost").searchParams;
    expect(navigation.params.get("job")).toBe(selected);
    view.rerender(<JobsPage locale="en" />);
    const dialog = await screen.findByRole("dialog");
    await within(dialog).findByText(detailMap[selected].item.title);
    expect(shuffle).toBeDisabled();
    fireEvent.click(shuffle);
    expect(visibleIds()).toEqual(firstPage);
    fireEvent.keyDown(dialog, { key: "j" });
    const params = new URL(navigation.replace.mock.calls.at(-1)![0], "http://localhost").searchParams;
    expect(params.get("job")).toBe(nextId);
    expect(params.get("page")).toBe("2");
    navigation.params = params;
    view.rerender(<JobsPage locale="en" />);
    await within(dialog).findByText(detailMap[nextId].item.title);
    await user.keyboard("{Escape}");
    navigation.params = new URL(navigation.replace.mock.calls.at(-1)![0], "http://localhost").searchParams;
    view.rerender(<JobsPage locale="en" />);
    await waitFor(() => expect(rows()[0]).toHaveFocus());
    expect(rows()[0]).toHaveAttribute("tabindex", "0");
    expect(rows()[19]).toHaveAttribute("tabindex", "-1");
    await user.keyboard("{ArrowDown}");
    expect(rows()[1]).toHaveFocus();
    expect(calls.list).toHaveLength(lists);
    expect(calls.actions).toEqual([]);
  });

  it.each(["q=Example", "work_type=remote", "view=saved", "sort=adjusted", "sort=posted&direction=asc"])(
    "keeps the server order and paging in the demo with %s", async (query) => {
      navigation.params = new URLSearchParams(query);
      const items = demoCatalog.slice(0, 3);
      const calls = installFetch({ demoStatus: json({ available: true }), items });
      renderPage();
      await screen.findByText(/Read-only demo/);
      await screen.findByText(items[0].title);
      expect(visibleIds()).toEqual(items.map((job) => job.id));
      expect(screen.queryByRole("button", { name: "Shuffle examples" })).toBeNull();
      expect(calls.list).toHaveLength(1);
      expect(calls.list[0]).not.toContain("page_size=100");
    },
  );

  it("preserves server pagination when a demo deployment has extra rows", async () => {
    const calls = installFetch({ demoStatus: json({ available: true }), items: demoCatalog.slice(0, 20), total: 101 });
    renderPage();
    await waitFor(() => expect(calls.list.some((url) => url.includes("page_size=100"))).toBe(true));
    await waitFor(() => expect(calls.list.at(-1)).not.toContain("page_size=100"));
    expect(await screen.findByRole("button", { name: "Next page" })).toBeEnabled();
    expect(screen.queryByRole("button", { name: "Shuffle examples" })).toBeNull();
  });

  it.each([["ru", "Перемешать вакансии"], ["he", "ערבוב הדוגמאות"]] as const)(
    "localizes the read-only demo shuffle in %s", async (locale, label) => {
      installFetch({ demoStatus: json({ available: true }), items: demoCatalog.slice(0, 3) });
      render(<JobsPage locale={locale} />);
      expect(await screen.findByRole("button", { name: label })).toBeEnabled();
      expect(screen.queryByRole("checkbox")).toBeNull();
    },
  );

  it.each([
    ["en", "Read-only demo", "Install for free"],
    ["ru", "Демо только для просмотра", "Установить бесплатно"],
    ["he", "הדמו מיועד לצפייה בלבד", "התקנה בחינם"],
  ] as const)("keeps the demo list and details read-only in %s", async (locale, text, install) => {
    const paragraphs = [
      "Fictional job for the Hireex demo. Software · Senior · Full-time.",
      "Build the workspace with keyboard access across all screens.",
      "Ask before applying — How often does the team test the interface?",
    ];
    const item = { ...first, company: "Fjord Example", source: "demo-seed", score: null,
      url: "https://boards.example.test/demo/fictional", description: paragraphs.join("\n\n"),
      attribution: "Synthetic demo feed" };
    installFetch({ demoStatus: json({ available: true }), items: [item],
      detail: { item, previous_id: null, next_id: "j-2", public_check: {
        status: "unknown", last_checked: null, fields: { work_mode: "remote" }, conflicts: {},
        sources: [{ field: "work_mode", quote: "Fully remote", source: item.url,
          observed_at: item.collected_at, kind: "listing", fresh: false }],
      } } });
    const user = userEvent.setup();
    const view = render(<JobsPage locale={locale} />);
    const title = await screen.findByRole("button", { name: item.title });
    expect(screen.queryByTestId("job-actions-j-1")).not.toBeInTheDocument();
    expect(screen.queryByTestId("pipeline-player")).not.toBeInTheDocument();
    expect(screen.getByText(text, { exact: false })).toBeVisible();
    expect(screen.getByRole("link", { name: install })).toHaveAttribute("href", "https://hireex.ai/#setup");
    expect(screen.getByRole("searchbox")).toBeEnabled();
    expect(within(screen.getByTestId("jobs-table")).queryByRole("checkbox")).not.toBeInTheDocument();
    expect(document.getElementById("saved-view-name")).toBeNull();
    fireEvent.keyDown(title.closest("[data-job-id]")!, { key: " " });
    expect(screen.queryByTestId("bulk-bar")).not.toBeInTheDocument();

    await user.click(title);
    expect(navigation.replace).toHaveBeenCalledWith(expect.stringContaining("job=j-1"), { scroll: false });
    navigation.params = new URLSearchParams("job=j-1");
    view.rerender(<JobsPage locale={locale} />);
    const drawer = await screen.findByRole("dialog");
    expect(await within(drawer).findByText(text, { exact: false })).toBeVisible();
    expect(within(drawer).getByRole("tab", { name: drawerCopy[locale]["drawer.tabs.posting"] }))
      .toHaveAttribute("aria-selected", "true");
    expect(within(drawer).getAllByRole("tab")).toHaveLength(2);
    const article = within(drawer).getByRole("article");
    for (const paragraph of paragraphs) expect(within(article).getByText(paragraph)).toBeVisible();
    expect(within(article).getByText(item.attribution)).toBeVisible();
    expect(drawer.querySelector("[data-open-original], a[href*='example.test']")).toBeNull();
    expect(within(drawer).queryByTestId("drawer-copy-summary")).toBeNull();
    expect(within(drawer).queryByTestId("drawer-unscored")).toBeNull();
    expect(within(drawer).getByRole("link", { name: install })).toHaveAttribute("href", "https://hireex.ai/#setup");
    expect(drawer.querySelector("[data-job-action], .jobs-reply")).toBeNull();
    expect(within(drawer).queryByTestId("jobs-edit-note")).not.toBeInTheDocument();
    expect(within(drawer).queryByTestId("drawer-score")).not.toBeInTheDocument();
    for (const key of "nasioru") fireEvent.keyDown(drawer, { key });
    await user.click(within(drawer).getByRole("tab", { name: drawerCopy[locale]["drawer.tabs.evidence"] }));
    expect(within(drawer).getByText("Fully remote")).toBeInTheDocument();
    expect(drawer.querySelector("a[href*='example.test']")).toBeNull();
    const links = await within(drawer).findByTestId("requirement-evidence");
    expect(await within(links).findByText(evidence.source_label)).toBeVisible();
    expect(within(links).queryByRole("button")).not.toBeInTheDocument();
    fireEvent.keyDown(drawer, { key: "j" });
    expect(navigation.replace).toHaveBeenLastCalledWith(expect.stringContaining("job=j-2"), { scroll: false });
    await user.keyboard("{Escape}");
    expect(navigation.replace).toHaveBeenLastCalledWith(expect.not.stringContaining("job="), { scroll: false });
    expect(vi.mocked(fetch).mock.calls.filter(([, init]) => (init?.method ?? "GET") !== "GET")).toEqual([]);
  });

  it("waits for demo status and keeps editing available to ordinary members", async () => {
    let resolve!: (response: Response) => void;
    const demoStatus = new Promise<Response>((done) => { resolve = done; });
    const calls = installFetch({ demoStatus });
    renderPage();
    await screen.findByText(first.title);
    expect(screen.queryByTestId("job-actions-j-1")).not.toBeInTheDocument();
    await act(async () => resolve(json({}, 404)));
    expect(screen.getByTestId("pipeline-player")).toBeInTheDocument();
    await userEvent.setup().click(await screen.findByRole("button", { name: `Save: ${first.title}` }));
    expect(calls.actions).toEqual([{ action: "saved", selection: { kind: "ids", ids: ["j-1"] } }]);
  });

  it("keeps jobs readable without advertising a demo if the status check fails", async () => {
    installFetch({ demoStatus: json({}, 503) });
    renderPage();
    expect(await screen.findByText(first.title)).toBeVisible();
    expect(screen.getByText(/Reload to try again/)).toBeVisible();
    expect(screen.queryByTestId("job-actions-j-1")).not.toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Install for free" })).not.toBeInTheDocument();
  });

  it("renders real list data and keeps the filter in the URL", async () => {
    const calls = installFetch();
    renderPage();

    expect(await screen.findByText("Senior Frontend Engineer")).toBeInTheDocument();
    expect(screen.getByText("Staff Platform Engineer")).toBeInTheDocument();
    expect(calls.list[0]).toContain("/jobs");
    expect(calls.list[0]).not.toContain("page_size=100");
    expect(screen.queryByRole("button", { name: "Shuffle examples" })).toBeNull();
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

  it.each([
    ["en", "Dismiss", "Check the current status"],
    ["ru", "Скрыть", "Проверьте текущий статус"],
    ["he", "הסתרה", "בדקו את המצב הנוכחי"],
  ] as const)("returns focus to Save after dismissing a localized failure in %s", async (locale, dismiss, guidance) => {
    const calls = installFetch({ actionStatus: 503, actionResult: { detail: "fixture_unavailable" } });
    const user = userEvent.setup();
    render(<JobsPage locale={locale} />);
    const actions = await screen.findByTestId("job-actions-j-1");
    const save = actions.querySelector<HTMLButtonElement>('[data-quick-action="saved"]')!;
    await user.click(save);

    const error = await screen.findByTestId("jobs-action-error");
    expect(error).toHaveAttribute("role", "alert");
    expect.soft(error).toHaveTextContent(guidance);
    expect.soft(error).not.toHaveTextContent("fixture_unavailable");
    expect(save).toHaveAttribute("aria-pressed", "false");
    await user.click(within(error).getByRole("button", { name: dismiss }));
    expect(screen.queryByTestId("jobs-action-error")).not.toBeInTheDocument();
    expect(save).toHaveFocus();
    expect(calls.actions).toEqual([{ action: "saved", selection: { kind: "ids", ids: ["j-1"] } }]);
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

  it.each(["issued", "in flight"])("rejects only remaining explicit rows after deselection with token %s", async (phase) => {
    let release!: (reply: Response) => void;
    const selectionReply = new Promise<Response>((resolve) => { release = resolve; });
    const calls = installFetch({ total: 40, selectionReply });
    const user = userEvent.setup();
    renderPage();
    const table = within(await screen.findByTestId("jobs-table"));
    await user.click(table.getByRole("checkbox", { name: "Select all rows" }));
    await user.click(await screen.findByTestId("select-all-matching"));
    expect(calls.selection).toHaveLength(1);
    const deliver = () => act(async () => {
      release(json({ token: "sel-token", expires_at: "2026-12-08T10:00:00Z" }));
      await selectionReply;
    });
    if (phase === "issued") {
      await deliver();
      await screen.findByTestId("clear-all-matching");
    }
    await user.click(table.getByRole("checkbox", { name: /Senior Frontend Engineer/ }));
    if (phase === "in flight") await deliver();
    await user.click(screen.getByTestId("bulk-rejected"));
    await waitFor(() => expect(calls.actions).toEqual([
      { selection: { kind: "ids", ids: ["j-2"] }, action: "rejected" },
    ]));
  });

  it("does not revive an obsolete all-matching response after filter navigation", async () => {
    let release!: (reply: Response) => void;
    const selectionReply = new Promise<Response>((resolve) => { release = resolve; });
    const calls = installFetch({ total: 40, selectionReply });
    const user = userEvent.setup();
    const view = renderPage();
    const table = within(await screen.findByTestId("jobs-table"));
    await user.click(table.getByRole("checkbox", { name: "Select all rows" }));
    await user.click(await screen.findByTestId("select-all-matching"));
    expect(calls.selection).toHaveLength(1);
    navigation.params = new URLSearchParams("q=platform");
    view.rerender(<JobsPage locale="en" />);
    await screen.findByTestId("jobs-table");
    await act(async () => {
      release(json({ token: "old-filter", expires_at: "2026-12-08T10:00:00Z" }));
      await selectionReply;
    });
    navigation.params = new URLSearchParams();
    view.rerender(<JobsPage locale="en" />);
    await screen.findByTestId("jobs-table");
    expect(screen.queryByTestId("bulk-bar")).not.toBeInTheDocument();
    expect(calls.actions).toEqual([]);
  });

  it.each(["both", "remove first", "remove second"])(
    "keeps explicit selection across actual Next/Previous navigation (%s)",
    async (mode) => {
      const calls = installFetch({ itemsByPage: { 1: [first], 2: [second] }, total: 2 });
      const user = userEvent.setup();
      const view = renderPage();
      const checkbox = (id: string) => within(
        screen.getByTestId("jobs-table").querySelector('[data-job-id="' + id + '"]') as HTMLElement,
      ).getByRole("checkbox");
      async function navigate(label: string, title: string) {
        await user.click(screen.getByRole("button", { name: label }));
        const href = navigation.replace.mock.calls.at(-1)?.[0] as string;
        navigation.params = new URL(href, "http://localhost").searchParams;
        view.rerender(<JobsPage locale="en" />);
        await screen.findByText(title);
      }
      await screen.findByText(first.title);
      await user.click(checkbox(first.id));
      await navigate("Next page", second.title);
      expect(checkbox(second.id)).not.toBeChecked();
      await user.click(checkbox(second.id));
      await navigate("Previous page", first.title);
      expect(checkbox(first.id)).toBeChecked();
      if (mode === "remove first") await user.click(checkbox(first.id));
      if (mode === "remove second") {
        await navigate("Next page", second.title);
        expect(checkbox(second.id)).toBeChecked();
        await user.click(checkbox(second.id));
      }
      await user.click(screen.getByTestId("bulk-rejected"));
      await waitFor(() => expect(calls.actions).toHaveLength(1));
      const ids = mode === "both" ? [first.id, second.id] : mode === "remove first" ? [second.id] : [first.id];
      expect(calls.actions[0]).toEqual({
        selection: { kind: "ids", ids: expect.arrayContaining(ids) },
        action: "rejected",
      });
      expect((calls.actions[0] as { selection: { ids: string[] } }).selection.ids).toHaveLength(ids.length);
    },
  );

  it("page checkbox preserves off-page rows and real filters clear selection", async () => {
    installFetch({ itemsByPage: { 1: [first], 2: [second] }, total: 2 });
    const user = userEvent.setup();
    const view = renderPage();
    await screen.findByText(first.title);
    const header = () => within(screen.getByTestId("jobs-table")).getByRole("checkbox", { name: "Select all rows" });
    const navigate = async (label: string, title: string) => {
      await user.click(screen.getByRole("button", { name: label }));
      navigation.params = new URL(navigation.replace.mock.calls.at(-1)?.[0] as string, "http://localhost").searchParams;
      view.rerender(<JobsPage locale="en" />);
      await screen.findByText(title);
    };
    await user.click(header());
    await navigate("Next page", second.title);
    expect(header()).toHaveAttribute("aria-checked", "false");
    await user.click(header());
    await user.click(header());
    await navigate("Previous page", first.title);
    expect(header()).toHaveAttribute("aria-checked", "true");
    navigation.params = new URLSearchParams("q=other");
    view.rerender(<JobsPage locale="en" />);
    await screen.findByText(first.title);
    expect(header()).toHaveAttribute("aria-checked", "false");
    expect(screen.queryByTestId("bulk-bar")).not.toBeInTheDocument();
  });

  it.each([
    ["posted_from", "1700000000"], ["collected_from", "1700000000"],
    ["posted_from", "1700000000000"], ["collected_from", "1700000000000"],
    ["posted_from", "2023-11-14T22:13:20Z"], ["collected_from", "2023-11-14T22:13:20Z"],
  ])("renders and removes %s URL dates (%s)", async (field, value) => {
    navigation.params = new URLSearchParams({ [field]: value });
    installFetch();
    const user = userEvent.setup();
    renderPage();
    await screen.findByText(first.title);
    const region = screen.getByRole("region", { name: "Active filters" });
    expect(region).toHaveTextContent(formatDate("en", new Date(1700000000 * 1000), { day: "numeric", month: "short", year: "numeric" }));
    await user.click(within(region).getByRole("button", { name: /^Clear:/ }));
    const href = navigation.replace.mock.calls.at(-1)?.[0] as string;
    expect(new URL(href, "http://localhost").searchParams.has(field)).toBe(false);
  });

  it("keeps a query-wide token across pages but demotes to explicit IDs on deselection", async () => {
    const calls = installFetch({ itemsByPage: { 1: [first], 2: [second] }, total: 2 });
    const user = userEvent.setup();
    const view = renderPage();
    await screen.findByText(first.title);
    await user.click(within(screen.getByTestId("jobs-table")).getByRole("checkbox", { name: "Select all rows" }));
    await user.click(screen.getByTestId("select-all-matching"));
    await screen.findByTestId("clear-all-matching");
    await user.click(screen.getByRole("button", { name: "Next page" }));
    navigation.params = new URL(navigation.replace.mock.calls.at(-1)?.[0] as string, "http://localhost").searchParams;
    view.rerender(<JobsPage locale="en" />);
    await screen.findByText(second.title);
    const row = screen.getByTestId("jobs-table").querySelector('[data-job-id="j-2"]') as HTMLElement;
    const checkbox = within(row).getByRole("checkbox");
    expect(checkbox).toBeChecked();
    expect(screen.getByTestId("clear-all-matching")).toBeInTheDocument();
    await user.click(checkbox);
    expect(screen.queryByTestId("clear-all-matching")).not.toBeInTheDocument();
    await user.click(screen.getByTestId("bulk-rejected"));
    await waitFor(() => expect(calls.actions).toEqual([
      { selection: { kind: "ids", ids: [first.id] }, action: "rejected" },
    ]));
    expect(calls.selection).toHaveLength(1);
  });

  it.each(["posted_from", "collected_from"])("keeps an unformattable %s chip removable", async (field) => {
    navigation.params = new URLSearchParams({ [field]: "not-a-date" });
    installFetch();
    const user = userEvent.setup();
    renderPage();
    await screen.findByText(first.title);
    const region = screen.getByRole("region", { name: "Active filters" });
    expect(region).toHaveTextContent("not-a-date");
    await user.click(within(region).getByRole("button", { name: /^Clear:/ }));
    const href = navigation.replace.mock.calls.at(-1)?.[0] as string;
    expect(new URL(href, "http://localhost").searchParams.has(field)).toBe(false);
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

  it("updates a static Jobs URL in place, keeping the original row mounted", async () => {
    const oldLocation = window.location.href;
    window.history.replaceState(null, "", "/jobs?sort=posted");
    try {
      navigation.params = new URLSearchParams(window.location.search);
      installFetch({ items: [{ ...first, score: 90 }] });
      const user = userEvent.setup();
      renderPage();
      const trigger = await screen.findByTestId("job-match-j-1");
      await user.click(trigger);
      expect(window.location.search).toBe("?sort=posted&job=j-1&detail=match");
      expect(navigation.replace).not.toHaveBeenCalled();
      expect(trigger.isConnected).toBe(true);
    } finally {
      window.history.replaceState(null, "", oldLocation);
    }
  });

  it("opens a stored match on demand, never scores and returns focus to the score", async () => {
    const item = { ...first, score: 90 };
    const calls = installFetch({
      items: [item, second],
      detail: { item, previous_id: null, next_id: null, evaluation: evaluationBody },
    });
    const user = userEvent.setup();
    const view = renderPage();
    const trigger = await screen.findByTestId("job-match-j-1");
    await user.click(screen.getByRole("button", { name: "Reasons" }));
    expect(calls.detail).toHaveLength(0);
    await user.click(screen.getByRole("button", { name: `Show reason: ${first.title}` }));
    expect(await screen.findByText(evaluationBody.reasoning)).toBeVisible();
    expect(screen.getByText("AI-generated")).toBeVisible();
    expect(calls.detail).toHaveLength(1);
    await user.click(trigger);
    expect(navigation.replace).toHaveBeenCalledOnce();
    expect(navigation.replace).toHaveBeenLastCalledWith("/jobs?job=j-1&detail=match", { scroll: false });
    navigation.params = new URLSearchParams("job=j-1&detail=match");
    view.rerender(<JobsPage locale="en" />);
    const drawer = await screen.findByRole("dialog");
    expect(await within(drawer).findByRole("tab", { name: "Match" })).toHaveAttribute("aria-selected", "true");
    expect(within(drawer).getByText(evaluationBody.reasoning)).toBeVisible();
    expect(calls.score).toHaveLength(0);
    expect(calls.list).toHaveLength(1);
    await user.keyboard("{Escape}");
    await waitFor(() => expect(trigger).toHaveFocus());
    expect(navigation.replace).toHaveBeenLastCalledWith("/jobs", { scroll: false });
  });

  it("clears the only removable filter even on an empty tab without losing the sort", async () => {
    navigation.params = new URLSearchParams("view=saved&company=Acme&sort=posted&direction=asc&page=7");
    installFetch({ items: [] });
    const user = userEvent.setup();
    renderPage();
    await screen.findByTestId("jobs-empty");
    await user.click(screen.getByRole("button", { name: "Clear all" }));
    expect(navigation.replace).toHaveBeenLastCalledWith("/jobs?view=saved&sort=posted&direction=asc", { scroll: false });
    expect(screen.getByRole("searchbox")).toHaveFocus();
  });

  it("keeps unscored, zero and applied distinct, including in the compact layout", async () => {
    installFetch({ items: [{ ...first, score: 0, action: "applied" }, { ...second, score: null }] });
    const user = userEvent.setup();
    renderPage();
    await screen.findByTestId("jobs-table");
    for (const layout of ["table", "cards", "compact"]) {
      if (layout !== "table") {
        await user.click(screen.getByTestId("jobs-view"));
        await user.click(screen.getByTestId(`presentation-${layout}`));
        await user.keyboard("{Escape}");
      }
      expect(screen.getByTestId("job-match-j-1")).toHaveTextContent("0%");
      expect(screen.getByText("Not scored")).toBeVisible();
      expect(screen.queryByTestId("job-match-j-2")).toBeNull();
      expect(screen.getByTestId("job-actions-j-1").querySelector("[data-quick-action]")).toBeNull();
    }
  });

  it("applies the filter draft atomically and keeps changes local until submit", async () => {
    navigation.params = new URLSearchParams("sort=posted&page=3&view=review");
    installFetch();
    const user = userEvent.setup();
    renderPage();
    await screen.findByTestId("jobs-table");
    const filters = screen.getByTestId("jobs-filters");
    await user.click(filters);
    await user.type(await screen.findByRole("spinbutton", { name: "Minimum score" }), "85");
    await user.keyboard("{Escape}");
    expect(navigation.replace).not.toHaveBeenCalled();
    await user.click(filters);
    const min = await screen.findByRole("spinbutton", { name: "Minimum score" });
    expect(min).toHaveValue(null);
    await user.type(min, "0");
    await user.type(screen.getByRole("spinbutton", { name: "Maximum score" }), "40");
    await user.click(screen.getByRole("button", { name: "Last 7d" }));
    await user.click(screen.getByRole("button", { name: "Apply filters" }));
    expect(navigation.replace).toHaveBeenCalledOnce();
    const params = new URL(navigation.replace.mock.calls[0][0], "http://localhost").searchParams;
    expect(params.get("min_score")).toBe("0");
    expect(params.get("max_score")).toBe("40");
    expect(params.get("posted_from")).toBeTruthy();
    expect(params.get("view")).toBe("review");
    expect(params.get("sort")).toBe("posted");
    expect(params.has("page")).toBe(false);
  });

  it("switches presentation without losing the records", async () => {
    installFetch();
    const user = userEvent.setup();
    renderPage();
    await screen.findByText("Senior Frontend Engineer");
    await user.click(screen.getByTestId("jobs-view"));
    await user.click(screen.getByTestId("presentation-cards"));
    await user.keyboard("{Escape}");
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
    expect(calls.list[0]).toContain("closed=false");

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
    expect(calls.list[0]).not.toContain("closed=");
  });

  it("drops the active-only constraint when switching from open counts to Saved", async () => {
    navigation.params = new URLSearchParams("action=open&closed=false");
    const calls = installFetch({ items: [first] });
    render(<JobsWorkbench locale="en" />);
    await screen.findByText("Senior Frontend Engineer");
    expect(calls.list[0]).toContain("closed=false");
    await userEvent.click(screen.getByRole("tab", { name: "Saved" }));
    expect(navigation.replace).toHaveBeenCalledWith("/jobs?action=open&view=saved", { scroll: false });
  });

  it.each(["all", "saved", "archived"])("shows a closed role in %s and its detail", async (view) => {
    const closed = { ...second, closed: true, archived: view === "archived" };
    navigation.params = new URLSearchParams(`view=${view}&job=${closed.id}`);
    const calls = installFetch({
      items: [closed],
      detail: { item: closed, previous_id: null, next_id: null },
    });
    render(<JobsWorkbench locale="en" />);
    const drawer = await screen.findByRole("dialog");
    await waitFor(() => expect(drawer).toHaveTextContent("Closed at source"));
    expect(within(drawer).queryByTestId("drawer-score")).toBeNull();
    expect(await within(screen.getByTestId("jobs-table")).findByText("Closed at source")).toBeInTheDocument();
    expect(calls.list[0]).not.toContain("closed=");
    expect(calls.detail[0]).not.toContain("closed=");
  });
});


describe("guided saved jobs", () => {
  it.each(["ru", "he"] as const)("keeps the %s edition when switching to Saved", async (locale) => {
    installFetch({ experienceMode: "guided" });
    const user = userEvent.setup();
    render(<ExperienceProvider><JobsPage locale={locale} /></ExperienceProvider>);
    await screen.findByText("Senior Frontend Engineer");
    await user.click(screen.getByTestId("workbench-view-saved"));
    expect(navigation.replace).toHaveBeenLastCalledWith(`/${locale}/jobs?view=saved`, { scroll: false });
  });

  it("keeps All selected on the default route and exposes the saved shortlist", async () => {
    installFetch({ experienceMode: "guided" });
    const user = userEvent.setup();
    render(<ExperienceProvider><JobsWorkbench locale="en" /></ExperienceProvider>);
    await screen.findByText("Senior Frontend Engineer");
    await waitFor(() => expect(screen.queryByTestId("workbench-view-archived")).not.toBeInTheDocument());
    expect(screen.getByRole("tab", { name: "All" })).toHaveAttribute("aria-selected", "true");
    await user.click(screen.getByRole("tab", { name: "Saved" }));
    expect(navigation.replace).toHaveBeenLastCalledWith("/jobs?view=saved", { scroll: false });
  });

  it("requests saved, unarchived jobs from the shared table in guided mode", async () => {
    navigation.params = new URLSearchParams("view=saved");
    const calls = installFetch({ experienceMode: "guided", items: [second] });
    render(<ExperienceProvider><JobsWorkbench locale="en" /></ExperienceProvider>);
    await screen.findByText("Staff Platform Engineer");
    expect(calls.list[0]).toContain("action=saved");
    expect(calls.list[0]).toContain("archived=false");
    expect(await screen.findByRole("tab", { name: "Saved" })).toHaveAttribute("aria-selected", "true");
  });
});

const emptyStoredProfile = {
  full_name: null, headline: null, seniority: null, summary: null,
  role_titles: [], locations: [], work_modes: [], skills: [], dealbreakers: [],
  salary: null, equity: null,
};
const readyStoredProfile = { version: 1, profile: { ...emptyStoredProfile, headline: "Synthetic engineer" } };

describe("Jobs saved-profile scoring boundary", () => {
  it.each(["missing", "empty", "unavailable", "malformed", "pending"] as const)(
    "blocks the score POST for %s readiness",
    async (state) => {
      navigation.params = new URLSearchParams("job=j-1");
      const calls = installFetch({ profile: () => {
        if (state === "pending") return new Promise<Response>(() => undefined);
        if (state === "unavailable") return json({}, 503);
        if (state === "malformed") return json({ version: 2, profile: {} });
        return json({ version: state === "empty" ? 7 : 0, profile: emptyStoredProfile });
      } });
      renderPage();
      const drawer = await screen.findByRole("dialog");
      if (state === "pending") {
        expect(await within(drawer).findByTestId("drawer-score")).toBeDisabled();
      } else if (state === "missing" || state === "empty") {
        expect(await within(drawer).findByRole("link", { name: "Add profile" })).toHaveAttribute("href", "/onboarding");
      } else {
        expect(await within(drawer).findByRole("button", { name: "Retry profile check" })).toBeEnabled();
      }
      expect(calls.score).toEqual([]);
    },
  );

  it("rechecks a cleared profile immediately before dispatch and focuses Add profile", async () => {
    let stored: unknown = readyStoredProfile;
    navigation.params = new URLSearchParams("job=j-1");
    const calls = installFetch({ profile: () => json(stored) });
    const user = userEvent.setup();
    renderPage();
    const drawer = await screen.findByRole("dialog");
    const score = await within(drawer).findByTestId("drawer-score");
    await waitFor(() => expect(score).toBeEnabled());
    stored = { version: 0, profile: emptyStoredProfile };
    await user.click(score);
    const add = await within(drawer).findByRole("link", { name: "Add profile" });
    await waitFor(() => expect(add).toHaveFocus());
    expect(calls.score).toEqual([]);
  });

  it.each(["ready", "missing", "unavailable"] as const)("keeps Retry focus inside the drawer after %s", async (outcome) => {
    let retry = false;
    navigation.params = new URLSearchParams("job=j-1");
    const calls = installFetch({ profile: () => !retry || outcome === "unavailable"
      ? json({}, 503)
      : json(outcome === "ready" ? readyStoredProfile : { version: 0, profile: emptyStoredProfile }) });
    const user = userEvent.setup();
    renderPage();
    const drawer = await screen.findByRole("dialog");
    const check = await within(drawer).findByRole("button", { name: "Retry profile check" });
    retry = true;
    await user.click(check);
    const action = outcome === "ready" ? await within(drawer).findByTestId("drawer-score")
      : outcome === "missing" ? await within(drawer).findByRole("link", { name: "Add profile" })
      : await within(drawer).findByRole("button", { name: "Retry profile check" });
    await waitFor(() => expect(action).toHaveFocus());
    expect(calls.score).toEqual([]);
  });

  it("cancels a delayed preflight when its drawer closes", async () => {
    let checking = false;
    let release!: (reply: Response) => void;
    const pending = new Promise<Response>((resolve) => { release = resolve; });
    navigation.params = new URLSearchParams("job=j-1");
    const calls = installFetch({ profile: () => checking ? pending : json(readyStoredProfile) });
    const user = userEvent.setup();
    renderPage();
    const drawer = await screen.findByRole("dialog");
    const score = await within(drawer).findByTestId("drawer-score");
    await waitFor(() => expect(score).toBeEnabled());
    checking = true;
    await user.click(score);
    await user.click(within(drawer).getByRole("button", { name: "Close details" }));
    await act(async () => release(json(readyStoredProfile)));
    expect(calls.score).toEqual([]);
    expect(navigation.replace).toHaveBeenCalledWith("/jobs", { scroll: false });
  });
});

describe("Jobs cancelled profile ownership", () => {
  it("reopens the same ID without a stuck busy state and ignores the cancelled response", async () => {
    let checking = false;
    let release!: (reply: Response) => void;
    const pending = new Promise<Response>((resolve) => { release = resolve; });
    navigation.params = new URLSearchParams("job=j-1");
    const calls = installFetch({ profile: () => checking ? pending : json(readyStoredProfile) });
    const user = userEvent.setup();
    const view = renderPage();
    const drawer = await screen.findByRole("dialog");
    const score = await within(drawer).findByTestId("drawer-score");
    await waitFor(() => expect(score).toBeEnabled());
    checking = true;
    await user.click(score);
    await user.click(within(drawer).getByRole("button", { name: "Close details" }));
    navigation.params = new URLSearchParams();
    view.rerender(<JobsPage locale="en" />);
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    checking = false;
    navigation.params = new URLSearchParams("job=j-1");
    view.rerender(<JobsPage locale="en" />);
    const reopened = await screen.findByRole("dialog");
    const fresh = await within(reopened).findByTestId("drawer-score");
    await waitFor(() => expect(fresh).toBeEnabled());
    await act(async () => release(json({ version: 0, profile: emptyStoredProfile })));
    expect(fresh).toBeEnabled();
    expect(calls.score).toEqual([]);
    await user.click(fresh);
    await waitFor(() => expect(calls.score).toHaveLength(1));
  });

  it("waits for a new open-session profile and ignores an older cancelled initial read", async () => {
    let phase = 0;
    let release!: (reply: Response) => void;
    const pending = new Promise<Response>((resolve) => { release = resolve; });
    navigation.params = new URLSearchParams("job=j-1");
    const calls = installFetch({ profile: () => phase === 1 ? pending : json(readyStoredProfile) });
    const user = userEvent.setup();
    const view = renderPage();
    let drawer = await screen.findByRole("dialog");
    await waitFor(() => expect(within(drawer).getByTestId("drawer-score")).toBeEnabled());
    await user.click(within(drawer).getByRole("button", { name: "Close details" }));
    navigation.params = new URLSearchParams();
    view.rerender(<JobsPage locale="en" />);
    phase = 1;
    navigation.params = new URLSearchParams("job=j-1");
    view.rerender(<JobsPage locale="en" />);
    drawer = await screen.findByRole("dialog");
    expect(within(drawer).getByTestId("drawer-score")).toBeDisabled();
    await user.click(within(drawer).getByRole("button", { name: "Close details" }));
    navigation.params = new URLSearchParams();
    view.rerender(<JobsPage locale="en" />);
    phase = 2;
    navigation.params = new URLSearchParams("job=j-1");
    view.rerender(<JobsPage locale="en" />);
    drawer = await screen.findByRole("dialog");
    await waitFor(() => expect(within(drawer).getByTestId("drawer-score")).toBeEnabled());
    await act(async () => release(json({ version: 0, profile: emptyStoredProfile })));
    expect(within(drawer).getByTestId("drawer-score")).toBeEnabled();
    expect(within(drawer).queryByRole("link", { name: "Add profile" })).not.toBeInTheDocument();
    expect(calls.score).toEqual([]);
  });

  it("respects focus moved elsewhere in the drawer during a delayed preflight", async () => {
    let checking = false;
    let release!: (reply: Response) => void;
    const pending = new Promise<Response>((resolve) => { release = resolve; });
    navigation.params = new URLSearchParams("job=j-1");
    const calls = installFetch({ profile: () => checking ? pending : json(readyStoredProfile) });
    const user = userEvent.setup();
    renderPage();
    const drawer = await screen.findByRole("dialog");
    const score = await within(drawer).findByTestId("drawer-score");
    await waitFor(() => expect(score).toBeEnabled());
    checking = true;
    await user.click(score);
    const close = within(drawer).getByRole("button", { name: "Close details" });
    close.focus();
    await act(async () => release(json({ version: 0, profile: emptyStoredProfile })));
    await within(drawer).findByRole("link", { name: "Add profile" });
    expect(close).toHaveFocus();
    expect(calls.score).toEqual([]);
  });
});

describe("Jobs same-ID open before route commit", () => {
  it("starts a new profile read when the local drawer reopens before its URL changes", async () => {
    let checking = false;
    let release!: (reply: Response) => void;
    const pending = new Promise<Response>((resolve) => { release = resolve; });
    navigation.params = new URLSearchParams("job=j-1");
    const calls = installFetch({ profile: () => checking ? pending : json(readyStoredProfile) });
    const user = userEvent.setup();
    renderPage();
    const drawer = await screen.findByRole("dialog");
    await waitFor(() => expect(within(drawer).getByTestId("drawer-score")).toBeEnabled());
    await user.click(within(drawer).getByRole("button", { name: "Close details" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    // Deliberately hold the mocked router at ?job=j-1 while the local
    // drawer closes and the user opens that same row again.
    checking = true;
    await user.click(screen.getByText("Senior Frontend Engineer"));
    const reopened = await screen.findByRole("dialog");
    const score = await within(reopened).findByTestId("drawer-score");
    expect(score).toBeDisabled();
    await act(async () => release(json(readyStoredProfile)));
    await waitFor(() => expect(score).toBeEnabled());
    expect(calls.score).toEqual([]);
  });
});
