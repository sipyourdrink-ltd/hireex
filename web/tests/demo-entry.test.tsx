import { act, render, screen, waitFor, within } from "@testing-library/react";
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
import Home from "@/components/home";
import * as demoClient from "@/lib/demo-client";
import { demoCopyFor } from "@/lib/demo-copy";
import { ExperienceProvider } from "@/lib/use-experience";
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
    <ExperienceProvider>
      <AppShell locale="en" user={null} accountStatus="unavailable" currentPath="/" {...props}>
        <p>Shell content</p>
      </AppShell>
    </ExperienceProvider>,
  );
}

let fetchMock: FetchMock;

beforeEach(() => {
  localStorage.clear();
  routerPush.mockReset();
  routerRefresh.mockReset();
  fetchMock = installFetch();
  vi.spyOn(demoClient, "openDemoPage").mockImplementation(() => {});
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
    expect(urls(fetchMock).filter((url) => url === "/api/demo/status")).toHaveLength(1);
    expect(posts(fetchMock)).toBe(0);
  });

  it.each([
    ["en", "/legal/demo"],
    ["he", "/he/legal/demo"],
  ] as const)("links the %s demo privacy notice before the start button", async (locale, href) => {
    availableStatus();
    renderShell({ locale, currentPath: locale === "en" ? "/" : `/${locale}` });
    const entry = await screen.findByTestId("demo-entry");
    const notice = within(entry).getByRole("link");
    expect(notice).toHaveAttribute("href", href);
    expect(notice.compareDocumentPosition(within(entry).getByRole("button")) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("test_loading_account_checks_mode_without_offering_demo", async () => {
    renderShell({ user: null, accountStatus: "loading" });
    await act(async () => {
      await Promise.resolve();
    });
    expect(screen.queryByTestId("demo-entry")).not.toBeInTheDocument();
    expect(urls(fetchMock).filter((url) => url === "/api/demo/status")).toHaveLength(1);
    expect(posts(fetchMock)).toBe(0);
  });

  it.each([
    ["en", "/jobs"],
    ["ru", "/ru/jobs"],
    ["he", "/he/jobs"],
  ] as const)("opens the %s sample jobs after an explicit click when settings require sign-in", async (locale, path) => {
    const user = userEvent.setup();
    fetchMock.mockImplementation((url, init) => {
      if (String(url) === "/api/settings") return Promise.resolve(jsonResponse({}, 401));
      if (String(url) === "/api/demo/status") {
        return Promise.resolve(jsonResponse({ available: true }));
      }
      if (String(url) === "/api/demo/session" && init?.method === "POST") {
        return Promise.resolve(jsonResponse({ id: "demo-1", role: "member" }));
      }
      return new Promise<Response>(() => undefined);
    });
    renderShell({ locale, currentPath: path });
    await waitFor(() => expect(screen.getByTestId("account-role")).toHaveAttribute("aria-describedby", "shell-sync-note"));
    const entry = await screen.findByTestId("demo-entry");
    expect(entry).toBeVisible();
    expect(posts(fetchMock)).toBe(0);

    await user.click(within(entry).getByRole("button"));

    await waitFor(() => expect(posts(fetchMock)).toBe(1));
    const [postCall] = fetchMock.mock.calls.filter(([, init]) => init?.method === "POST");
    expect(String(postCall?.[0])).toBe("/api/demo/session");
    expect(postCall?.[1]?.body).toBeUndefined();
    await waitFor(() => expect(demoClient.openDemoPage).toHaveBeenCalledWith(path));
    expect(demoClient.openDemoPage).toHaveBeenCalledTimes(1);
    expect(routerRefresh).not.toHaveBeenCalled();
    expect(routerPush).not.toHaveBeenCalled();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("stays on the entry after a failed session and opens Jobs on an explicit retry", async () => {
    const user = userEvent.setup();
    availableStatus();
    renderShell();
    await screen.findByTestId("demo-entry");

    let attempts = 0;
    fetchMock.mockImplementation((url, init) => {
      if (String(url) === "/api/demo/session" && init?.method === "POST") {
        attempts += 1;
        return Promise.resolve(attempts === 1
          ? jsonResponse({ detail: "Temporarily unavailable" }, 503)
          : jsonResponse({ role: "member" }));
      }
      return new Promise<Response>(() => undefined);
    });

    await user.click(screen.getByRole("button", { name: "Enter the synthetic demo" }));

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Could not open the demo.");
    expect(demoClient.openDemoPage).not.toHaveBeenCalled();
    expect(routerRefresh).not.toHaveBeenCalled();
    expect(routerPush).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "Try again" })).toBeInTheDocument();
    expect(screen.getByTestId("account-role")).toHaveTextContent("Role unavailable");

    expect(attempts).toBe(1);
    await user.click(screen.getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(demoClient.openDemoPage).toHaveBeenCalledWith("/jobs"));
    expect(attempts).toBe(2);
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it.each([
    { locale: "en", prefix: "", message: "Could not open the demo.", example: "View the fictional Job Check" },
    { locale: "ru", prefix: "/ru", message: "Не удалось открыть демо.", example: "Открыть вымышленный пример проверки вакансии" },
    { locale: "he", prefix: "/he", message: "לא הצלחנו לפתוח את הדמו.", example: "פתחו בדיקת משרה בדיונית לדוגמה" },
  ] as const)("recovers the $locale entry after the session response times out", async ({ locale, prefix, message, example }) => {
    let attempts = 0;
    fetchMock.mockImplementation((url, init) => {
      if (String(url) === "/api/demo/status") {
        return Promise.resolve(jsonResponse({ available: true }));
      }
      if (String(url) === "/api/demo/session" && init?.method === "POST") {
        attempts += 1;
        if (attempts === 1) {
          return new Promise<Response>((_, reject) => {
            init.signal?.addEventListener("abort", () => reject(new DOMException("Aborted", "AbortError")), { once: true });
          });
        }
        return Promise.resolve(jsonResponse({ role: "member" }));
      }
      return Promise.resolve(jsonResponse({}, 404));
    });
    renderShell({ locale, currentPath: prefix || "/" });
    const entry = within(await screen.findByTestId("demo-entry"));
    expect(entry.queryByRole("link", { name: example })).not.toBeInTheDocument();

    const keyboard = userEvent.setup();
    const timers = vi.spyOn(globalThis, "setTimeout");
    try {
      entry.getByRole("button").focus();
      await keyboard.keyboard("{Enter}");
      const post = fetchMock.mock.calls.find(([, options]) => options?.method === "POST");
      expect(String(post?.[0])).toBe("/api/demo/session");
      expect(post?.[1]?.signal?.aborted).toBe(false);
      const deadline = timers.mock.calls.find(([, delay]) => delay === 8_000)?.[0];
      expect(deadline).toBeTypeOf("function");
      await act(async () => { deadline?.(); });
      expect(post?.[1]?.signal?.aborted).toBe(true);
      expect(entry.getByRole("alert").textContent).toBe(message);
      expect(demoClient.openDemoPage).not.toHaveBeenCalled();
      expect(attempts).toBe(1);
    } finally {
      timers.mockRestore();
    }

    const retry = entry.getByRole("button", { name: demoCopyFor(locale, "demo.entry.retry") });
    const fallback = entry.getByRole("link", { name: example });
    expect(fallback).toHaveAttribute("href", `https://hireex.ai/check${prefix || "/"}`);
    const activateFallback = vi.fn((event: MouseEvent) => event.preventDefault());
    fallback.addEventListener("click", activateFallback, { once: true });
    retry.focus();
    await keyboard.tab();
    expect(fallback).toHaveFocus();
    await keyboard.keyboard("{Enter}");
    expect(activateFallback).toHaveBeenCalledTimes(1);
    expect(attempts).toBe(1);

    await keyboard.tab({ shift: true });
    expect(retry).toHaveFocus();
    await keyboard.keyboard("{Enter}");
    await waitFor(() => expect(demoClient.openDemoPage).toHaveBeenCalledWith(`${prefix}/jobs`));
    expect(attempts).toBe(2);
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
    expect(fetchMock.mock.calls.filter(([url]) => String(url) === "/api/demo/status")).toHaveLength(2);
  });

  it("test_authenticated_member_never_sees_demo_entry", async () => {
    availableStatus();
    renderShell({ user: { role: "member" }, accountStatus: "ready" });
    await act(async () => {
      await Promise.resolve();
    });
    expect(screen.queryByTestId("demo-entry")).not.toBeInTheDocument();
    expect(urls(fetchMock).filter((url) => url === "/api/demo/status")).toHaveLength(1);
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

function mockHome(onboardingStatus: number, enabled = true) {
  fetchMock.mockImplementation(async (url, init) => {
    if (String(url) === "/api/account") return jsonResponse({}, 401);
    if (String(url) === "/api/onboarding/draft") return jsonResponse({}, onboardingStatus);
    if (String(url) === "/api/demo/status") {
      return enabled ? jsonResponse({ available: true }) : jsonResponse({}, 404);
    }
    if (String(url) === "/api/demo/session" && init?.method === "POST") {
      return jsonResponse({ role: "member" });
    }
    return new Promise<Response>(() => undefined);
  });
}

describe("signed-out Today", () => {
  it.each([
    ["en", "/jobs"],
    ["ru", "/ru/jobs"],
    ["he", "/he/jobs"],
  ] as const)("renders one %s entry instead of stale errors and opens Jobs", async (locale, path) => {
    mockHome(401);
    const user = userEvent.setup();
    render(<Home locale={locale} />);
    const entry = await screen.findByTestId("home-demo-entry");
    expect(screen.queryByTestId("landing-error")).not.toBeInTheDocument();
    expect(screen.queryByTestId("demo-entry")).not.toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(posts(fetchMock)).toBe(0);
    await user.click(within(entry).getByRole("button"));
    await waitFor(() => expect(demoClient.openDemoPage).toHaveBeenCalledWith(path));
    expect(posts(fetchMock)).toBe(1);
  });

  it.each([[500, false], [401, false]] as const)(
    "keeps the retry on onboarding response %s when demo availability is %s",
    async (status, enabled) => {
      mockHome(status, enabled);
      render(<Home locale="en" />);
      await screen.findByTestId("landing-error");
      await waitFor(() => expect(urls(fetchMock)).toContain("/api/demo/status"));
      expect(screen.getByTestId("landing-error")).toBeVisible();
      expect(screen.queryByTestId("home-demo-entry")).not.toBeInTheDocument();
      expect(posts(fetchMock)).toBe(0);
    },
  );
});
