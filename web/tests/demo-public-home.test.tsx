// @vitest-environment-options {"url":"https://demo.hireex.ai/"}

import { act, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const router = vi.hoisted(() => ({ push: vi.fn(), replace: vi.fn() }));
const onboardingRead = vi.hoisted(() => vi.fn());
const pipelineMount = vi.hoisted(() => vi.fn());

vi.mock("next/navigation", () => ({ usePathname: () => "/", useRouter: () => router }));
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

import Home from "@/components/home";

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status, headers: { "content-type": "application/json" },
  });
}

function installFetch(availability: "available" | "503" | "rejected" | Promise<Response>) {
  const fetchMock = vi.fn<(input: RequestInfo | URL, init?: RequestInit) => Promise<Response>>(async (input) => {
    const url = String(input);
    if (url === "/api/account") return json({}, 401);
    if (url === "/api/demo/status") {
      if (typeof availability !== "string") return availability;
      if (availability === "rejected") throw new TypeError("Status unavailable");
      return availability === "available" ? json({ available: true }) : json({}, 503);
    }
    if (url === "/api/healthz") {
      return json({ ready: true, checks: { database: true, migrations: true, static: true } });
    }
    return json({}, 404);
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

function expectNoEditing() {
  expect(document.querySelector('input[type="file"]')).not.toBeInTheDocument();
  expect(document.querySelector("textarea")).not.toBeInTheDocument();
  expect(onboardingRead).not.toHaveBeenCalled();
  expect(pipelineMount).not.toHaveBeenCalled();
  expect(router.replace).not.toHaveBeenCalled();
}

beforeEach(() => {
  localStorage.clear();
  vi.clearAllMocks();
  expect(window.location.hostname).toBe("demo.hireex.ai");
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("public demo guest recovery", () => {
  it.each([true, false])("waits for the demo availability response (available=%s)", async (available) => {
    let respond!: (response: Response) => void;
    const pending = new Promise<Response>((resolve) => { respond = resolve; });
    const fetchMock = installFetch(pending);
    render(<Home locale="en" />);
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith("/api/demo/status", expect.any(Object)));

    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent("Checking the demo…");
    expect(screen.queryByRole("button", { name: "Retry" })).not.toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "View the fictional Job Check" })).not.toBeInTheDocument();
    expect(screen.queryByTestId("home-demo-entry")).not.toBeInTheDocument();
    expectNoEditing();

    await act(async () => { respond(available ? json({ available: true }) : json({}, 503)); });
    if (available) {
      expect(screen.getByRole("button", { name: "Enter the synthetic demo" })).toBeVisible();
      expect(screen.queryByRole("alert")).not.toBeInTheDocument();
      expect(screen.queryByRole("link", { name: "View the fictional Job Check" })).not.toBeInTheDocument();
    } else {
      expect(screen.getByRole("alert")).toHaveTextContent("Could not open the demo.");
      expect(screen.getByRole("button", { name: "Retry" })).toBeVisible();
      expect(screen.getByRole("link", { name: "View the fictional Job Check" })).toHaveAttribute("href", "https://hireex.ai/check/");
    }
    expect(fetchMock.mock.calls.some(([, init]) => init?.method === "POST")).toBe(false);
    expect(fetchMock.mock.calls.filter(([url]) => url === "/api/demo/status")).toHaveLength(1);
  });

  it.each(["503", "rejected"] as const)("offers Retry when the guest availability check is %s", async (availability) => {
    const fetchMock = installFetch(availability);
    render(<Home locale="en" />);
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith("/api/demo/status", expect.any(Object)));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Could not open the demo.");
    expect(alert).toHaveAttribute("aria-busy", "false");
    expect(screen.getByRole("button", { name: "Retry" })).toBeVisible();
    expect(screen.getByRole("link", { name: "View the fictional Job Check" })).toHaveAttribute("href", "https://hireex.ai/check/");
    expect(screen.queryByTestId("home-demo-entry")).not.toBeInTheDocument();
    expectNoEditing();
    expect(fetchMock.mock.calls.some(([, init]) => init?.method === "POST")).toBe(false);
    expect(fetchMock.mock.calls.filter(([url]) => url === "/api/demo/status")).toHaveLength(1);
  });

  it("retains explicit synthetic-demo consent when availability is healthy", async () => {
    const fetchMock = installFetch("available");
    render(<Home locale="en" />);
    expect(await screen.findByTestId("home-demo-entry")).toBeVisible();
    expect(screen.getByRole("button", { name: "Enter the synthetic demo" })).toBeVisible();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Retry" })).not.toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "View the fictional Job Check" })).not.toBeInTheDocument();
    expectNoEditing();
    expect(fetchMock.mock.calls.some(([, init]) => init?.method === "POST")).toBe(false);
  });
});
