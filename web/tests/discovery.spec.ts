import { createElement } from "react";

import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const routerMock = vi.hoisted(() => ({ push: vi.fn(), replace: vi.fn() }));

vi.mock("next/navigation", () => ({
  usePathname: () => "/discovery",
  useRouter: () => routerMock,
}));
vi.mock("next/link", () => ({
  default: ({ href, children, ...props }: { href: string; children: React.ReactNode }) =>
    createElement("a", { href, ...props }, children),
}));

import DiscoveryPage from "@/components/discovery";

type RunStatus =
  | "queued"
  | "active"
  | "paused"
  | "completed"
  | "stopped_by_user"
  | "limit_reached"
  | "failed";

type RunView = {
  id: string;
  status: RunStatus;
  limits: { max_wall_seconds: number; max_network_calls: number; max_tokens: number };
  usage: { wall_seconds: number; network_calls: number; tokens: number };
  stop_actor: "user" | "system" | "limit" | null;
  stop_reason: string | null;
  created_at: string;
  updated_at: string;
  started_at: string | null;
  finished_at: string | null;
  heartbeat_at: string | null;
};

type EventView = {
  run_id: string;
  sequence: number;
  kind: string;
  severity: string;
  from_status: string | null;
  to_status: string | null;
  actor: string | null;
  message: string | null;
  details: Record<string, unknown>;
  created_at: string;
};

type RecordedCall = { url: string; method: string; body: Record<string, unknown> | null };

function jsonResponse(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

const BASE_RUN: RunView = {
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

function runView(overrides: Partial<RunView> = {}): RunView {
  return { ...BASE_RUN, ...overrides };
}

function eventView(sequence: number, overrides: Partial<EventView> = {}): EventView {
  return {
    run_id: BASE_RUN.id,
    sequence,
    kind: "transitioned",
    severity: "info",
    from_status: "queued",
    to_status: "active",
    actor: "system",
    message: null,
    details: {},
    created_at: `2026-12-08T08:0${sequence}:00Z`,
    ...overrides,
  };
}

function scheduleView(overrides: Record<string, unknown> = {}) {
  return {
    enabled: false,
    interval_seconds: 86_400,
    mode: "lite",
    next_run_at: null,
    last_run_at: null,
    last_run_id: null,
    triggers: [],
    ...overrides,
  };
}

type Options = {
  runs?: RunView[];
  schedule?: ReturnType<typeof scheduleView>;
  events?: Record<string, EventView[]>;
  eventsFailures?: number;
  eventsPageSize?: number;
  override?: (
    url: string,
    method: string,
    body: Record<string, unknown> | null,
  ) => Response | undefined | Promise<Response | undefined>;
};

function installFetch(options: Options = {}) {
  let runs = (options.runs ?? [runView()]).slice();
  let schedule = options.schedule ?? scheduleView();
  const events: Record<string, EventView[]> = { ...(options.events ?? {}) };
  let eventsFailures = options.eventsFailures ?? 0;
  const calls: RecordedCall[] = [];

  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? "GET";
    const body = init?.body ? (JSON.parse(String(init.body)) as Record<string, unknown>) : null;
    calls.push({ url, method, body: body ?? null });

    if (url.endsWith("/api/account")) {
      return jsonResponse({ role: "owner" });
    }
    if (url.includes("/api/health")) {
      return jsonResponse({ status: "ok" });
    }

    const overridden = await options.override?.(url, method, body);
    if (overridden) {
      return overridden;
    }

    const eventsMatch = url.match(/\/api\/discovery\/runs\/([^/?]+)\/events(?:\?(.*))?$/);
    if (eventsMatch) {
      if (eventsFailures > 0) {
        eventsFailures -= 1;
        return jsonResponse({ detail: "stream down" }, 503);
      }
      const runId = eventsMatch[1];
      const query = new URLSearchParams(eventsMatch[2] ?? "");
      const after = Number(query.get("after") ?? "0");
      const run = runs.find((entry) => entry.id === runId);
      if (!run) {
        return jsonResponse({ detail: "missing" }, 404);
      }
      const page = (events[runId] ?? [])
        .filter((entry) => entry.sequence > after)
        .slice(0, options.eventsPageSize);
      return jsonResponse({
        run,
        events: page,
        latest_sequence: page.at(-1)?.sequence ?? after,
        poll_interval_ms: 250,
      });
    }

    const executeMatch = url.match(/\/api\/discovery\/runs\/([^/?]+)\/execute$/);
    if (executeMatch && method === "POST") {
      const current = runs.find((entry) => entry.id === executeMatch[1]);
      if (!current) return jsonResponse({ detail: "missing" }, 404);
      const next = { ...current, status: "active" as const };
      runs = runs.map((entry) => entry.id === next.id ? next : entry);
      return jsonResponse({ run: next, results: [] });
    }

    const controlMatch = url.match(/\/api\/discovery\/runs\/([^/?]+)\/(stop|pause|resume)$/);
    if (controlMatch && method === "POST") {
      const [, runId, action] = controlMatch;
      const index = runs.findIndex((entry) => entry.id === runId);
      if (index === -1) {
        return jsonResponse({ detail: "missing" }, 404);
      }
      const current = runs[index];
      const nextStatus: RunStatus =
        action === "pause"
          ? "paused"
          : action === "resume"
            ? "active"
            : "stopped_by_user";
      const next: RunView = {
        ...current,
        status: nextStatus,
        stop_actor: action === "stop" ? "user" : current.stop_actor,
        stop_reason: action === "stop" ? ((body?.reason as string | null) ?? null) : null,
        finished_at: action === "stop" ? "2026-12-08T08:10:00Z" : null,
      };
      runs = runs.map((entry) => (entry.id === runId ? next : entry));
      return jsonResponse(next);
    }

    const runMatch = url.match(/\/api\/discovery\/runs\/([^/?]+)$/);
    if (runMatch && method === "GET") {
      const run = runs.find((entry) => entry.id === runMatch[1]);
      return run ? jsonResponse(run) : jsonResponse({ detail: "missing" }, 404);
    }

    if (url.endsWith("/api/discovery/runs") && method === "POST") {
      const limits = (body?.limits ?? {}) as Record<string, number>;
      const created = runView({
        id: "99999999-9999-9999-9999-999999999999",
        status: "queued",
        limits: {
          max_wall_seconds: limits.max_wall_seconds ?? 3600,
          max_network_calls: limits.max_network_calls ?? 500,
          max_tokens: limits.max_tokens ?? 200000,
        },
        usage: { wall_seconds: 0, network_calls: 0, tokens: 0 },
        started_at: null,
        finished_at: null,
      });
      runs = [created, ...runs];
      return jsonResponse(created);
    }

    if (url.includes("/api/discovery/runs") && method === "GET") {
      const query = new URLSearchParams(url.split("?")[1] ?? "");
      const status = query.get("status");
      const page = Number(query.get("page") ?? "1");
      const pageSize = Number(query.get("page_size") ?? "20");
      const filtered = status ? runs.filter((entry) => entry.status === status) : runs;
      const start = (page - 1) * pageSize;
      return jsonResponse({
        items: filtered.slice(start, start + pageSize),
        total: filtered.length,
        page,
        page_size: pageSize,
      });
    }

    if (url.endsWith("/api/discovery/schedule") && method === "PUT") {
      schedule = scheduleView({
        ...schedule,
        enabled: body?.enabled ?? schedule.enabled,
        interval_seconds: body?.interval_seconds ?? schedule.interval_seconds,
        mode: body?.mode ?? schedule.mode,
        next_run_at:
          body?.enabled === true
            ? "2026-12-09T08:00:00Z"
            : schedule.next_run_at,
      });
      return jsonResponse(schedule);
    }

    if (url.endsWith("/api/discovery/schedule") && method === "DELETE") {
      schedule = scheduleView({ ...schedule, enabled: false });
      return jsonResponse(schedule);
    }

    if (url.endsWith("/api/discovery/schedule")) {
      return jsonResponse(schedule);
    }

    return jsonResponse({ detail: "not mocked" }, 404);
  });

  vi.stubGlobal("fetch", fetchMock);
  return { fetchMock, calls, getSchedule: () => schedule };
}

beforeEach(() => {
  localStorage.clear();
  document.documentElement.className = "";
  document.documentElement.lang = "en";
  document.documentElement.setAttribute("dir", "ltr");
  window.history.replaceState(null, "", "/discovery");
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("discovery runs", () => {
  it.each([
    ["en", "View all saved jobs", "/jobs?view=saved"],
    ["ru", "Все сохранённые вакансии", "/ru/jobs?view=saved"],
    ["he", "כל המשרות השמורות", "/he/jobs?view=saved"],
  ] as const)("opens the saved view in %s", async (locale, label, href) => {
    installFetch();
    render(createElement(DiscoveryPage, { locale }));
    expect(await screen.findByRole("link", { name: label })).toHaveAttribute("href", href);
  });

  it("recovers a queued run after reload without creating another run", async () => {
    window.history.replaceState(null, "", `/discovery?run_id=${BASE_RUN.id}`);
    const { calls } = installFetch({ runs: [runView({ status: "queued", started_at: null })] });
    const first = render(createElement(DiscoveryPage, { locale: "en" }));
    const start = await screen.findByRole("button", { name: "Start this queued run" });
    expect(calls.filter((call) => call.method === "POST")).toHaveLength(0);
    await userEvent.setup().click(start);
    await waitFor(() => expect(within(screen.getByTestId("discovery-current")).getByText("Active")).toBeInTheDocument());
    first.unmount();
    render(createElement(DiscoveryPage, { locale: "en" }));
    await waitFor(() => expect(within(screen.getByTestId("discovery-current")).getByText("Active")).toBeInTheDocument());
    expect(screen.queryByRole("button", { name: "Start this queued run" })).not.toBeInTheDocument();
    expect(calls.filter((call) => call.method === "POST").map((call) => call.url)).toEqual([
      `/api/discovery/runs/${BASE_RUN.id}/execute`,
    ]);
  });

  it("does not replay a queued run that is already active at the fresh status read", async () => {
    const { calls } = installFetch({
      runs: [runView({ status: "queued", started_at: null })],
      override: (url, method) => url.endsWith(`/runs/${BASE_RUN.id}`) && method === "GET"
        ? jsonResponse(runView()) : undefined,
    });
    render(createElement(DiscoveryPage, { locale: "en" }));
    await userEvent.setup().click(await screen.findByRole("button", { name: "Start this queued run" }));
    await waitFor(() => expect(within(screen.getByTestId("discovery-current")).getByText("Active")).toBeInTheDocument());
    expect(calls.filter((call) => call.method === "POST")).toHaveLength(0);
  });

  it("keeps one queued execution pending while allowing Stop", async () => {
    let finish!: (value: Response) => void;
    const pending = new Promise<Response>((resolve) => { finish = resolve; });
    const { calls } = installFetch({
      runs: [runView({ status: "queued", started_at: null })],
      override: (url) => url.endsWith("/execute") ? pending : undefined,
    });
    const user = userEvent.setup();
    render(createElement(DiscoveryPage, { locale: "en" }));
    await user.click(await screen.findByRole("button", { name: "Start this queued run" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Start this queued run" })).toBeDisabled());
    await user.click(screen.getByRole("button", { name: "Start this queued run" }));
    expect(screen.getByRole("button", { name: "Stop" })).toBeEnabled();
    expect(calls.filter((call) => call.url.endsWith("/execute"))).toHaveLength(1);
    await act(async () => { finish(jsonResponse({ run: runView(), results: [] })); });
  });

  it("shows a source refusal even when the event has a generic message", async () => {
    installFetch({ events: { [BASE_RUN.id]: [eventView(1, {
      message: "source failures",
      details: { failures: [{ source: "lever", reason: "Provider declined this request", refused: true }] },
    })] } });
    render(createElement(DiscoveryPage, { locale: "en" }));
    expect(await screen.findByText(/Provider declined this request/)).toHaveTextContent("lever");
  });

  it("prevents another Start while the existing queued execution is pending", async () => {
    let finish!: (value: Response) => void;
    const pending = new Promise<Response>((resolve) => { finish = resolve; });
    const { calls } = installFetch({
      runs: [runView({ status: "queued" })],
      override: (url, method) => url.endsWith("/execute") ? pending
        : url.endsWith("/discovery/runs") && method === "POST" ? jsonResponse(runView()) : undefined,
    });
    const user = userEvent.setup();
    render(createElement(DiscoveryPage, { locale: "en" }));
    await user.click(await screen.findByRole("button", { name: "Start this queued run" }));
    expect(screen.getByRole("button", { name: "Start with defaults" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Start run" })).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "Start with defaults" }));
    expect(calls.filter((call) => call.method === "POST").map((call) => call.url)).toEqual([
      `/api/discovery/runs/${BASE_RUN.id}/execute`,
    ]);
    await act(async () => { finish(jsonResponse({ run: runView(), results: [] })); });
  });

  it.each(["unavailable", "wrong UUID"])("does not execute an active run after a %s recovery read", async (failure) => {
    let reads = 0;
    const { calls } = installFetch({
      runs: [runView({ status: "queued" })],
      override: (url, method) => {
        if (!url.endsWith(`/runs/${BASE_RUN.id}`) || method !== "GET") return;
        reads += 1;
        if (reads === 1) return failure === "unavailable"
          ? jsonResponse({ detail: "synthetic unavailable" }, 503)
          : jsonResponse(runView({ id: "22222222-2222-2222-2222-222222222222" }));
        return jsonResponse(runView());
      },
    });
    const user = userEvent.setup();
    render(createElement(DiscoveryPage, { locale: "en" }));
    await user.click(await screen.findByRole("button", { name: "Start this queued run" }));
    await user.click(await screen.findByRole("button", { name: "Retry this run" }));
    await waitFor(() => expect(within(screen.getByTestId("discovery-current")).getByText("Active")).toBeInTheDocument());
    expect(calls.filter((call) => call.method === "POST")).toHaveLength(0);
  });

  it("allows Stop to cancel a held recovery read without later executing the run", async () => {
    let finish!: (value: Response) => void;
    const pending = new Promise<Response>((resolve) => { finish = resolve; });
    const { calls } = installFetch({
      runs: [runView({ status: "queued" })],
      override: (url, method) => url.endsWith(`/runs/${BASE_RUN.id}`) && method === "GET" ? pending : undefined,
    });
    const user = userEvent.setup();
    render(createElement(DiscoveryPage, { locale: "en" }));
    await user.click(await screen.findByRole("button", { name: "Start this queued run" }));
    const stop = screen.getByRole("button", { name: "Stop" });
    expect(stop).toBeEnabled();
    await user.click(stop);
    await user.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Stop run" }));
    await waitFor(() => expect(within(screen.getByTestId("discovery-current")).getByText("Stopped")).toBeInTheDocument());
    await act(async () => { finish(jsonResponse(runView({ status: "queued" }))); });
    expect(within(screen.getByTestId("discovery-current")).getByText("Stopped")).toBeInTheDocument();
    expect(calls.filter((call) => call.method === "POST").map((call) => call.url)).toEqual([
      `/api/discovery/runs/${BASE_RUN.id}/stop`,
    ]);
  });

  it("restores focus after cancelling or completing the Stop dialog", async () => {
    installFetch();
    const user = userEvent.setup();
    render(createElement(DiscoveryPage, { locale: "en" }));
    const stop = await screen.findByRole("button", { name: "Stop" });
    await user.click(stop);
    await screen.findByRole("dialog");
    await user.keyboard("{Escape}");
    await waitFor(() => expect(stop).toHaveFocus());
    await user.click(stop);
    await user.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Stop run" }));
    await waitFor(() => expect(within(screen.getByTestId("discovery-current")).getByText("Stopped")).toBeInTheDocument());
    await waitFor(() => expect(screen.getByTestId("discovery-current")).toHaveFocus());
  });

  it("selects the recovered run instead of leaving another run's log and results visible", async () => {
    const previous = runView({ id: "22222222-2222-2222-2222-222222222222", status: "completed" });
    window.history.replaceState(null, "", `/discovery?run_id=${previous.id}`);
    installFetch({ runs: [runView({ status: "queued" }), previous] });
    render(createElement(DiscoveryPage, { locale: "en" }));
    await screen.findByRole("heading", { name: "Log for 22222222" });
    await userEvent.setup().click(await screen.findByRole("button", { name: "Start this queued run" }));
    await screen.findByRole("heading", { name: "Log for 11111111" });
    expect(new URL(window.location.href).searchParams.get("run_id")).toBe(BASE_RUN.id);
  });

  it("does not execute when creating a run returns an already active run", async () => {
    const { calls } = installFetch({ runs: [], override: (url, method) =>
      url.endsWith("/discovery/runs") && method === "POST" ? jsonResponse(runView()) : undefined,
    });
    render(createElement(DiscoveryPage, { locale: "en" }));
    await screen.findByTestId("discovery-no-run");
    await userEvent.setup().click(screen.getByRole("button", { name: "Start with defaults" }));
    await waitFor(() => expect(within(screen.getByTestId("discovery-current")).getByText("Active")).toBeInTheDocument());
    expect(calls.filter((call) => call.url.endsWith("/execute"))).toHaveLength(0);
  });

  it("keeps a saved 97 out of a queued run and restores the selected run on reload", async () => {
    const previous = runView({ id: "22222222-2222-2222-2222-222222222222", status: "completed" });
    const queued = runView({ status: "queued" });
    const item = {
      id: "older", title: "Earlier job", company: "Example", score: 97, score_origin: "reused",
      url: "https://jobs.example.test/older", attribution: "Example", source: "example",
      source_job_id: null, location: null, work_type: null, salary_min: null, salary_max: null,
      salary_currency: null, salary_period: null, keywords: [], description: "",
      posted_at: null, collected_at: previous.created_at, first_seen_at: previous.created_at,
      last_seen_at: previous.created_at, action: "open", archived: false, duplicate: null,
    };
    const { calls } = installFetch({ runs: [queued, previous], override: (url) => {
      const request = new URL(url, "http://localhost");
      if (request.pathname !== "/api/jobs") return;
      const id = request.searchParams.get("run_id");
      const earlier = id === previous.id;
      const items = earlier || id === null ? [item] : [];
      return jsonResponse({
        items, total: items.length, page: 1, page_size: 5, has_next: false, scope: id ? "run" : "saved",
        run: { id, state: earlier ? "ok" : "queued", status: earlier ? "completed" : "queued", observed_count: items.length },
      });
    } });
    const first = render(createElement(DiscoveryPage, { locale: "en" }));
    await screen.findByText("Queued for discovery.");
    expect(screen.queryByText(/Earlier job/)).toBeNull();
    await userEvent.setup().click(screen.getByRole("button", { name: "View log for 22222222" }));
    await screen.findByText(/Previously saved score 97/);
    expect(new URL(window.location.href).searchParams.get("run_id")).toBe(previous.id);
    first.unmount();
    render(createElement(DiscoveryPage, { locale: "en" }));
    await screen.findByText(/Previously saved score 97/);
    expect(await within(screen.getByTestId("discovery-log-status")).findByText("Completed")).toBeInTheDocument();
    expect(calls.filter((call) => call.url.includes("/api/jobs?")).every((call) =>
      new URL(call.url, "http://localhost").searchParams.has("run_id"))).toBe(true);
  });

  it.each([
    ["completed", "completed_at"],
    ["failed", "stopped_at"],
  ] as const)("ends the %s timeline at the persisted timestamp", async (status, field) => {
    const ended = "2026-12-08T08:07:00Z";
    installFetch({ runs: [{ ...runView({ status }), [field]: ended }] });
    render(createElement(DiscoveryPage, { locale: "en" }));
    const current = await screen.findByTestId("discovery-current");
    await waitFor(() => expect(current.querySelector(`time[datetime="${ended}"]`)).toBeInTheDocument());
  });

  it("test_loads_the_real_run_with_usage_against_its_own_limits", async () => {
    const { fetchMock } = installFetch({
      events: { [BASE_RUN.id]: [eventView(1), eventView(2, { kind: "usage" })] },
    });
    render(createElement(DiscoveryPage, { locale: "en" }));

    expect(screen.getByRole("heading", { level: 1, name: "Discovery" })).toBeInTheDocument();
    await waitFor(() =>
      expect(
        within(screen.getByTestId("discovery-current")).getByText("Active"),
      ).toBeInTheDocument(),
    );
    const card = within(screen.getByTestId("discovery-current"));
    expect(card.getByText("3 of 10")).toBeInTheDocument();
    expect(card.getByText("40 of 1,000")).toBeInTheDocument();
    expect(card.getByText("12 of 60")).toBeInTheDocument();
    expect(screen.getAllByText("11111111").length).toBeGreaterThanOrEqual(1);

    const urls = fetchMock.mock.calls.map(([input]) => String(input));
    expect(urls.some((url) => url.includes("/api/discovery/runs?page=1"))).toBe(true);
    expect(urls.some((url) => url.endsWith("/api/discovery/schedule"))).toBe(true);

    const log = await screen.findByTestId("discovery-events");
    const entries = within(log).getAllByRole("listitem");
    expect(entries).toHaveLength(2);
    expect(entries[0]).toHaveTextContent("#1");
    expect(entries[1]).toHaveTextContent("#2");
  });

  it("test_start_sends_the_bounded_limits_and_invalid_values_never_reach_the_api", async () => {
    const user = userEvent.setup();
    const { calls } = installFetch({ runs: [] });
    render(createElement(DiscoveryPage, { locale: "en" }));

    expect(await screen.findByTestId("discovery-no-run")).toBeInTheDocument();
    expect(screen.getByText("No discovery run yet")).toBeInTheDocument();

    const wall = screen.getByLabelText("Wall time (seconds)");
    await user.clear(wall);
    await user.type(wall, "0");
    await user.click(screen.getByRole("button", { name: "Start run" }));
    expect(await screen.findByTestId("discovery-limits-error")).toBeInTheDocument();
    expect(calls.some((call) => call.method === "POST" && call.url.includes("/discovery/runs"))).toBe(
      false,
    );

    await user.clear(wall);
    await user.type(wall, "600");
    const network = screen.getByLabelText("Network calls");
    await user.clear(network);
    await user.type(network, "20");
    const tokens = screen.getByLabelText("Tokens");
    await user.clear(tokens);
    await user.type(tokens, "500");
    await user.click(screen.getByRole("button", { name: "Start run" }));

    await waitFor(() =>
      expect(
        within(screen.getByTestId("discovery-current")).getByText("Active"),
      ).toBeInTheDocument(),
    );
    const posted = calls.find(
      (call) => call.method === "POST" && call.url.endsWith("/api/discovery/runs"),
    );
    expect(posted?.body).toEqual({
      mode: "lite",
      limits: { max_wall_seconds: 600, max_network_calls: 20, max_tokens: 500 },
    });
  });

  it("test_start_with_defaults_uses_lite_limits_without_editing_fields", async () => {
    const user = userEvent.setup();
    const { calls } = installFetch({ runs: [] });
    render(createElement(DiscoveryPage, { locale: "en" }));

    expect(await screen.findByTestId("discovery-no-run")).toBeInTheDocument();
    expect(screen.getByLabelText("Wall time (seconds)")).toHaveValue("3600");
    expect(screen.getByLabelText("Network calls")).toHaveValue("500");
    expect(screen.getByLabelText("Tokens")).toHaveValue("200000");

    await user.click(screen.getByRole("button", { name: "Start with defaults" }));

    await waitFor(() =>
      expect(
        within(screen.getByTestId("discovery-current")).getByText("Active"),
      ).toBeInTheDocument(),
    );
    const posted = calls.find(
      (call) => call.method === "POST" && call.url.endsWith("/api/discovery/runs"),
    );
    expect(posted?.body).toEqual({
      mode: "lite",
      limits: { max_wall_seconds: 3600, max_network_calls: 500, max_tokens: 200000 },
    });
    // Same execute/worker path as the form start (no second run model).
    expect(
      calls.some(
        (call) =>
          call.method === "POST" &&
          call.url.endsWith("/api/discovery/runs/99999999-9999-9999-9999-999999999999/execute"),
      ),
    ).toBe(true);
  });

  it("test_pause_resume_and_stop_change_the_run_with_reason", async () => {
    const user = userEvent.setup();
    const { calls, getSchedule } = installFetch({
      runs: [runView()],
      events: { [BASE_RUN.id]: [] },
    });
    render(createElement(DiscoveryPage, { locale: "en" }));

    await user.click(await screen.findByRole("button", { name: "Pause" }));
    await waitFor(() =>
      expect(within(screen.getByTestId("discovery-current")).getByText("Paused")).toBeInTheDocument(),
    );
    expect(
      calls.some((call) => call.method === "POST" && call.url.endsWith(`${BASE_RUN.id}/pause`)),
    ).toBe(true);
    expect(getSchedule().enabled).toBe(false);

    await user.click(screen.getByRole("button", { name: "Resume" }));
    await waitFor(() =>
      expect(within(screen.getByTestId("discovery-current")).getByText("Active")).toBeInTheDocument(),
    );

    await waitFor(() => expect(calls.some((call) =>
      call.method === "POST" && call.url.endsWith(BASE_RUN.id + "/execute"),
    )).toBe(true));

    await user.click(screen.getByRole("button", { name: "Stop" }));
    const dialog = await screen.findByRole("dialog");
    await user.type(within(dialog).getByLabelText("Reason (optional)"), "enough for today");
    await user.click(within(dialog).getByRole("button", { name: "Stop run" }));

    await waitFor(() =>
      expect(within(screen.getByTestId("discovery-current")).getByText("Stopped")).toBeInTheDocument(),
    );
    expect(within(screen.getByTestId("discovery-current")).getByText("Stopped by the user")).toBeInTheDocument();
    expect(screen.getByText("Reason: enough for today")).toBeInTheDocument();
    const stopped = calls.find(
      (call) => call.method === "POST" && call.url.endsWith(`${BASE_RUN.id}/stop`),
    );
    expect(stopped?.body).toEqual({ reason: "enough for today" });
    expect(screen.queryByRole("button", { name: "Resume" })).not.toBeInTheDocument();
  });

  it("clears execution recovery after a failed retry read and a completed poll", async () => {
    vi.useFakeTimers({ toFake: ["setInterval", "clearInterval"] });
    let reads = 0;
    const id = "99999999-9999-9999-9999-999999999999";
    const { calls } = installFetch({
      runs: [],
      override: (url, method) => {
        if (url.endsWith("/execute")) return jsonResponse({ detail: "synthetic unavailable" }, 503);
        if (url.endsWith("/runs/" + id) && method === "GET") {
          reads += 1;
          if (reads === 1) return jsonResponse({ detail: "synthetic unavailable" }, 503);
          return jsonResponse(runView({ id, status: "completed", finished_at: "2026-12-08T08:10:00Z" }));
        }
      },
    });
    const user = userEvent.setup();
    render(createElement(DiscoveryPage, { locale: "en" }));
    await screen.findByTestId("discovery-no-run");
    await user.click(screen.getByRole("button", { name: "Start with defaults" }));
    expect(await screen.findByTestId("discovery-control-error")).toHaveTextContent("could not be confirmed");
    await user.click(screen.getByRole("button", { name: "Retry this run" }));
    expect(reads).toBe(1);
    expect(screen.getByTestId("discovery-control-error")).toHaveTextContent("could not be confirmed");
    await act(async () => { vi.advanceTimersByTime(5000); });
    await waitFor(() => expect(within(screen.getByTestId("discovery-current")).getByText("Completed")).toBeInTheDocument());
    expect(screen.queryByTestId("discovery-control-error")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Retry this run" })).not.toBeInTheDocument();
    expect(calls.filter((call) => call.method === "POST" && call.url.endsWith("/discovery/runs"))).toHaveLength(1);
    expect(calls.filter((call) => call.url.endsWith("/execute"))).toHaveLength(1);
  });

  it("keeps Stop available and ignores the previous execution after Stop succeeds", async () => {
    const id = "99999999-9999-9999-9999-999999999999";
    let finish!: (value: Response) => void;
    const pending = new Promise<Response>((resolve) => { finish = resolve; });
    installFetch({ runs: [], override: (url) => url.endsWith("/execute") ? pending : undefined });
    const user = userEvent.setup();
    render(createElement(DiscoveryPage, { locale: "en" }));
    await screen.findByTestId("discovery-no-run");
    await user.click(screen.getByRole("button", { name: "Start with defaults" }));
    const stop = await screen.findByRole("button", { name: "Stop" });
    expect(stop).toBeEnabled();
    await user.click(stop);
    await user.click(within(await screen.findByRole("dialog")).getByRole("button", { name: "Stop run" }));
    await waitFor(() => expect(within(screen.getByTestId("discovery-current")).getByText("Stopped")).toBeInTheDocument());
    await act(async () => {
      finish(jsonResponse({ run: runView({ id, status: "active" }) }));
      await pending;
    });
    expect(within(screen.getByTestId("discovery-current")).getByText("Stopped")).toBeInTheDocument();
  });

  it("test_history_filter_and_paging_request_real_pages_and_rows_select_the_log", async () => {
    const user = userEvent.setup();
    const runs = Array.from({ length: 25 }, (_, index) =>
      runView({
        id: `${String(index + 1).padStart(8, "0")}-1111-1111-1111-111111111111`,
        status: index % 2 === 0 ? "completed" : "paused",
        started_at: "2026-12-08T07:00:00Z",
        finished_at: "2026-12-08T07:30:00Z",
      }),
    );
    const { calls } = installFetch({ runs, events: {} });
    render(createElement(DiscoveryPage, { locale: "en" }));

    expect(await screen.findByText("25 runs")).toBeInTheDocument();
    // The initial page_size=5 history fetch and the settled page_size=10
    // fetch both report total=25, so "25 runs" can appear before pagination
    // settles at 3 pages. Await the settled pagination text instead of a
    // synchronous getByText that races the second history render.
    expect(await screen.findByText("Page 1 of 3")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Next" }));
    await waitFor(() =>
      expect(
        calls.some(
          (call) =>
            call.url.includes("/api/discovery/runs?") &&
            call.url.includes("page=2") &&
            call.url.includes("page_size=10"),
        ),
      ).toBe(true),
    );

    await user.click(screen.getByRole("combobox", { name: "Status" }));
    await user.click(await screen.findByRole("option", { name: "Paused" }));
    await waitFor(() =>
      expect(
        calls.some(
          (call) =>
            call.url.includes("/api/discovery/runs?") &&
            call.url.includes("status=paused") &&
            call.url.includes("page=1"),
        ),
      ).toBe(true),
    );
    expect(await screen.findByText("12 runs")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "View log for 00000002" }));
    await waitFor(() =>
      expect(
        calls.some((call) =>
          call.url.includes("/api/discovery/runs/00000002-1111-1111-1111-111111111111/events"),
        ),
      ).toBe(true),
    );
    expect(screen.getByTestId("discovery-logs")).toHaveFocus();
    expect(screen.getByRole("heading", { level: 2, name: "Log for 00000002" })).toBeInTheDocument();
  });

  it("test_event_log_polls_with_a_cursor_and_reconnects_honestly", async () => {
    vi.useFakeTimers();
    const flush = async (ms = 0) => {
      await act(async () => {
        await vi.advanceTimersByTimeAsync(ms);
      });
    };

    const { calls } = installFetch({
      runs: [runView()],
      events: { [BASE_RUN.id]: [eventView(1), eventView(2)] },
      eventsFailures: 1,
    });
    render(createElement(DiscoveryPage, { locale: "en" }));
    await flush(10);

    expect(screen.getByRole("heading", { level: 1, name: "Discovery" })).toBeInTheDocument();
    expect(
      within(screen.getByTestId("discovery-current")).getByText("Active"),
    ).toBeInTheDocument();

    await flush(50);
    expect(screen.getByText(/Log connection lost/)).toBeInTheDocument();

    await flush(3_200);
    expect(screen.getByText("Live")).toBeInTheDocument();
    expect(screen.getByTestId("discovery-events")).toBeInTheDocument();

    await flush(300);
    const log = screen.getByTestId("discovery-events");
    const entries = within(log).getAllByRole("listitem");
    expect(entries.map((entry) => entry.textContent)).toHaveLength(2);
    expect(entries[0]).toHaveTextContent("#1");
    expect(entries[1]).toHaveTextContent("#2");
    expect(
      calls.filter((call) => call.url.includes("/events")).length,
    ).toBeGreaterThanOrEqual(2);
  });

  it("loads every page of a completed run log before stopping", async () => {
    vi.useFakeTimers();
    const { calls } = installFetch({
      runs: [runView({ status: "completed", finished_at: "2026-12-08T08:07:00Z" })],
      events: {
        [BASE_RUN.id]: [eventView(1), eventView(2), eventView(3, { to_status: "completed" })],
      },
      eventsPageSize: 1,
    });
    render(createElement(DiscoveryPage, { locale: "en" }));

    await act(async () => {
      await vi.advanceTimersByTimeAsync(10);
    });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10_000);
    });

    const log = within(screen.getByTestId("discovery-events"));
    expect(log.getAllByTestId("discovery-event-sequence").map((entry) => entry.textContent))
      .toEqual(["#1", "#2", "#3"]);
    expect(
      calls
        .filter((call) => call.url.includes("/events?"))
        .map((call) => new URL(call.url, "http://localhost").searchParams.get("after")),
    ).toEqual(["0", "1", "2", "3"]);
  });

  it("test_schedule_toggle_and_cadence_are_written_to_the_schedule_endpoint", async () => {
    const user = userEvent.setup();
    const { calls } = installFetch({ runs: [runView()], events: { [BASE_RUN.id]: [] } });
    render(createElement(DiscoveryPage, { locale: "en" }));

    const enabled = await screen.findByRole("switch", { name: "Enabled" });
    expect(enabled).not.toBeChecked();
    await user.click(enabled);

    await user.click(screen.getByRole("combobox", { name: "Cadence" }));
    await user.click(await screen.findByRole("option", { name: "Every 6 hours" }));
    await user.click(screen.getByRole("button", { name: "Save schedule" }));

    await waitFor(() => expect(screen.getByText("Schedule saved")).toBeInTheDocument());
    const put = calls.find(
      (call) => call.method === "PUT" && call.url.endsWith("/api/discovery/schedule"),
    );
    expect(put?.body).toEqual({ enabled: true, interval_seconds: 21_600, mode: "lite" });
    expect(screen.getByText("Next run")).toBeInTheDocument();
  });

  it("test_a_stale_control_conflict_is_reported_and_reloads_the_history", async () => {
    const user = userEvent.setup();
    const { calls } = installFetch({
      runs: [runView()],
      events: { [BASE_RUN.id]: [] },
      override: (url, method) =>
        method === "POST" && url.endsWith(`${BASE_RUN.id}/pause`)
          ? jsonResponse({ detail: "run status 'active' cannot become 'paused'" }, 409)
          : undefined,
    });
    render(createElement(DiscoveryPage, { locale: "en" }));

    await user.click(await screen.findByRole("button", { name: "Pause" }));
    const alert = await screen.findByTestId("discovery-control-error");
    expect(alert).toHaveTextContent("The run changed on the server. History was reloaded");
    await waitFor(() =>
      expect(
        calls.filter((call) => call.method === "GET" && call.url.includes("/api/discovery/runs?"))
          .length,
      ).toBeGreaterThanOrEqual(2),
    );
    expect(
      within(screen.getByTestId("discovery-current")).getByText("Active"),
    ).toBeInTheDocument();
  });

  it("test_load_failure_is_explicit_and_retry_recovers", async () => {
    const user = userEvent.setup();
    let broken = true;
    installFetch({
      runs: [runView()],
      events: { [BASE_RUN.id]: [] },
      override: (url, method) =>
        broken && method === "GET" && url.endsWith("/api/discovery/schedule")
          ? jsonResponse({ detail: "boom" }, 500)
          : undefined,
    });
    render(createElement(DiscoveryPage, { locale: "en" }));

    expect(await screen.findByTestId("discovery-error")).toHaveTextContent(
      "Discovery could not load",
    );
    broken = false;
    await user.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() =>
      expect(
        within(screen.getByTestId("discovery-current")).getByText("Active"),
      ).toBeInTheDocument(),
    );
    expect(screen.queryByTestId("discovery-error")).not.toBeInTheDocument();
  });

  it("test_russian_and_hebrew_copy_render_from_the_lane", async () => {
    installFetch({ runs: [runView()], events: { [BASE_RUN.id]: [] } });
    const { unmount } = render(createElement(DiscoveryPage, { locale: "ru" }));
    expect(screen.getByRole("heading", { level: 1, name: "Поиск" })).toBeInTheDocument();
    expect(
      within(await screen.findByTestId("discovery-current")).getByText("Выполняется"),
    ).toBeInTheDocument();
    expect(screen.getByText("3 из 10")).toBeInTheDocument();
    unmount();

    render(createElement(DiscoveryPage, { locale: "he" }));
    expect(
      within(await screen.findByTestId("discovery-current")).getByText("פעילה"),
    ).toBeInTheDocument();
    expect(screen.getByRole("heading", { level: 1, name: "גילוי" })).toBeInTheDocument();
    await waitFor(() => expect(document.documentElement.dir).toBe("rtl"));
  });
});
