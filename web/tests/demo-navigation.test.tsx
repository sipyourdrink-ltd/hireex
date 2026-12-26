import { act, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const router = vi.hoisted(() => ({ push: vi.fn(), replace: vi.fn() }));
const onboardingRead = vi.hoisted(() => vi.fn());
const pipelineMount = vi.hoisted(() => vi.fn());

vi.mock("next/navigation", () => ({
  usePathname: () => "/",
  useRouter: () => router,
}));
vi.mock("next/link", () => ({
  default: ({ href, children, ...props }: { href: string; children: React.ReactNode }) => (
    <a href={href} {...props}>{children}</a>
  ),
}));
vi.mock("@/lib/onboarding", async (importOriginal) => ({
  ...await importOriginal<typeof import("@/lib/onboarding")>(),
  getOnboardingStatus: onboardingRead,
}));
vi.mock("@/lib/use-experience", () => ({
  useExperience: () => ({
    mode: "standard", status: "ready", isLoading: false, isError: false,
    setExperienceMode: async () => true, retry: async () => undefined,
  }),
}));
vi.mock("@/components/pipeline-player", () => ({
  PipelinePlayer: () => {
    pipelineMount();
    return <button>Start search</button>;
  },
}));

import { AppShell } from "@/components/app-shell";
import Home from "@/components/home";
import Onboarding from "@/components/onboarding";

type Mode = "demo" | "regular" | "unavailable" | "rejected";

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status, headers: { "content-type": "application/json" },
  });
}

function installFetch(mode: Mode | Promise<Mode> = "regular", guest = false) {
  const fetchMock = vi.fn<(input: RequestInfo | URL, init?: RequestInit) => Promise<Response>>(async (input) => {
    const url = String(input);
    if (url === "/api/demo/status") {
      const resolved = await mode;
      if (resolved === "rejected") throw new TypeError("Status unavailable");
      if (resolved === "unavailable") return json({}, 503);
      return resolved === "demo" ? json({ available: true }) : json({}, 404);
    }
    if (url === "/api/account") {
      return guest ? json({}, 401) : json({ role: "member", id: "synthetic-user" });
    }
    if (url === "/api/healthz") {
      return json({ ready: true, checks: { database: true, migrations: true, static: true } });
    }
    return json({}, 404);
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

function pendingMode() {
  let resolve!: (mode: Mode) => void;
  const promise = new Promise<Mode>((done) => { resolve = done; });
  return { promise, resolve };
}

function expectNoEditing() {
  expect(document.querySelector('input[type="file"]')).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Start search" })).not.toBeInTheDocument();
  expect(onboardingRead).not.toHaveBeenCalled();
  expect(pipelineMount).not.toHaveBeenCalled();
}

beforeEach(() => {
  localStorage.clear();
  vi.clearAllMocks();
  onboardingRead.mockResolvedValue({
    initialized: false, ready: false, needs_onboarding: true,
    sample_data: false, sample_profile: null, draft: null, recovery: [],
    profile: null, profile_version: null,
    settings: {
      sources: { greenhouse: false, lever: false, ashby: false, remoteok: false },
      onboarding: {
        initialized: false, completed_steps: [], skipped_steps: [],
        llm_provider: null, llm_model: null,
      },
    },
  });
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("read-only demo navigation", () => {
  it.each([
    ["en", "/jobs"], ["ru", "/ru/jobs"], ["he", "/he/jobs"],
  ] as const)("takes authenticated Today to %s Jobs without mounting onboarding", async (locale, path) => {
    const fetchMock = installFetch("demo");
    render(<Home locale={locale} />);
    expectNoEditing();
    await waitFor(() => expect(router.replace).toHaveBeenCalledWith(path));
    expectNoEditing();
    expect(fetchMock.mock.calls.some(([, init]) => init?.method === "POST")).toBe(false);
  });

  it.each([
    ["en", "/jobs"], ["ru", "/ru/jobs"], ["he", "/he/jobs"],
  ] as const)("takes a fresh guest's direct %s onboarding URL to Jobs before any CV flow", async (locale, path) => {
    installFetch("demo", true);
    render(<Onboarding locale={locale} />);
    expectNoEditing();
    await waitFor(() => expect(router.replace).toHaveBeenCalledWith(path));
    expectNoEditing();
    expect(screen.getAllByRole("link").some((link) => link.getAttribute("href") === path)).toBe(true);
  });

  it("keeps the explicit entry for signed-out demo visitors", async () => {
    const fetchMock = installFetch("demo", true);
    render(<Home locale="en" />);
    expect(await screen.findByTestId("home-demo-entry")).toBeVisible();
    expect(screen.getByRole("button", { name: "Enter the synthetic demo" })).toBeVisible();
    expect(router.replace).not.toHaveBeenCalled();
    expectNoEditing();
    expect(fetchMock.mock.calls.some(([, init]) => init?.method === "POST")).toBe(false);
  });

  it.each([Home, Onboarding])("keeps the flow unmounted while mode is pending", async (Page) => {
    const pending = pendingMode();
    installFetch(pending.promise);
    render(<Page locale="en" />);
    await act(async () => { await Promise.resolve(); });
    expectNoEditing();
    expect(router.replace).not.toHaveBeenCalled();

    await act(async () => pending.resolve("demo"));
    await waitFor(() => expect(router.replace).toHaveBeenCalledWith("/jobs"));
    expectNoEditing();
  });

  it.each([
    [Home, "unavailable"], [Home, "rejected"],
    [Onboarding, "unavailable"], [Onboarding, "rejected"],
  ] as const)("does not request a CV when the mode check fails", async (Page, failure) => {
    installFetch(failure);
    render(<Page locale="en" />);
    await screen.findByRole("alert");
    expectNoEditing();
    expect(router.replace).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "Retry" })).toBeVisible();
  });

  it("retains the ordinary app's first-run redirect once regular mode is confirmed", async () => {
    installFetch("regular");
    render(<Home locale="ru" />);
    await waitFor(() => expect(router.replace).toHaveBeenCalledWith("/ru/onboarding"));
    expect(onboardingRead).toHaveBeenCalledTimes(1);
    expect(router.replace).not.toHaveBeenCalledWith("/ru/jobs");
  });

  it("mounts ordinary onboarding only after regular mode is confirmed", async () => {
    const pending = pendingMode();
    installFetch(pending.promise);
    render(<Onboarding locale="en" />);
    await act(async () => { await Promise.resolve(); });
    expectNoEditing();

    await act(async () => pending.resolve("regular"));
    await waitFor(() => expect(document.querySelector('input[type="file"]')).toBeInTheDocument());
    expect(onboardingRead).toHaveBeenCalledTimes(1);
    expect(router.replace).not.toHaveBeenCalled();
  });
});

describe("shared shell mutation controls", () => {
  it.each(["demo", "unavailable", "rejected"] as const)("never mounts the pipeline in %s mode", async (mode) => {
    const fetchMock = installFetch(mode);
    render(<AppShell locale="en" user={{ role: "member" }} currentPath="/settings"><p>Settings</p></AppShell>);
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith("/api/demo/status", expect.any(Object)));
    await act(async () => { await Promise.resolve(); });
    if (mode === "demo") {
      expect(await screen.findByTestId("demo-workspace-notice")).toBeVisible();
    } else {
      expect(screen.getByText("Settings", { selector: "p" })).toBeVisible();
    }
    expect(pipelineMount).not.toHaveBeenCalled();
    expect(screen.queryByRole("button", { name: "Start search" })).not.toBeInTheDocument();
  });

  it("waits for confirmed regular mode before mounting the pipeline", async () => {
    const pending = pendingMode();
    installFetch(pending.promise);
    render(<AppShell locale="en" user={{ role: "member" }} currentPath="/settings"><p>Settings</p></AppShell>);
    await act(async () => { await Promise.resolve(); });
    expect(pipelineMount).not.toHaveBeenCalled();

    await act(async () => pending.resolve("regular"));
    expect(await screen.findByRole("button", { name: "Start search" })).toBeVisible();
  });

  it("still honors a page's explicit pipeline opt-out in regular mode", async () => {
    installFetch("regular");
    render(<AppShell locale="en" user={{ role: "member" }} currentPath="/jobs" showPipeline={false}><p>Jobs</p></AppShell>);
    await act(async () => { await Promise.resolve(); });
    expect(pipelineMount).not.toHaveBeenCalled();
  });
});

describe("demo setup boundaries", () => {
  it.each(["/settings", "/agent", "/he/settings", "/ru/agent"])("keeps setup controls out of %s", async (path) => {
    installFetch("demo");
    render(<AppShell locale="en" user={{ role: "member" }} currentPath={path}><input aria-label="Provider key" /></AppShell>);
    const notice = await screen.findByTestId("demo-workspace-notice");
    expect(notice.querySelector("a")).toHaveAttribute("href", path.replace(/(settings|agent)$/, "jobs"));
    expect(screen.queryByLabelText("Provider key")).not.toBeInTheDocument();
  });
});
