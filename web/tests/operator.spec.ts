import { createElement } from "react";

import { act, cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const routerMock = vi.hoisted(() => ({ push: vi.fn(), replace: vi.fn() }));

vi.mock("next/navigation", () => ({
  usePathname: () => "/operator",
  useRouter: () => routerMock,
}));
vi.mock("next/link", () => ({
  default: ({ href, children, ...props }: { href: string; children: React.ReactNode }) =>
    createElement("a", { href, ...props }, children),
}));

import OperatorPage from "@/components/operator";

const POLL_MS = 20_000;

type RecordedCall = { url: string; method: string };

function jsonResponse(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

type Run = {
  id: string;
  status: string;
  created_at: string;
  updated_at: string;
  started_at: string | null;
  finished_at: string | null;
  wall_seconds: number;
  network_calls: number;
  tokens: number;
};

type MaintenanceRun = {
  run_id: string;
  started_at: string;
  finished_at: string;
  dry_run: boolean;
  removed: Record<string, number>;
  errors: Record<string, string>;
  retained: string[];
};

function runSummary(patch: Partial<Run> = {}): Run {
  return {
    id: "22222222-2222-2222-2222-222222222222",
    status: "completed",
    created_at: "2026-12-08T06:00:00Z",
    updated_at: "2026-12-08T06:20:00Z",
    started_at: "2026-12-08T06:00:00Z",
    finished_at: "2026-12-08T06:20:00Z",
    wall_seconds: 1200,
    network_calls: 7,
    tokens: 55,
    ...patch,
  };
}

function maintenanceRun(patch: Partial<MaintenanceRun> = {}): MaintenanceRun {
  return {
    run_id: "33333333-3333-3333-3333-333333333333",
    started_at: "2026-12-07T03:00:00Z",
    finished_at: "2026-12-07T03:00:02Z",
    dry_run: false,
    removed: { read_notifications: 2, feedback_entries: 1, onboarding_drafts: 0 },
    errors: {},
    retained: ["run_events", "discovery_runs"],
    ...patch,
  };
}

function statusView(patch: {
  database?: unknown;
  model?: unknown;
  currentRun?: Run | null;
  lastFailedRun?: Run | null;
  schedule?: unknown;
  runs?: MaintenanceRun[];
} = {}) {
  return {
    checked_at: "2026-12-08T09:00:00Z",
    mode: "lite",
    health: {
      database: patch.database ?? { state: "ok", code: "query_ok", configured: null, detail: null },
      redis: {
        state: "unknown",
        code: "configured_not_probed",
        configured: true,
        detail: null,
      },
      model:
        patch.model ??
        { state: "ok", code: "model_configured", configured: null, detail: "local/synthetic-model" },
      static_export: { state: "ok", code: "verified", configured: null, detail: null },
      discovery_job: {
        state: "degraded",
        code: "disabled",
        configured: null,
        detail: null,
      },
    },
    current_run: patch.currentRun === undefined ? runSummary() : patch.currentRun,
    last_failed_run: patch.lastFailedRun === undefined ? null : patch.lastFailedRun,
    discovery_schedule: patch.schedule ?? {
      enabled: false,
      interval_seconds: 3600,
      next_run_at: null,
      last_run_at: null,
    },
    maintenance: {
      windows: [
        { policy: "read_notifications", amount: 90, unit: "days", enforced: true },
        { policy: "run_events", amount: 180, unit: "days", enforced: false },
        { policy: "feedback", amount: 500, unit: "entries", enforced: true },
        { policy: "onboarding_draft", amount: 24, unit: "hours", enforced: true },
        { policy: "maintenance_runs", amount: 200, unit: "entries", enforced: true },
      ],
      runs: patch.runs ?? [maintenanceRun()],
      last_run_at: "2026-12-07T03:00:02Z",
    },
  };
}

type Options = {
  status?: ReturnType<typeof statusView>;
  runResponse?: { status: number; body: unknown };
};

function installFetch(options: Options = {}) {
  const calls: RecordedCall[] = [];
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? "GET";
    calls.push({ url, method });

    if (url.endsWith("/api/account")) {
      return jsonResponse({ role: "owner" });
    }
    if (url.includes("/api/healthz")) {
      return jsonResponse({ status: "ok" });
    }
    if (url.endsWith("/api/operator/status")) {
      return jsonResponse(options.status ?? statusView());
    }
    if (url.endsWith("/api/operator/maintenance/run") && method === "POST") {
      const run = options.runResponse ?? {
        status: 200,
        body: {
          run: maintenanceRun({
            run_id: "44444444-4444-4444-4444-444444444444",
            finished_at: "2026-12-08T09:05:00Z",
            removed: { read_notifications: 5, feedback_entries: 0, onboarding_drafts: 1 },
          }),
          maintenance: statusView({
            runs: [
              maintenanceRun({
                run_id: "44444444-4444-4444-4444-444444444444",
                finished_at: "2026-12-08T09:05:00Z",
                removed: { read_notifications: 5, feedback_entries: 0, onboarding_drafts: 1 },
              }),
            ],
          }).maintenance,
        },
      };
      return jsonResponse(run.body, run.status);
    }
    return jsonResponse({ detail: "not mocked" }, 404);
  });

  vi.stubGlobal("fetch", fetchMock);
  return { fetchMock, calls };
}

function statusCalls(calls: RecordedCall[]): number {
  return calls.filter((call) => call.url.endsWith("/api/operator/status")).length;
}

function setVisibility(state: "visible" | "hidden") {
  Object.defineProperty(document, "visibilityState", {
    configurable: true,
    get: () => state,
  });
  document.dispatchEvent(new Event("visibilitychange"));
}

beforeEach(() => {
  localStorage.clear();
  document.documentElement.className = "";
  document.documentElement.lang = "en";
  document.documentElement.setAttribute("dir", "ltr");
  window.history.replaceState(null, "", "/operator");
  setVisibility("visible");
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe("operator page", () => {
  it("shows the scheduled run in Russian before expanding technical details", async () => {
    installFetch({
      status: statusView({
        currentRun: runSummary({ status: "queued" }),
        schedule: { enabled: true, interval_seconds: 86400, next_run_at: "2026-12-09T10:00:00Z" },
      }),
    });
    render(createElement(OperatorPage, { locale: "ru" }));
    const discovery = await screen.findByTestId("operator-discovery");
    expect(within(discovery).getByText("В очереди")).toBeVisible();
    expect(within(discovery).getByText(/Раз в сутки · следующий запуск/)).toBeVisible();
    expect(within(discovery).getByText("Подробности запуска").closest("details")).not.toHaveAttribute("open");
  });

  it("test_operator_health_and_run_now_are_truthful", async () => {
    const user = userEvent.setup();
    const { calls } = installFetch();
    render(createElement(OperatorPage, { locale: "en" }));

    expect(screen.getByRole("heading", { level: 1, name: "System" })).toBeInTheDocument();

    const health = await screen.findByTestId("operator-health");
    expect(within(screen.getByTestId("operator-health-database")).getByText("Healthy")).toBeInTheDocument();
    expect(within(screen.getByTestId("operator-health-redis")).getByText("Unknown")).toBeInTheDocument();
    expect(
      within(screen.getByTestId("operator-health-redis")).getByText("Configured · not probed"),
    ).toBeInTheDocument();
    expect(
      within(screen.getByTestId("operator-health-model")).getByText("local/synthetic-model"),
    ).toBeInTheDocument();
    expect(
      within(screen.getByTestId("operator-health-job")).getByText("Needs attention"),
    ).toBeInTheDocument();
    expect(health).toBeInTheDocument();

    const discovery = screen.getByTestId("operator-discovery");
    expect(within(discovery).getByText("Completed")).toBeVisible();
    await user.click(within(discovery).getByText("Run details"));
    expect(within(discovery).getByText("7")).toBeVisible();
    expect(within(discovery).getByText("55")).toBeInTheDocument();
    expect(within(discovery).getByText(/Disabled · runs only when started manually/)).toBeInTheDocument();
    expect(
      within(discovery).getByText("No failed or limit-stopped runs recorded."),
    ).toBeInTheDocument();

    const windows = screen.getByTestId("operator-windows");
    expect(windows).not.toHaveAttribute("open");
    await user.click(within(windows).getByText("Retention windows"));
    expect(windows).toHaveAttribute("open");
    const notifications = within(windows).getByTestId("operator-window-read_notifications");
    expect(within(notifications).getByText("90 days")).toBeInTheDocument();
    expect(within(notifications).getByText("Enforced")).toBeInTheDocument();
    const runEvents = within(windows).getByTestId("operator-window-run_events");
    expect(within(runEvents).getByText("180 days")).toBeInTheDocument();
    expect(within(runEvents).getByText("Retained")).toBeInTheDocument();
    expect(within(windows).getByText("500 entries")).toBeInTheDocument();

    const history = screen.getByTestId("operator-history");
    expect(within(history).getByText("Read notifications 2, Fit feedback 1, Onboarding drafts 0")).toBeInTheDocument();
    expect(within(history).getByText("run_events, discovery_runs")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Run maintenance now" }));

    const result = await screen.findByTestId("operator-run-result");
    expect(result).toHaveTextContent(
      "Removed 6 records: Read notifications 5, Fit feedback 0, Onboarding drafts 1.",
    );
    expect(result).toHaveTextContent("Retained without purge: Run events, Discovery runs.");
    expect(within(result).queryByTestId("operator-run-errors")).toBeNull();

    await waitFor(() =>
      expect(
        calls.some(
          (call) =>
            call.method === "POST" && call.url.endsWith("/api/operator/maintenance/run"),
        ),
      ).toBe(true),
    );
  });

  it("test_unconfigured_model_and_failed_run_are_reported_not_hidden", async () => {
    installFetch({
      status: statusView({
        model: { state: "unconfigured", code: "model_not_configured", configured: null, detail: null },
        lastFailedRun: runSummary({ id: "55555555-5555-5555-5555-555555555555", status: "limit_reached" }),
      }),
    });
    render(createElement(OperatorPage, { locale: "en" }));

    const model = await screen.findByTestId("operator-health-model");
    expect(within(model).getByText("Not configured")).toBeInTheDocument();
    expect(within(model).getByRole("link", { name: "Choose a model in Settings" })).toHaveAttribute("href", expect.stringContaining("/settings?tab=ai"));

    const failure = screen.getByTestId("operator-last-failure");
    expect(within(failure).getByText("Limit reached")).toBeInTheDocument();
  });

  it("test_run_failure_is_an_error_state_without_fabricated_counts", async () => {
    const user = userEvent.setup();
    installFetch({
      runResponse: { status: 500, body: { detail: "maintenance failed" } },
    });
    render(createElement(OperatorPage, { locale: "en" }));

    await screen.findByTestId("operator-health");
    await user.click(screen.getByRole("button", { name: "Run maintenance now" }));

    const error = await screen.findByTestId("operator-run-error");
    expect(within(error).getByText("Maintenance failed")).toBeInTheDocument();
    expect(screen.queryByTestId("operator-run-result")).toBeNull();
  });

  it("test_background_tab_polling_pauses", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const { calls } = installFetch();
    setVisibility("hidden");
    render(createElement(OperatorPage, { locale: "en" }));

    await screen.findByTestId("operator-health");
    expect(statusCalls(calls)).toBe(1);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(POLL_MS * 3);
    });
    expect(statusCalls(calls)).toBe(1);

    act(() => {
      setVisibility("visible");
    });
    await waitFor(() => expect(statusCalls(calls)).toBe(2));

    await act(async () => {
      await vi.advanceTimersByTimeAsync(POLL_MS);
    });
    await waitFor(() => expect(statusCalls(calls)).toBe(3));
  });
});
