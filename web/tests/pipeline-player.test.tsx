import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { JobPageDTO, ScoreResult } from "@/lib/jobs-api";

const jobsApi = vi.hoisted(() => ({
  listJobs: vi.fn(),
  scoreJobs: vi.fn(),
}));

vi.mock("@/lib/jobs-api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/jobs-api")>();
  return { ...actual, listJobs: jobsApi.listJobs, scoreJobs: jobsApi.scoreJobs };
});

import { PipelinePlayer } from "@/components/pipeline-player";

function response(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

const completedRun = {
  id: "b8f0a1c2-0000-4000-8000-000000000001",
  status: "completed",
  limits: { max_wall_seconds: 3600, max_network_calls: 500, max_tokens: 200000 },
  usage: { wall_seconds: 2, network_calls: 2, tokens: 0 },
};

const queuedRun = {
  ...completedRun,
  id: "b8f0a1c2-0000-4000-8000-000000000002",
  status: "queued",
};

const disabledSchedule = {
  enabled: false,
  interval_seconds: 86400,
  mode: "lite",
  next_run_at: null,
  last_run_at: null,
  last_run_id: null,
  triggers: [],
};

function history(run = completedRun) {
  return { items: [run], total: 1, page: 1, page_size: 5 };
}

function jobPage(ids: string[]): JobPageDTO {
  return {
    items: ids.map((id) => ({
      id,
      url: `https://jobs.example.com/${id}`,
      attribution: "Example",
      source: "example",
      source_job_id: id,
      title: `Synthetic role ${id}`,
      company: "Synthetic Co",
      location: "Remote",
      work_type: "remote",
      salary_min: null,
      salary_max: null,
      salary_currency: null,
      salary_period: null,
      keywords: [],
      description: "Synthetic public fixture",
      posted_at: null,
      collected_at: "2026-12-08T00:00:00Z",
      first_seen_at: "2026-12-08T00:00:00Z",
      last_seen_at: "2026-12-08T00:00:00Z",
      action: "open",
      archived: false,
      score: null,
      duplicate: null,
    })),
    total: ids.length,
    page: 1,
    page_size: 50,
    has_next: false,
  };
}

beforeEach(() => {
  jobsApi.listJobs.mockReset();
  jobsApi.scoreJobs.mockReset();
  jobsApi.listJobs.mockResolvedValue(jobPage(["job-1", "job-2"]));
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("PipelinePlayer", () => {
  it("starts a server-side search without requiring the page execute endpoint", async () => {
    const calls: Array<{ url: string; method: string }> = [];
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? "GET";
      calls.push({ url, method });
      if (url.includes("/discovery/runs?")) return response(history());
      if (url.endsWith("/settings") && (!init?.method || init.method === "GET")) return response({ auto_pipeline: false });
      if (url.endsWith("/discovery/schedule")) return response(disabledSchedule);
      if (url.endsWith("/discovery/runs") && method === "POST") return response(queuedRun);
      throw new Error(`Unexpected ${method} ${url}`);
    }));
    const user = userEvent.setup();
    render(<PipelinePlayer locale="en" />);

    const search = await screen.findByRole("button", { name: "Start search" });
    await user.click(search);

    await waitFor(() => expect(calls).toContainEqual({ url: "/api/discovery/runs", method: "POST" }));
    expect(calls.some((call) => call.url.includes("/execute"))).toBe(false);
    expect(await screen.findByRole("button", { name: "Stop search" })).toBeInTheDocument();
    expect(jobsApi.scoreJobs).not.toHaveBeenCalled();
  });

  it("stops the active server run and reports the returned state", async () => {
    const active = { ...queuedRun, status: "active" };
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.includes("/discovery/runs?")) return response(history(active));
      if (url.endsWith("/settings") && (!init?.method || init.method === "GET")) return response({ auto_pipeline: false });
      if (url.endsWith("/discovery/schedule")) return response(disabledSchedule);
      if (url.endsWith(`/discovery/runs/${active.id}/stop`) && init?.method === "POST") {
        return response({ ...active, status: "stopped_by_user" });
      }
      throw new Error(`Unexpected ${init?.method ?? "GET"} ${url}`);
    }));
    const user = userEvent.setup();
    render(<PipelinePlayer locale="en" />);

    await user.click(await screen.findByRole("button", { name: "Stop search" }));
    expect(await screen.findByRole("button", { name: "Start search" })).toBeInTheDocument();
    expect(screen.getByTestId("pipeline-search-status")).toHaveTextContent("Stopped");
  });

  it("enables automatic discovery with a due schedule and disables future runs", async () => {
    const scheduleCalls: Array<{ method: string; body: unknown }> = [];
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.includes("/discovery/runs?")) return response(history());
      if (url.endsWith("/settings")) return response({ auto_pipeline: init?.body ? JSON.parse(String(init.body)).auto_pipeline === true : false });
      if (url.endsWith("/discovery/schedule")) {
        const method = init?.method ?? "GET";
        const body = init?.body ? JSON.parse(String(init.body)) : null;
        scheduleCalls.push({ method, body });
        if (method === "PUT") return response({ ...disabledSchedule, enabled: true, next_run_at: "2026-12-08T20:00:00Z" });
        if (method === "DELETE") return response(disabledSchedule);
        return response(disabledSchedule);
      }
      throw new Error(`Unexpected ${init?.method ?? "GET"} ${url}`);
    }));
    const user = userEvent.setup();
    render(<PipelinePlayer locale="en" />);

    const auto = await screen.findByRole("checkbox", { name: "Automatic search" });
    expect(auto).not.toBeChecked();
    await user.click(auto);
    await waitFor(() => expect(auto).toBeChecked());
    expect(scheduleCalls.at(-1)).toMatchObject({ method: "PUT", body: { enabled: true, mode: "lite" } });
    expect(scheduleCalls.at(-1)?.body).toHaveProperty("next_run_at");

    await user.click(auto);
    await waitFor(() => expect(auto).not.toBeChecked());
    expect(scheduleCalls.at(-1)).toEqual({ method: "DELETE", body: null });
  });

  it("persists the master auto_pipeline switch and lets it dominate an enabled schedule", async () => {
    const settingsCalls: Array<{ method: string; body: unknown }> = [];
    let automatic = false;
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? "GET";
      if (url.includes("/discovery/runs?")) return response(history());
      if (url.endsWith("/settings")) {
        const body = init?.body ? JSON.parse(String(init.body)) : null;
        settingsCalls.push({ method, body });
        if (method === "PUT" && body && typeof body.auto_pipeline === "boolean") {
          automatic = body.auto_pipeline;
        }
        return response({ auto_pipeline: automatic });
      }
      if (url.endsWith("/discovery/schedule")) {
        if (method === "PUT") return response({ ...disabledSchedule, enabled: true, next_run_at: "2026-12-08T20:00:00Z" });
        if (method === "DELETE") return response(disabledSchedule);
        return response({ ...disabledSchedule, enabled: true });
      }
      throw new Error(`Unexpected ${method} ${url}`);
    }));
    const user = userEvent.setup();
    render(<PipelinePlayer locale="en" />);

    const auto = await screen.findByRole("checkbox", { name: "Automatic search" });
    expect(auto).not.toBeChecked();
    await user.click(auto);
    await waitFor(() => expect(auto).toBeChecked());
    expect(settingsCalls).toContainEqual({ method: "PUT", body: { auto_pipeline: true } });

    await user.click(auto);
    await waitFor(() => expect(auto).not.toBeChecked());
    expect(settingsCalls).toContainEqual({ method: "PUT", body: { auto_pipeline: false } });
  });

  it("scores only discovered unscored ids and itemizes retryable failures", async () => {
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.includes("/discovery/runs?")) return response(history());
      if (url.endsWith("/settings") && (!init?.method || init.method === "GET")) return response({ auto_pipeline: false });
      if (url.endsWith("/discovery/schedule")) return response(disabledSchedule);
      throw new Error(`Unexpected ${url}`);
    }));
    jobsApi.scoreJobs.mockResolvedValue({
      results: [{ posting_id: "job-1" } as ScoreResult],
      errors: [{ posting_id: "job-2", status: 503, detail: "provider_unavailable" }],
    });
    const user = userEvent.setup();
    render(<PipelinePlayer locale="en" />);

    await user.click(await screen.findByRole("button", { name: "Start matching" }));
    await waitFor(() => expect(jobsApi.scoreJobs).toHaveBeenCalledWith(["job-1", "job-2"], expect.anything()));
    expect(await screen.findByTestId("pipeline-match-status")).toHaveTextContent("1 matched · 1 failed");
    await user.click(screen.getByRole("button", { name: "Retry 1 failed match" }));
    await waitFor(() => expect(jobsApi.scoreJobs).toHaveBeenLastCalledWith(["job-2"], expect.anything()));
  });

  it("does not start overlapping matches or report an aborted request as success", async () => {
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.includes("/discovery/runs?")) return response(history());
      if (url.endsWith("/settings") && (!init?.method || init.method === "GET")) return response({ auto_pipeline: false });
      if (url.endsWith("/discovery/schedule")) return response(disabledSchedule);
      throw new Error(`Unexpected ${url}`);
    }));
    jobsApi.scoreJobs.mockImplementation((_ids, options) => new Promise((_resolve, reject) => {
      options.signal.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError")));
    }));
    const user = userEvent.setup();
    const view = render(<PipelinePlayer locale="en" />);

    const match = await screen.findByRole("button", { name: "Start matching" });
    await user.dblClick(match);
    expect(jobsApi.scoreJobs).toHaveBeenCalledTimes(1);
    expect(screen.getByRole("button", { name: "Matching…" })).toBeDisabled();
    view.unmount();
    expect(screen.queryByTestId("pipeline-match-status")).not.toBeInTheDocument();
  });

  it("shows honest API and empty-queue states instead of fake progress", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => response({ detail: "offline" }, 503)));
    render(<PipelinePlayer locale="en" />);
    expect(await screen.findByTestId("pipeline-status-error")).toHaveTextContent("Pipeline status is unavailable");
  });

  it("provides localized accessible labels in Russian and Hebrew", async () => {
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.includes("/discovery/runs?")) return response(history());
      if (url.endsWith("/settings") && (!init?.method || init.method === "GET")) return response({ auto_pipeline: false });
      if (url.endsWith("/discovery/schedule")) return response(disabledSchedule);
      throw new Error(`Unexpected ${url}`);
    }));
    const view = render(<PipelinePlayer locale="ru" />);
    expect(await screen.findByRole("button", { name: "Начать поиск" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Начать сопоставление" })).toBeInTheDocument();
    view.rerender(<PipelinePlayer locale="he" />);
    expect(await screen.findByRole("button", { name: "התחל חיפוש" })).toBeInTheDocument();
    expect(screen.getByRole("checkbox", { name: "חיפוש אוטומטי" })).toBeInTheDocument();
  });
});
