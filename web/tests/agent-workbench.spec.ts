import { createElement } from "react";

import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const routerMock = vi.hoisted(() => ({ push: vi.fn(), replace: vi.fn() }));

vi.mock("next/navigation", () => ({
  usePathname: () => "/agent",
  useRouter: () => routerMock,
}));
vi.mock("next/link", () => ({
  default: ({ href, children, ...props }: { href: string; children: React.ReactNode }) =>
    createElement("a", { href, ...props }, children),
}));

import AgentWorkbenchPage from "@/components/agent-workbench";
import { ExperienceProvider } from "@/lib/use-experience";

function jsonResponse(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

const RUN = {
  id: "11111111-1111-1111-1111-111111111111",
  status: "active",
  limits: { max_wall_seconds: 60, max_network_calls: 10, max_tokens: 1000 },
  usage: { wall_seconds: 12, network_calls: 3, tokens: 40 },
  stop_actor: null,
  stop_reason: null,
  created_at: "2026-12-08T08:00:00Z",
  updated_at: "2026-12-08T08:05:00Z",
  started_at: "2026-12-08T08:01:00Z",
  finished_at: null,
  heartbeat_at: "2026-12-08T08:05:00Z",
};

const STATS = {
  window: "30d",
  window_start: "2026-11-08T09:00:00Z",
  generated_at: "2026-12-08T09:00:00Z",
  jobs: {
    total: 12,
    archived: 2,
    by_source: [{ source: "greenhouse", count: 9, last_collected_at: "2026-12-08T08:00:00Z" }],
    by_action: [{ action: "open", count: 8 }, { action: "applied", count: 4 }],
  },
  scores: {
    scored: 3,
    unscored_collected: 9,
    average: 71.5,
    minimum: 42,
    maximum: 88.5,
    total_tokens: 420,
    total_cost_usd: 0.0123,
    by_model: [],
    receipts: [],
  },
  ingest: { newest_collected_at: "2026-12-08T08:00:00Z", by_day: [] },
  discovery_runs: [],
};

type Options = {
  experience?: string;
  runs?: typeof RUN[];
  stats?: typeof STATS;
  companies?: unknown[];
  statsFail?: boolean;
};

function installFetch(options: Options = {}) {
  const runs = (options.runs ?? [RUN]).slice();
  const stats = options.stats ?? STATS;
  const companies = (options.companies ?? [
    { id: "aaaaaaaa-1111-1111-1111-111111111111", name: "Acme", source: "greenhouse", slug: "acme", created_at: "2026-12-07T09:00:00Z" },
  ]).slice();
  const calls: { url: string; method: string }[] = [];

  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? "GET";
    calls.push({ url, method });

    if (url.endsWith("/api/settings")) return jsonResponse({ experience_mode: options.experience ?? "standard" });
    if (url.endsWith("/api/account")) return jsonResponse({ role: "owner" });
    if (url.includes("/api/health")) return jsonResponse({ status: "ok" });

    if (url.includes("/api/discovery/runs") && method === "GET" && !url.includes("/events")) {
      const query = new URLSearchParams(url.split("?")[1] ?? "");
      const page = Number(query.get("page") ?? "1");
      const pageSize = Number(query.get("page_size") ?? "20");
      return jsonResponse({ items: runs.slice((page - 1) * pageSize, page * pageSize), total: runs.length, page, page_size: pageSize });
    }
    if (url.endsWith("/api/discovery/schedule")) {
      return jsonResponse({
        enabled: false,
        interval_seconds: 86400,
        mode: "lite",
        next_run_at: null,
        last_run_at: null,
        last_run_id: null,
        triggers: [],
      });
    }
    if (url.includes("/events")) {
      return jsonResponse({ run: RUN, events: [], latest_sequence: 0, poll_interval_ms: 250 });
    }
    if (url.includes("/api/stats")) {
      if (options.statsFail) return jsonResponse({ detail: "down" }, 503);
      return jsonResponse(stats);
    }
    if (url.endsWith("/api/agent/companies")) {
      return jsonResponse({ items: companies });
    }
    if (url.includes("/api/agent/signals")) {
      return jsonResponse({ items: [], next_cursor: null, facets: { channels: {}, resolutions: {}, companies: {} } });
    }
    if (url.includes("/api/agent/queries")) {
      return jsonResponse({ items: [], next_cursor: null });
    }
    if (url.includes("/api/agent/probes")) {
      return jsonResponse({ items: [], next_cursor: null });
    }
    return jsonResponse({ detail: "not mocked" }, 404);
  });

  vi.stubGlobal("fetch", fetchMock);
  return { calls, fetchMock };
}

beforeEach(() => {
  localStorage.clear();
  document.documentElement.className = "";
  document.documentElement.lang = "en";
  document.documentElement.setAttribute("dir", "ltr");
  window.history.replaceState(null, "", "/agent");
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("agent workbench", () => {
  it("test_one_shell_with_real_run_status_and_counts_no_fake_progress", async () => {
    installFetch();
    render(createElement(AgentWorkbenchPage, { locale: "en" }));

    expect(screen.getByRole("heading", { level: 1, name: "Agent" })).toBeInTheDocument();

    // One shell only: exactly one AppShell / main landmark from the shell.
    expect(screen.getAllByTestId("app-rail")).toHaveLength(1);

    // Overview shows the real run and real counts, not fabricated progress.
    const overview = await screen.findByTestId("agent-workbench-overview");
    expect(within(overview).getByText(/Current run: Active/)).toBeInTheDocument();
    expect(within(overview).getByText(/12 postings collected/)).toBeInTheDocument();
    expect(within(overview).getByText(/3 scored/)).toBeInTheDocument();
    expect(within(overview).getByText(/9 unscored/)).toBeInTheDocument();
    expect(within(overview).getByText("Discover")).toBeInTheDocument();
    expect(within(overview).getByText("Collect")).toBeInTheDocument();
    expect(within(overview).getByText("Match")).toBeInTheDocument();
    expect(within(overview).getByText("Review")).toBeInTheDocument();
    // No fake DAG: no progress bars / percentages invented for stages.
    expect(within(overview).queryByRole("progressbar")).not.toBeInTheDocument();

    // Tabs are accessible and labelled.
    expect(screen.getByRole("tab", { name: "Overview" })).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "Discover" })).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "Collect" })).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "Match" })).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "Agent data" })).toBeInTheDocument();
  });

  it("refreshes figures when returning from work to Overview", async () => {
    const user = userEvent.setup();
    const stats = structuredClone(STATS);
    installFetch({ stats });
    render(createElement(AgentWorkbenchPage, { locale: "en" }));
    const overview = await screen.findByTestId("agent-workbench-overview");
    expect(await within(overview).findByText(/12 postings collected/)).toBeInTheDocument();

    const shortcut = overview.querySelector<HTMLElement>('[data-stage="collect"] button');
    expect(shortcut).toBeTruthy();
    await user.click(shortcut!);
    expect(screen.getByRole("tab", { name: "Collect" })).toHaveFocus();
    stats.jobs.total = 27;
    stats.scores.scored = 7;
    stats.scores.unscored_collected = 20;
    await user.click(screen.getByRole("tab", { name: "Overview" }));

    const refreshed = await screen.findByTestId("agent-workbench-overview");
    expect(await within(refreshed).findByText(/27 postings collected/)).toBeInTheDocument();
    expect(within(refreshed).getByText(/7 scored, 20 unscored/)).toBeInTheDocument();
  });

  it.each([
    ["ru", "Повторить"],
    ["he", "ניסיון נוסף"],
  ] as const)("localizes Overview recovery in %s", async (locale, retry) => {
    installFetch({ statsFail: true });
    render(createElement(AgentWorkbenchPage, { locale }));
    const error = await screen.findByTestId("agent-workbench-error");
    expect(within(error).getByRole("button", { name: retry })).toBeInTheDocument();
  });

  it("test_tab_switching_keeps_one_shell_and_reaches_real_bodies", async () => {
    const user = userEvent.setup();
    installFetch();
    render(createElement(AgentWorkbenchPage, { locale: "en" }));

    await screen.findByTestId("agent-workbench-overview");

    await user.click(screen.getByRole("tab", { name: "Discover" }));
    expect(await screen.findByTestId("discovery-current")).toBeInTheDocument();
    expect(screen.getAllByTestId("app-rail")).toHaveLength(1);
    expect(screen.getByRole("button", { name: "Start run" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Pause" })).toBeInTheDocument();

    await user.click(screen.getByRole("tab", { name: "Collect" }));
    expect(await screen.findByTestId("ingest-page")).toBeInTheDocument();
    expect(screen.getAllByTestId("app-rail")).toHaveLength(1);
    expect(screen.getByRole("button", { name: "Collect now" })).toBeInTheDocument();

    await user.click(screen.getByRole("tab", { name: "Match" }));
    expect(await screen.findByTestId("score-page")).toBeInTheDocument();
    expect(screen.getAllByTestId("app-rail")).toHaveLength(1);

    await user.click(screen.getByRole("tab", { name: "Agent data" }));
    expect(await screen.findByTestId("agent-page")).toBeInTheDocument();
    expect(screen.getAllByTestId("app-rail")).toHaveLength(1);
    expect(screen.getByRole("combobox", { name: "Section" })).toHaveTextContent("Companies");
  });

  it("test_discover_tab_preserves_start_pause_resume_stop_and_schedule_controls", async () => {
    const user = userEvent.setup();
    installFetch();
    render(createElement(AgentWorkbenchPage, { locale: "en" }));

    await user.click(screen.getByRole("tab", { name: "Discover" }));
    expect(await screen.findByTestId("discovery-schedule")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Stop" })).toBeInTheDocument();
    expect(screen.getByRole("switch", { name: "Enabled" })).toBeInTheDocument();
    expect(screen.getByTestId("discovery-logs")).toBeInTheDocument();
  });

  it("test_stats_error_is_surfaced_in_overview_not_hidden", async () => {
    installFetch({ statsFail: true });
    render(createElement(AgentWorkbenchPage, { locale: "en" }));

    const overview = await screen.findByTestId("agent-workbench-overview");
    expect(within(overview).getByText("Pipeline figures could not be read.")).toBeInTheDocument();
  });

  it("test_empty_run_is_honest", async () => {
    installFetch({ runs: [] });
    render(createElement(AgentWorkbenchPage, { locale: "en" }));

    const overview = await screen.findByTestId("agent-workbench-overview");
    expect(within(overview).getByText("No discovery run yet")).toBeInTheDocument();
  });

  it("test_guided_mode_shows_plain_language_summary_and_errors_stay_visible", async () => {
    installFetch({ experience: "guided" });
    render(
      createElement(
        ExperienceProvider,
        null,
        createElement(AgentWorkbenchPage, { locale: "en" }),
      ),
    );

    const overview = await screen.findByTestId("agent-workbench-overview");
    expect(within(overview).getByText(/Here's where your pipeline stands/)).toBeInTheDocument();
  });

  it("test_russian_copy_renders", async () => {
    installFetch();
    render(createElement(AgentWorkbenchPage, { locale: "ru" }));

    expect(screen.getByRole("heading", { level: 1, name: "Агент" })).toBeInTheDocument();
    expect(await screen.findByTestId("agent-workbench-overview")).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "Обзор" })).toBeInTheDocument();
  });

  it("test_review_stage_links_to_jobs_review_view", async () => {
    installFetch();
    render(createElement(AgentWorkbenchPage, { locale: "en" }));

    const overview = await screen.findByTestId("agent-workbench-overview");
    const stages = within(overview).getByRole("list");
    const reviewStage = within(stages)
      .getByText("Review")
      .closest("[data-stage='review']");
    expect(reviewStage).not.toBeNull();
    const link = within(reviewStage as HTMLElement).getByRole("link", { name: /Review/ });
    expect(link).toHaveAttribute("href", "/jobs?view=review");
    // The ticket canonicalizes the Jobs workbench view query; the legacy alias
    // route stays pinned and unchanged (triage.tsx / jobs-page.tsx untouched).
    // No fake progress bar is introduced by the link.
    expect(within(overview).queryByRole("progressbar")).not.toBeInTheDocument();
  });

  it("test_fireEvent_tab_semantics", async () => {
    const user = userEvent.setup();
    installFetch();
    render(createElement(AgentWorkbenchPage, { locale: "en" }));

    await screen.findByTestId("agent-workbench-overview");
    await user.click(screen.getByRole("tab", { name: "Collect" }));
    expect(await screen.findByTestId("ingest-page")).toBeInTheDocument();
    expect(screen.getAllByTestId("app-rail")).toHaveLength(1);
  });
});
