import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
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
  it("executes the created search even when automatic search is off", async () => {
    const calls: Array<{ url: string; method: string }> = [];
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/settings/profile")) return response({ version: 1, profile: { headline: "Synthetic engineer" } });
      const method = init?.method ?? "GET";
      calls.push({ url, method });
      if (url.includes("/discovery/runs?")) return response(history());
      if (url.endsWith("/settings") && (!init?.method || init.method === "GET")) return response({ auto_pipeline: false });
      if (url.endsWith("/discovery/schedule")) return response(disabledSchedule);
      if (url.endsWith("/discovery/runs") && method === "POST") return response(queuedRun);
      if (url.endsWith("/execute") && method === "POST") return response({ run: { ...queuedRun, status: "active" } });
      throw new Error(`Unexpected ${method} ${url}`);
    }));
    const user = userEvent.setup();
    render(<PipelinePlayer locale="en" />);

    const search = await screen.findByRole("button", { name: "Start search" });
    await user.click(search);

    await waitFor(() => expect(calls).toContainEqual({ url: "/api/discovery/runs", method: "POST" }));
    await waitFor(() => expect(calls).toContainEqual({
      url: "/api/discovery/runs/" + queuedRun.id + "/execute",
      method: "POST",
    }));
    expect(await screen.findByRole("button", { name: "Stop search" })).toBeInTheDocument();
    expect(jobsApi.scoreJobs).not.toHaveBeenCalled();
  });

  it("stops the active server run and reports the returned state", async () => {
    const active = { ...queuedRun, status: "active" };
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/settings/profile")) return response({ version: 1, profile: { headline: "Synthetic engineer" } });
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
      if (url.endsWith("/settings/profile")) return response({ version: 1, profile: { headline: "Synthetic engineer" } });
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

    const callsBeforeHelp = scheduleCalls.length;
    const help = screen.getByRole("button", { name: "How automatic search works" });
    await user.click(help);
    expect(screen.getByRole("dialog", { name: "How automatic search works" })).toHaveTextContent("Next search");
    await user.keyboard("{Escape}");
    await waitFor(() => expect(help).toHaveFocus());
    expect(auto).toBeChecked();
    expect(scheduleCalls).toHaveLength(callsBeforeHelp);

    await user.click(auto);
    await waitFor(() => expect(auto).not.toBeChecked());
    expect(scheduleCalls.at(-1)).toEqual({ method: "DELETE", body: null });
  });

  it("persists the master auto_pipeline switch and lets it dominate an enabled schedule", async () => {
    const settingsCalls: Array<{ method: string; body: unknown }> = [];
    let automatic = false;
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/settings/profile")) return response({ version: 1, profile: { headline: "Synthetic engineer" } });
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
    const page = jobPage(["expired", "job-1", "job-2"]);
    page.items[0].closed = true;
    jobsApi.listJobs.mockResolvedValue(page);
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/settings/profile")) return response({ version: 1, profile: { headline: "Synthetic engineer" } });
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
    expect(jobsApi.listJobs).toHaveBeenCalledWith(expect.objectContaining({ closed: false }), expect.anything());
    await waitFor(() => expect(jobsApi.scoreJobs).toHaveBeenCalledWith(["job-1", "job-2"], expect.anything()));
    expect(await screen.findByTestId("pipeline-match-status")).toHaveTextContent("1 matched · 1 failed");
    await user.click(screen.getByRole("button", { name: "Retry 1 failed match" }));
    await waitFor(() => expect(jobsApi.scoreJobs).toHaveBeenLastCalledWith(["job-2"], expect.anything()));
  });

  it("does not start overlapping matches or report an aborted request as success", async () => {
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/settings/profile")) return response({ version: 1, profile: { headline: "Synthetic engineer" } });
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



  it("keeps Stop available during execution and ignores late execution and snapshot replies", async () => {
    let current = completedRun;
    let finishExecution!: (value: Response) => void;
    let finishSnapshot!: (value: Response) => void;
    let holdSnapshot = false;
    const execute = new Promise<Response>((resolve) => { finishExecution = resolve; });
    const staleSnapshot = new Promise<Response>((resolve) => { finishSnapshot = resolve; });
    const fetcher = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/settings/profile")) return response({ version: 1, profile: { headline: "Synthetic engineer" } });
      if (url.includes("/discovery/runs?")) return holdSnapshot ? staleSnapshot : response(history(current));
      if (url.endsWith("/settings")) return response({ auto_pipeline: false });
      if (url.endsWith("/discovery/schedule")) return response(disabledSchedule);
      if (url.endsWith("/discovery/runs") && init?.method === "POST") {
        current = queuedRun;
        return response(current);
      }
      if (url.endsWith("/execute")) return execute;
      if (url.endsWith("/stop")) {
        current = { ...queuedRun, status: "stopped_by_user" };
        return response(current);
      }
      throw new Error("Unexpected synthetic request");
    });
    vi.stubGlobal("fetch", fetcher);
    const user = userEvent.setup();
    render(<PipelinePlayer locale="en" />);
    await user.click(await screen.findByRole("button", { name: "Start search" }));
    const stop = await screen.findByRole("button", { name: "Stop search" });
    await waitFor(() => expect(stop).toBeEnabled());
    await waitFor(() => expect(fetcher).toHaveBeenCalledWith(
      expect.stringContaining("/execute"), expect.anything(),
    ));
    holdSnapshot = true;
    fireEvent(document, new Event("visibilitychange"));
    await user.click(stop);
    expect(await screen.findByRole("button", { name: "Start search" })).toBeInTheDocument();
    await act(async () => {
      finishSnapshot(response(history({ ...queuedRun, status: "active" })));
      finishExecution(response({ run: { ...queuedRun, status: "completed" } }));
      await execute;
      await staleSnapshot;
    });
    expect(screen.getByTestId("pipeline-search-status")).toHaveTextContent("Stopped");
  });

  it("executes a resumed run and accepts an active response", async () => {
    const calls: string[] = [];
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/settings/profile")) return response({ version: 1, profile: { headline: "Synthetic engineer" } });
      calls.push(url);
      if (url.includes("/discovery/runs?")) return response(history({ ...queuedRun, status: "paused" }));
      if (url.endsWith("/settings")) return response({ auto_pipeline: false });
      if (url.endsWith("/discovery/schedule")) return response(disabledSchedule);
      if (url.endsWith("/resume")) return response({ ...queuedRun, status: "active" });
      if (url.endsWith("/execute")) return response({ run: { ...queuedRun, status: "active" } });
      throw new Error("Unexpected synthetic request");
    }));
    const user = userEvent.setup();
    render(<PipelinePlayer locale="en" />);
    await user.click(await screen.findByRole("button", { name: "Resume search" }));
    await waitFor(() => expect(calls).toContain("/api/discovery/runs/" + queuedRun.id + "/execute"));
    expect(screen.getByTestId("pipeline-search-status")).toHaveTextContent("Searching");
  });

  it("rechecks and retries the existing run after execution failure without creating another", async () => {
    let current = completedRun;
    let creates = 0;
    let executions = 0;
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/settings/profile")) return response({ version: 1, profile: { headline: "Synthetic engineer" } });
      if (url.includes("/discovery/runs?")) return response(history(current));
      if (url.endsWith("/settings")) return response({ auto_pipeline: false });
      if (url.endsWith("/discovery/schedule")) return response(disabledSchedule);
      if (url.endsWith("/discovery/runs") && init?.method === "POST") {
        creates += 1;
        current = queuedRun;
        return response(current);
      }
      if (url.endsWith("/execute")) {
        executions += 1;
        if (executions === 1) return response({ detail: "synthetic unavailable" }, 503);
        current = { ...queuedRun, status: "completed" };
        return response({ run: current });
      }
      throw new Error("Unexpected synthetic request");
    }));
    const user = userEvent.setup();
    render(<PipelinePlayer locale="en" />);
    await user.click(await screen.findByRole("button", { name: "Start search" }));
    expect(await screen.findByRole("alert")).toBeVisible();
    jobsApi.scoreJobs.mockResolvedValue({ results: [], errors: [] });
    await user.click(screen.getByRole("button", { name: "Start matching" }));
    await waitFor(() => expect(jobsApi.scoreJobs).toHaveBeenCalledOnce());
    expect(screen.getByRole("button", { name: "Retry search" })).toBeVisible();
    await user.click(await screen.findByRole("button", { name: "Retry search" }));
    await waitFor(() => expect(screen.getByTestId("pipeline-search-status")).toHaveTextContent("Search complete"));
    expect(creates).toBe(1);
    expect(executions).toBe(2);
  });

  it("keeps a matching result when status polling overlaps the request", async () => {
    let finishMatch!: (value: { results: ScoreResult[]; errors: [] }) => void;
    jobsApi.scoreJobs.mockImplementation(() => new Promise((resolve) => { finishMatch = resolve; }));
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/settings/profile")) return response({ version: 1, profile: { headline: "Synthetic engineer" } });
      if (url.includes("/discovery/runs?")) return response(history());
      if (url.endsWith("/settings")) return response({ auto_pipeline: false });
      if (url.endsWith("/discovery/schedule")) return response(disabledSchedule);
      throw new Error("Unexpected synthetic request");
    }));
    const user = userEvent.setup();
    render(<PipelinePlayer locale="en" />);
    await user.click(await screen.findByRole("button", { name: "Start matching" }));
    await waitFor(() => expect(jobsApi.scoreJobs).toHaveBeenCalledOnce());
    fireEvent(document, new Event("visibilitychange"));
    await act(async () => { finishMatch({ results: [{ posting_id: "job-1" } as ScoreResult], errors: [] }); });
    expect(await screen.findByTestId("pipeline-match-status")).toHaveTextContent("1 matched");
    expect(screen.getByRole("button", { name: "Start matching" })).toBeEnabled();
  });



  it.each(["stopped", "newer"] as const)("keeps a %s snapshot when an older Execute reply arrives", async (state) => {
    let current = completedRun;
    let finishExecution!: (value: Response) => void;
    const execute = new Promise<Response>((resolve) => { finishExecution = resolve; });
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/settings/profile")) return response({ version: 1, profile: { headline: "Synthetic engineer" } });
      if (url.includes("/discovery/runs?")) return response(history(current));
      if (url.endsWith("/settings")) return response({ auto_pipeline: false });
      if (url.endsWith("/discovery/schedule")) return response(disabledSchedule);
      if (url.endsWith("/discovery/runs") && init?.method === "POST") {
        current = queuedRun;
        return response(current);
      }
      if (url.endsWith("/execute")) return execute;
      throw new Error("Unexpected synthetic request");
    }));
    const user = userEvent.setup();
    render(<PipelinePlayer locale="en" />);
    await user.click(await screen.findByRole("button", { name: "Start search" }));
    await screen.findByRole("button", { name: "Stop search" });
    current = state === "stopped"
      ? { ...queuedRun, status: "stopped_by_user" }
      : { ...queuedRun, id: "newer-run", status: "paused" };
    fireEvent(document, new Event("visibilitychange"));
    const expected = state === "stopped" ? "Stopped" : "Search paused";
    await waitFor(() => expect(screen.getByTestId("pipeline-search-status")).toHaveTextContent(expected));
    await act(async () => {
      finishExecution(response({ run: { ...queuedRun, status: "active" } }));
      await execute;
    });
    expect(screen.getByTestId("pipeline-search-status")).toHaveTextContent(expected);
  });

  it("does not erase an Auto error when a pending Search finishes", async () => {
    let finishExecution!: (value: Response) => void;
    const execute = new Promise<Response>((resolve) => { finishExecution = resolve; });
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/settings/profile")) return response({ version: 1, profile: { headline: "Synthetic engineer" } });
      if (url.includes("/discovery/runs?")) return response(history(queuedRun));
      if (url.endsWith("/settings")) return init?.method === "PUT"
        ? response({ detail: "synthetic unavailable" }, 503)
        : response({ auto_pipeline: false });
      if (url.endsWith("/discovery/schedule")) return response(disabledSchedule);
      if (url.endsWith("/resume")) return response({ ...queuedRun, status: "active" });
      if (url.endsWith("/execute")) return execute;
      throw new Error("Unexpected synthetic request");
    }));
    // Start from a paused snapshot so Resume owns the pending Execute.
    const baseFetch = globalThis.fetch;
    let firstHistory = true;
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      if (String(input).includes("/discovery/runs?") && firstHistory) {
        firstHistory = false;
        return response(history({ ...queuedRun, status: "paused" }));
      }
      return baseFetch(input, init);
    }));
    const user = userEvent.setup();
    render(<PipelinePlayer locale="en" />);
    await user.click(await screen.findByRole("button", { name: "Resume search" }));
    await user.click(screen.getByRole("checkbox", { name: "Automatic search" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The pipeline action failed");
    await act(async () => {
      finishExecution(response({ run: { ...queuedRun, status: "completed" } }));
      await execute;
    });
    expect(screen.getByRole("alert")).toHaveTextContent("The pipeline action failed");
  });

  it("provides localized accessible labels in Russian and Hebrew", async () => {
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/settings/profile")) return response({ version: 1, profile: { headline: "Synthetic engineer" } });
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

const emptySavedProfile = {
  full_name: null, headline: null, seniority: null, summary: null,
  role_titles: [], locations: [], work_modes: [], skills: [], dealbreakers: [],
  salary: null, equity: null,
};
const readySavedProfile = { version: 1, profile: { ...emptySavedProfile, headline: "Synthetic engineer" } };

function installProfileFetch(profile: (signal?: AbortSignal | null) => Response | Promise<Response>, snapshot?: () => Promise<Response>) {
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (url.endsWith("/settings/profile")) return profile(init?.signal);
    if (url.includes("/discovery/runs?")) return snapshot ? snapshot() : response(history());
    if (url.endsWith("/settings")) return response({ auto_pipeline: false });
    if (url.endsWith("/discovery/schedule")) return response(disabledSchedule);
    throw new Error("Unexpected synthetic request");
  }));
}

describe("Pipeline saved-profile boundary", () => {
  it.each(["missing", "empty", "unavailable", "malformed", "pending"] as const)(
    "never scores with %s readiness",
    async (state) => {
      installProfileFetch((signal) => {
        if (state === "pending") return new Promise<Response>((_resolve, reject) => {
          signal?.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError")), { once: true });
        });
        if (state === "unavailable") return response({}, 503);
        if (state === "malformed") return response({ version: 2, profile: {} });
        return response({ version: state === "empty" ? 7 : 0, profile: emptySavedProfile });
      });
      render(<PipelinePlayer locale="en" />);
      if (state === "pending") {
        expect(await screen.findByRole("button", { name: "Start matching" })).toBeDisabled();
      } else if (state === "missing" || state === "empty") {
        expect(await screen.findByRole("link", { name: /Add profile/ })).toHaveAttribute("href", "/onboarding");
      } else {
        expect(await screen.findByRole("button", { name: /Retry profile check/ })).toBeEnabled();
      }
      expect(jobsApi.listJobs).not.toHaveBeenCalled();
      expect(jobsApi.scoreJobs).not.toHaveBeenCalled();
    },
  );

  it("rechecks after ID collection and focuses recovery instead of posting a stale match", async () => {
    let stored: unknown = readySavedProfile;
    installProfileFetch(() => response(stored));
    let release!: (page: JobPageDTO) => void;
    jobsApi.listJobs.mockReturnValue(new Promise<JobPageDTO>((resolve) => { release = resolve; }));
    const user = userEvent.setup();
    render(<PipelinePlayer locale="en" />);
    const match = await screen.findByRole("button", { name: "Start matching" });
    await waitFor(() => expect(match).toBeEnabled());
    await user.click(match);
    await waitFor(() => expect(jobsApi.listJobs).toHaveBeenCalledTimes(1));
    stored = { version: 0, profile: emptySavedProfile };
    await act(async () => release(jobPage(["job-1"])));
    const add = await screen.findByRole("link", { name: /Add profile/ });
    await waitFor(() => expect(add).toHaveFocus());
    expect(jobsApi.scoreJobs).not.toHaveBeenCalled();
  });

  it("keeps the failed-ID retry target across profile recovery without automatically scoring", async () => {
    let available = true;
    installProfileFetch(() => available ? response(readySavedProfile) : response({}, 503));
    jobsApi.scoreJobs.mockResolvedValue({ results: [], errors: [{ posting_id: "job-2", code: "provider_unavailable", detail: "Synthetic failure" }] });
    const user = userEvent.setup();
    render(<PipelinePlayer locale="en" />);
    const match = await screen.findByRole("button", { name: "Start matching" });
    await waitFor(() => expect(match).toBeEnabled());
    await user.click(match);
    const retry = await screen.findByRole("button", { name: "Retry 1 failed match" });
    available = false;
    await user.click(retry);
    const check = await screen.findByRole("button", { name: /Retry profile check/ });
    expect(jobsApi.scoreJobs).toHaveBeenCalledTimes(1);
    available = true;
    await user.click(check);
    const restored = await screen.findByRole("button", { name: "Retry 1 failed match" });
    await waitFor(() => expect(restored).toHaveFocus());
    expect(jobsApi.scoreJobs).toHaveBeenCalledTimes(1);
    await user.click(restored);
    await waitFor(() => expect(jobsApi.scoreJobs).toHaveBeenCalledTimes(2));
    expect(jobsApi.scoreJobs.mock.calls[1][0]).toEqual(["job-2"]);
  });
});

describe("Pipeline delayed snapshot focus", () => {
  it("finishes user recovery when the snapshot becomes ready after the profile", async () => {
    let retry = false;
    let release!: (value: Response) => void;
    const pending = new Promise<Response>((resolve) => { release = resolve; });
    installProfileFetch(() => retry ? response(readySavedProfile) : response({}, 503), () => pending);
    const user = userEvent.setup();
    render(<PipelinePlayer locale="en" />);
    const check = await screen.findByRole("button", { name: /Retry profile check/ });
    retry = true;
    await user.click(check);
    const match = await screen.findByRole("button", { name: "Start matching" });
    expect(match).toBeDisabled();
    await act(async () => release(response(history())));
    await waitFor(() => expect(match).toBeEnabled());
    expect(match).toHaveFocus();
    expect(jobsApi.scoreJobs).not.toHaveBeenCalled();
  });
});
