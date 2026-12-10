import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const routerPush = vi.hoisted(() => vi.fn());
const routerRefresh = vi.hoisted(() => vi.fn());
vi.mock("next/navigation", () => ({
  usePathname: () => "/",
  useRouter: () => ({ push: routerPush, refresh: routerRefresh }),
}));
vi.mock("next/link", () => ({
  default: ({ href, children, ...props }: { href: string; children: React.ReactNode }) => (
    <a href={href} {...props}>
      {children}
    </a>
  ),
}));

import { AppShell } from "@/components/app-shell";
import type { ShellUser } from "@/components/navigation";

const owner: ShellUser = { role: "owner" };

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

function installFetch() {
  const fetchMock = vi.fn<(url: unknown, init?: RequestInit) => Promise<Response>>(
    () => new Promise<Response>(() => undefined),
  );
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

type FetchMock = ReturnType<typeof installFetch>;

function urls(fetchMock: FetchMock): string[] {
  return fetchMock.mock.calls.map(([url]) => String(url));
}

function posts(fetchMock: FetchMock): number {
  return fetchMock.mock.calls.filter(
    ([, init]) => init?.method === "POST",
  ).length;
}

function renderShell(props: Partial<React.ComponentProps<typeof AppShell>> = {}) {
  return render(
    <AppShell locale="en" user={null} accountStatus="unavailable" currentPath="/" {...props}>
      <p>Shell content</p>
    </AppShell>,
  );
}

let fetchMock: FetchMock;

beforeEach(() => {
  localStorage.clear();
  routerPush.mockReset();
  routerRefresh.mockReset();
  fetchMock = installFetch();
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function availableStatus() {
  fetchMock.mockImplementation((url) =>
    String(url) === "/api/demo/status"
      ? Promise.resolve(jsonResponse({ available: true }))
      : new Promise<Response>(() => undefined),
  );
}

describe("synthetic demo entry", () => {
  it("test_normal_mode_renders_no_demo_and_never_posts", async () => {
    renderShell({ user: owner, accountStatus: "ready" });
    await act(async () => {
      await Promise.resolve();
    });
    expect(screen.queryByTestId("demo-entry")).not.toBeInTheDocument();
    expect(urls(fetchMock)).not.toContain("/api/demo/status");
    expect(posts(fetchMock)).toBe(0);
  });

  it("test_loading_account_does_not_probe_or_offer_demo", async () => {
    renderShell({ user: null, accountStatus: "loading" });
    await act(async () => {
      await Promise.resolve();
    });
    expect(screen.queryByTestId("demo-entry")).not.toBeInTheDocument();
    expect(urls(fetchMock)).not.toContain("/api/demo/status");
    expect(posts(fetchMock)).toBe(0);
  });

  it("test_demo_requires_click_and_refetches_account_on_success", async () => {
    const user = userEvent.setup();
    fetchMock.mockImplementation((url, init) => {
      if (String(url) === "/api/demo/status") {
        return Promise.resolve(jsonResponse({ available: true }));
      }
      if (String(url) === "/api/demo/session" && init?.method === "POST") {
        return Promise.resolve(jsonResponse({ id: "demo-1", role: "member" }));
      }
      return new Promise<Response>(() => undefined);
    });
    renderShell();

    const entry = await screen.findByTestId("demo-entry");
    expect(entry).toHaveTextContent("Try the synthetic demo");
    expect(entry).toHaveTextContent("synthetic data");
    expect(posts(fetchMock)).toBe(0);

    await user.click(screen.getByRole("button", { name: "Enter the synthetic demo" }));

    await waitFor(() => expect(posts(fetchMock)).toBe(1));
    const [postCall] = fetchMock.mock.calls.filter(([, init]) => init?.method === "POST");
    expect(String(postCall?.[0])).toBe("/api/demo/session");
    expect(postCall?.[1]?.body).toBeUndefined();
    expect(routerRefresh).toHaveBeenCalledTimes(1);
    expect(routerPush).toHaveBeenCalledWith("/");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("test_demo_failure_shows_explicit_error_and_never_falls_back", async () => {
    const user = userEvent.setup();
    availableStatus();
    renderShell();
    await screen.findByTestId("demo-entry");

    fetchMock.mockImplementation((url, init) => {
      if (String(url) === "/api/demo/session" && init?.method === "POST") {
        return Promise.resolve(jsonResponse({ detail: "Not Found" }, 404));
      }
      return new Promise<Response>(() => undefined);
    });

    await user.click(screen.getByRole("button", { name: "Enter the synthetic demo" }));

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("The demo is unavailable right now");
    expect(routerRefresh).not.toHaveBeenCalled();
    expect(routerPush).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "Try again" })).toBeInTheDocument();
    expect(screen.getByTestId("account-role")).toHaveTextContent("Role unavailable");

    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => {
      expect(screen.getByRole("alert")).toBeInTheDocument();
    });
  });

  it("test_demo_status_probe_is_read_only_when_unavailable", async () => {
    fetchMock.mockImplementation((url) =>
      String(url) === "/api/demo/status"
        ? Promise.resolve(jsonResponse({ detail: "Not Found" }, 404))
        : new Promise<Response>(() => undefined),
    );
    renderShell();
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(screen.queryByTestId("demo-entry")).not.toBeInTheDocument();
    expect(posts(fetchMock)).toBe(0);
    expect(fetchMock.mock.calls.filter(([url]) => String(url) === "/api/demo/status")).toHaveLength(1);
  });

  it("test_authenticated_member_never_sees_demo_entry", async () => {
    availableStatus();
    renderShell({ user: { role: "member" }, accountStatus: "ready" });
    await act(async () => {
      await Promise.resolve();
    });
    expect(screen.queryByTestId("demo-entry")).not.toBeInTheDocument();
    expect(urls(fetchMock)).not.toContain("/api/demo/status");
    expect(posts(fetchMock)).toBe(0);
  });

  it("test_demo_entry_is_localized_in_russian", async () => {
    availableStatus();
    renderShell({ locale: "ru", currentPath: "/ru" });
    const entry = await screen.findByTestId("demo-entry");
    expect(entry).toHaveTextContent("Попробовать синтетическое демо");
    expect(screen.getByRole("button", { name: "Войти в синтетическое демо" })).toBeInTheDocument();
  });
});
