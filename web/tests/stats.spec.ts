import { createElement } from "react";

import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const routerMock = vi.hoisted(() => ({ push: vi.fn(), replace: vi.fn() }));

vi.mock("next/navigation", () => ({
  usePathname: () => "/stats",
  useRouter: () => routerMock,
}));
vi.mock("next/link", () => ({
  default: ({ href, children, ...props }: { href: string; children: React.ReactNode }) =>
    createElement("a", { href, ...props }, children),
}));

import StatsPage, { IngestPage, ScorePage } from "@/components/stats";

type RecordedCall = { url: string; method: string };

function jsonResponse(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

function statsView(patch: {
  window?: string;
  jobs?: Partial<{
    total: number;
    archived: number;
    by_source: { source: string; count: number; last_collected_at: string | null }[];
    by_action: { action: string; count: number }[];
  }>;
  scores?: Partial<{
    scored: number;
    unscored_collected: number;
    average: number | null;
    minimum: number | null;
    maximum: number | null;
    total_tokens: number;
    total_cost_usd: number | null;
    by_model: {
      model: string;
      provider: string;
      count: number;
      total_tokens: number;
      cost_usd: number | null;
    }[];
    receipts: {
      job_id: string;
      title: string;
      company: string;
      source: string;
      closed?: boolean;
      score: number;
      model: string;
      provider: string;
      total_tokens: number | null;
      cost_usd: number | null;
      latency_ms: number | null;
      scored_at: string;
    }[];
  }>;
  ingest?: Partial<{
    newest_collected_at: string | null;
    by_day: { day: string; first_seen: number; last_seen: number }[];
  }>;
  discovery_runs?: {
    id: string;
    status: string;
    created_at: string;
    started_at: string | null;
    finished_at: string | null;
    network_calls: number;
    tokens_used: number;
  }[];
}) {
  return {
    window: patch.window ?? "30d",
    window_start: "2026-11-08T09:00:00Z",
    generated_at: "2026-12-08T09:00:00Z",
    jobs: {
      total: 12,
      archived: 2,
      by_source: [
        { source: "greenhouse", count: 9, last_collected_at: "2026-12-08T08:00:00Z" },
        { source: "remoteok", count: 3, last_collected_at: null },
      ],
      by_action: [
        { action: "open", count: 8 },
        { action: "applied", count: 4 },
      ],
      ...patch.jobs,
    },
    scores: {
      scored: 3,
      unscored_collected: 9,
      average: 71.5,
      minimum: 42.25,
      maximum: 88.5,
      total_tokens: 420,
      total_cost_usd: 0.0123,
      by_model: [
        { model: "synthetic-model", provider: "local", count: 2, total_tokens: 300, cost_usd: 0.01 },
        { model: "other-model", provider: "own_key", count: 1, total_tokens: 120, cost_usd: null },
      ],
      receipts: [
        {
          job_id: "11111111-1111-1111-1111-111111111111",
          title: "Senior Backend Engineer",
          company: "Acme Synthetic Systems",
          source: "greenhouse",
          score: 88.5,
          model: "synthetic-model",
          provider: "local",
          total_tokens: 200,
          cost_usd: 0.008,
          latency_ms: 812,
          scored_at: "2026-12-08T08:30:00Z",
        },
      ],
      ...patch.scores,
    },
    ingest: {
      newest_collected_at: "2026-12-08T08:00:00Z",
      by_day: [{ day: "2026-12-07", first_seen: 4, last_seen: 6 }],
      ...patch.ingest,
    },
    discovery_runs: patch.discovery_runs ?? [
      {
        id: "22222222-2222-2222-2222-222222222222",
        status: "completed",
        created_at: "2026-12-08T06:00:00Z",
        started_at: "2026-12-08T06:00:00Z",
        finished_at: "2026-12-08T06:20:00Z",
        network_calls: 7,
        tokens_used: 55,
      },
    ],
  };
}

type Options = {
  statsByWindow?: Record<string, ReturnType<typeof statsView>>;
  ingestRun?: { status: number; body: unknown };
  profile?: () => Response | Promise<Response>;
  rescore?: { status: number; body: unknown };
};

function installFetch(options: Options = {}) {
  const calls: RecordedCall[] = [];
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? "GET";
    calls.push({ url, method });

    if (url.endsWith("/api/settings/profile")) return options.profile ? options.profile() : jsonResponse({ version: 1, profile: { headline: "Synthetic engineer" } });
    if (url.endsWith("/api/account")) {
      return jsonResponse({ role: "owner" });
    }
    if (url.includes("/api/healthz")) {
      return jsonResponse({ status: "ok" });
    }
    if (url.includes("/api/stats")) {
      const query = new URL(url, "http://localhost").searchParams;
      const window = query.get("window") ?? "30d";
      const body = options.statsByWindow?.[window] ?? statsView({ window });
      return jsonResponse(body);
    }
    if (url.endsWith("/api/ingest/run") && method === "POST") {
      const run = options.ingestRun ?? {
        status: 200,
        body: {
          accepted: 3,
          exact_duplicates: 1,
          linked: 0,
          invalid: 0,
          requests_made: 2,
          by_source: { remoteok: 3 },
          failures: [{ source: "greenhouse", reason: "no board configured", refused: false }],
        },
      };
      return jsonResponse(run.body, run.status);
    }
    const rescoreMatch = url.match(/\/api\/jobs\/([^/?]+)\/score$/);
    if (rescoreMatch && method === "POST") {
      const result = options.rescore ?? {
        status: 200,
        body: { posting_id: rescoreMatch[1], model: "synthetic-model", score: 91.2 },
      };
      return jsonResponse(result.body, result.status);
    }
    return jsonResponse({ detail: "not mocked" }, 404);
  });

  vi.stubGlobal("fetch", fetchMock);
  return { fetchMock, calls };
}

beforeEach(() => {
  localStorage.clear();
  document.documentElement.className = "";
  document.documentElement.lang = "en";
  document.documentElement.setAttribute("dir", "ltr");
  window.history.replaceState(null, "", "/stats");
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("stats page", () => {
  it("test_renders_only_stored_aggregates_and_reports_missing_cost", async () => {
    const { calls } = installFetch();
    render(createElement(StatsPage, { locale: "en" }));

    expect(
      screen.getByRole("heading", { level: 1, name: "Progress" }),
    ).toBeInTheDocument();

    const summary = await screen.findByTestId("stats-summary");
    await waitFor(() => expect(within(summary).getByText("12")).toBeInTheDocument());
    expect(within(summary).getByText("3")).toBeInTheDocument();
    expect(within(summary).getByText("71.5")).toBeInTheDocument();
    expect(within(summary).getByText("$0.0123")).toBeInTheDocument();

    const sources = screen.getByTestId("stats-source-panel");
    expect(within(sources).getByRole("link", { name: "greenhouse" })).toHaveAttribute("href", expect.stringContaining("/jobs?source=greenhouse"));
    expect(within(sources).getByText("9")).toBeInTheDocument();
    expect(within(sources).getByText("Not reported")).toBeInTheDocument();

    const actions = screen.getByTestId("stats-action-panel");
    expect(within(actions).getByRole("link", { name: "Applied" })).toHaveAttribute("href", expect.stringContaining("/jobs?action=applied"));
    expect(within(actions).getByRole("link", { name: "Open" })).toHaveAttribute("href", "/jobs?action=open&closed=false");
    expect(within(actions).getByText("Archived: 2")).toBeInTheDocument();

    const models = screen.getByTestId("stats-model-panel");
    expect(within(models).getByText("synthetic-model")).toBeInTheDocument();
    expect(within(models).getByText("$0.01")).toBeInTheDocument();
    expect(within(models).getByText("Not reported")).toBeInTheDocument();

    const activity = screen.getByTestId("stats-activity-panel");
    expect(within(activity).getByText(/Dec 7, 2026/)).toBeInTheDocument();
    expect(within(activity).getByText("4")).toBeInTheDocument();
    expect(within(activity).getByText("6")).toBeInTheDocument();

    const runs = screen.getByTestId("stats-runs-panel");
    expect(within(runs).getByText("Completed")).toBeInTheDocument();
    expect(within(runs).getByText("7")).toBeInTheDocument();

    expect(calls.some((call) => call.url.includes("/api/stats?window=30d"))).toBe(true);
  });

  it("test_window_switch_refetches_and_updates_every_panel", async () => {
    const user = userEvent.setup();
    const { calls } = installFetch({
      statsByWindow: {
        "7d": statsView({
          window: "7d",
          jobs: {
            total: 5,
            archived: 0,
            by_source: [{ source: "lever", count: 5, last_collected_at: "2026-12-08T08:00:00Z" }],
            by_action: [{ action: "open", count: 5 }],
          },
          scores: {
            scored: 1,
            unscored_collected: 4,
            average: 90,
            minimum: 90,
            maximum: 90,
            total_tokens: 100,
            total_cost_usd: null,
            by_model: [
              { model: "synthetic-model", provider: "local", count: 1, total_tokens: 100, cost_usd: null },
            ],
            receipts: [],
          },
          ingest: {
            newest_collected_at: "2026-12-08T08:00:00Z",
            by_day: [{ day: "2026-12-08", first_seen: 5, last_seen: 5 }],
          },
          discovery_runs: [],
        }),
      },
    });
    render(createElement(StatsPage, { locale: "en" }));

    const summary = await screen.findByTestId("stats-summary");
    await waitFor(() => expect(within(summary).getByText("12")).toBeInTheDocument());

    await user.click(screen.getByRole("button", { name: "7 days" }));

    await waitFor(() =>
      expect(
        within(screen.getByTestId("stats-summary")).getByText("5"),
      ).toBeInTheDocument(),
    );
    expect(calls.some((call) => call.url.includes("/api/stats?window=7d"))).toBe(true);
    expect(within(screen.getByTestId("stats-source-panel")).getByText("lever")).toBeInTheDocument();
    expect(within(screen.getByTestId("stats-runs-panel")).getByText("No discovery runs in this window.")).toBeInTheDocument();
    expect(within(screen.getByTestId("stats-summary")).getByText("Not reported")).toBeInTheDocument();
  });

  it("test_empty_pipeline_has_honest_empty_states_and_no_placeholder_numbers", async () => {
    installFetch({
      statsByWindow: {
        "30d": statsView({
          jobs: { total: 0, archived: 0, by_source: [], by_action: [] },
          scores: {
            scored: 0,
            unscored_collected: 0,
            average: null,
            minimum: null,
            maximum: null,
            total_tokens: 0,
            total_cost_usd: null,
            by_model: [],
            receipts: [],
          },
          ingest: { newest_collected_at: null, by_day: [] },
          discovery_runs: [],
        }),
      },
    });
    render(createElement(StatsPage, { locale: "en" }));

    await screen.findByTestId("stats-summary");
    expect(
      within(screen.getByTestId("stats-source-panel")).getByText(
        "No postings were collected in this window.",
      ),
    ).toBeInTheDocument();
    expect(
      within(screen.getByTestId("stats-model-panel")).getByText(
        "No scoring receipts in this window.",
      ),
    ).toBeInTheDocument();
    expect(
      within(screen.getByTestId("stats-activity-panel")).getByText(
        "No collection activity in this window.",
      ),
    ).toBeInTheDocument();
    expect(
      within(screen.getByTestId("stats-runs-panel")).getByText(
        "No discovery runs in this window.",
      ),
    ).toBeInTheDocument();
    const summary = screen.getByTestId("stats-summary");
    expect(within(summary).getAllByText("Not reported").length).toBeGreaterThanOrEqual(1);
  });
});

describe("ingest page", () => {
  it("test_shows_what_was_collected_and_runs_a_real_fetch", async () => {
    const user = userEvent.setup();
    const { calls } = installFetch();
    render(createElement(IngestPage, { locale: "en" }));

    expect(screen.getByRole("heading", { level: 1, name: "Ingest" })).toBeInTheDocument();
    await screen.findByTestId("ingest-newest");
    expect(screen.getByText(/Newest collection: Dec 8, 2026/)).toBeInTheDocument();

    const bySource = screen.getByTestId("ingest-by-source");
    expect(within(bySource).getByText("greenhouse")).toBeInTheDocument();
    const byDay = screen.getByTestId("ingest-by-day");
    expect(within(byDay).getByText(/Dec 7, 2026/)).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Collect now" }));

    const result = await screen.findByTestId("ingest-run-result");
    expect(result).toHaveTextContent(
      "Collection finished: 3 accepted, 1 duplicates, 0 invalid, 2 source requests.",
    );
    expect(within(result).getByText("remoteok")).toBeInTheDocument();
    const failures = screen.getByTestId("ingest-failures");
    expect(within(failures).getByText("no board configured")).toBeInTheDocument();

    expect(
      calls.some((call) => call.method === "POST" && call.url.endsWith("/api/ingest/run")),
    ).toBe(true);
  });

  it("test_empty_collection_state_is_explicit_and_collect_still_works", async () => {
    installFetch({
      statsByWindow: {
        "30d": statsView({
          jobs: { total: 0, archived: 0, by_source: [], by_action: [] },
          ingest: { newest_collected_at: null, by_day: [] },
          discovery_runs: [],
        }),
      },
    });
    render(createElement(IngestPage, { locale: "en" }));

    expect(await screen.findByText("Nothing collected yet")).toBeInTheDocument();
    expect(screen.getByText(/Newest collection: Not reported/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Collect now" })).toBeEnabled();
  });
});

describe("score page", () => {
  it.each(["missing", "unavailable", "pending", "stale"] as const)("blocks %s profile in embedded Match", async (mode) => {
    let cleared = false;
    const { calls } = installFetch({ profile: () => {
      if (mode === "pending") return new Promise<Response>(() => undefined);
      if (mode === "unavailable") return jsonResponse({}, 503);
      return mode === "stale" && !cleared
        ? jsonResponse({ version: 1, profile: { headline: "Synthetic engineer" } })
        : jsonResponse({ version: 0, profile: {} });
    } });
    const user = userEvent.setup();
    render(createElement(ScorePage, { locale: "en", embedded: true }));
    const panel = await screen.findByTestId("score-receipts");
    const action = await within(panel).findByRole("button", { name: "Rescore" });
    if (mode === "stale") {
      await waitFor(() => expect(action).toBeEnabled());
      cleared = true;
      await user.click(action);
    }
    if (mode === "unavailable") expect(await within(panel).findByRole("button", { name: "Retry profile check" })).toBeEnabled();
    if (mode === "missing" || mode === "stale") {
      expect(await within(panel).findByRole("link", { name: "Add profile" })).toHaveAttribute("href", "/onboarding");
    }
    expect(action).toBeDisabled();
    expect(calls.filter((call) => call.method === "POST")).toEqual([]);
  });

  it("restores focus after a failed profile read without posting automatically", async () => {
    let available = false;
    const user = userEvent.setup();
    const { calls } = installFetch({ profile: () => available
      ? jsonResponse({ version: 1, profile: { headline: "Synthetic" } })
      : jsonResponse({}, 503) });
    render(createElement(ScorePage, { locale: "en", embedded: true }));
    const panel = await screen.findByTestId("score-receipts");
    const check = await within(panel).findByRole("button", { name: "Retry profile check" });
    available = true;
    await user.click(check);
    await waitFor(() => expect(within(panel).getByRole("button", { name: "Rescore" })).toHaveFocus());
    expect(calls.filter((call) => call.method === "POST")).toEqual([]);
  });

  it("keeps a closed receipt linked and labeled while offering Rescore only for open roles", async () => {
    const original = statsView({}).scores.receipts[0];
    const closed = { ...original, source: "jobicy", closed: true };
    const open = { ...original, job_id: "other", title: "Open role", closed: false };
    const { calls } = installFetch({
      statsByWindow: { "30d": statsView({ scores: { receipts: [closed, open] } }) },
    });
    render(createElement(ScorePage, { locale: "en" }));
    const panel = await screen.findByTestId("score-receipts");
    const link = await within(panel).findByRole("link", { name: closed.title });
    expect(link).toHaveAttribute("href", `/jobs?job=${closed.job_id}`);
    const row = within(link.closest("tr")!);
    expect(row.getByText("Closed at source")).toBeVisible();
    expect(row.getByText("88.5")).toBeVisible();
    expect(row.queryByRole("button", { name: "Rescore" })).toBeNull();
    const action = within(panel).getByRole("button", { name: "Rescore" });
    await waitFor(() => expect(action).toBeEnabled());
    await userEvent.click(action);
    expect(calls.filter((call) => call.method === "POST")).toEqual([
      { method: "POST", url: "/api/jobs/other/score" },
    ]);
  });

  it("does not ask to retry a profile check when all receipts are closed", async () => {
    const closed = { ...statsView({}).scores.receipts[0], closed: true };
    installFetch({
      profile: () => jsonResponse({}, 503),
      statsByWindow: { "30d": statsView({ scores: { receipts: [closed] } }) },
    });
    render(createElement(ScorePage, { locale: "en", embedded: true }));
    const panel = await screen.findByTestId("score-receipts");
    expect(await within(panel).findByText("Closed at source")).toBeVisible();
    expect(within(panel).queryByRole("button")).toBeNull();
  });

  it("test_lists_receipts_with_model_and_cost_and_rescores", async () => {
    const user = userEvent.setup();
    const { calls } = installFetch();
    render(createElement(ScorePage, { locale: "en" }));

    expect(screen.getByRole("heading", { level: 1, name: "Scores" })).toBeInTheDocument();
    const panel = await screen.findByTestId("score-receipts");
    await waitFor(() =>
      expect(within(panel).getByText("Senior Backend Engineer")).toBeInTheDocument(),
    );
    expect(within(panel).getByText("synthetic-model")).toBeInTheDocument();
    expect(within(panel).getByText("$0.008")).toBeInTheDocument();
    expect(within(panel).getByText("88.5")).toBeInTheDocument();
    expect(within(panel).getByText("9 collected postings in this window have no score from you.")).toBeInTheDocument();

    await user.click(within(panel).getByRole("button", { name: "Rescore" }));

    expect(await screen.findByText("Rescored with synthetic-model")).toBeInTheDocument();
    expect(
      calls.some(
        (call) =>
          call.method === "POST" &&
          call.url.endsWith("/api/jobs/11111111-1111-1111-1111-111111111111/score"),
      ),
    ).toBe(true);
  });

  it("test_missing_model_is_reported_instead_of_a_fake_success", async () => {
    const user = userEvent.setup();
    installFetch({
      rescore: { status: 422, body: { detail: "no scoring model is configured" } },
    });
    render(createElement(ScorePage, { locale: "en" }));

    const panel = await screen.findByTestId("score-receipts");
    await user.click(await within(panel).findByRole("button", { name: "Rescore" }));

    expect(
      await screen.findByText("No scoring model is configured. Choose one in Settings."),
    ).toBeInTheDocument();
    expect(screen.queryByText(/Rescored with/)).not.toBeInTheDocument();
  });

  it("does not offer a profile retry without any scores to retry", async () => {
    installFetch({
      profile: () => jsonResponse({}, 503),
      statsByWindow: {
        "30d": statsView({
          jobs: { total: 0, archived: 0, by_source: [], by_action: [] },
          scores: {
            scored: 0,
            unscored_collected: 0,
            average: null,
            minimum: null,
            maximum: null,
            total_tokens: 0,
            total_cost_usd: null,
            by_model: [],
            receipts: [],
          },
          ingest: { newest_collected_at: null, by_day: [] },
          discovery_runs: [],
        }),
      },
    });
    render(createElement(ScorePage, { locale: "en" }));

    expect(await screen.findByText("Nothing scored in this window")).toBeInTheDocument();
    expect(screen.queryByText(/Rescored with/)).not.toBeInTheDocument();
    expect(within(screen.getByTestId("score-receipts")).queryByRole("button")).toBeNull();
  });
});
