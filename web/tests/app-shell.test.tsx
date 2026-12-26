import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const routerPush = vi.hoisted(() => vi.fn());
vi.mock("next/navigation", () => ({
  usePathname: () => "/",
  useRouter: () => ({ push: routerPush }),
}));
vi.mock("next/link", () => ({
  default: ({ href, children, ...props }: { href: string; children: React.ReactNode }) => (
    <a href={href} {...props}>
      {children}
    </a>
  ),
}));

import {
  AppShell,
  LOCALE_STORAGE_KEY,
  PALETTE_STORAGE_KEY,
  RAIL_STORAGE_KEY,
  THEME_STORAGE_KEY,
} from "@/components/app-shell";
import {
  navigationFor,
  navigationShortcuts,
  shortcutTokens,
  SHELL_STORAGE_KEYS,
  type ShellUser,
} from "@/components/navigation";
import { t } from "@/i18n";
import { SHELL_STORAGE_KEYS as LIB_STORAGE_KEYS } from "@/lib/shell-storage";

const webRoot = join(dirname(fileURLToPath(import.meta.url)), "..");

const owner: ShellUser = { role: "owner" };
const member: ShellUser = { role: "member" };

function readyResponse(ready = true) {
  return new Response(
    JSON.stringify({
      status: ready ? "ready" : "not_ready",
      ready,
      checks: { migrations: ready, database: ready, static: ready, static_required: true },
    }),
    {
      status: ready ? 200 : 503,
      headers: { "content-type": "application/json" },
    },
  );
}

function installFetch() {
  const fetchMock = vi.fn<(url: unknown) => Promise<Response>>(
    (url) => url === "/api/demo/status"
      ? Promise.resolve(new Response("{}", { status: 404 }))
      : new Promise<Response>(() => undefined),
  );
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

function renderShell(
  props: Partial<Omit<React.ComponentProps<typeof AppShell>, "children">> = {},
  children: React.ReactNode = <p>Shell content</p>,
) {
  return render(
    <AppShell locale="en" user={owner} currentPath="/" {...props}>
      {children}
    </AppShell>,
  );
}

let fetchMock: ReturnType<typeof installFetch>;

function healthCallCount(): number {
  return fetchMock.mock.calls.filter(([url]) => url === "/api/healthz").length;
}
const originalVisibility = Object.getOwnPropertyDescriptor(document, "visibilityState");

beforeEach(() => {
  localStorage.clear();
  document.documentElement.className = "";
  document.documentElement.removeAttribute("dir");
  document.documentElement.lang = "en";
  document.body.style.overflow = "";
  routerPush.mockReset();
  fetchMock = installFetch();
});

const originalMatchMedia = window.matchMedia;

function installBreakpointMedia(initial = false) {
  let matches = initial;
  const query = "(min-width: 768px)";
  const listeners = new Set<(event: MediaQueryListEvent) => void>();
  const mediaQueryList = {
    get matches() {
      return matches;
    },
    media: query,
    onchange: null,
    addEventListener: (_type: string, listener: (event: MediaQueryListEvent) => void) => {
      listeners.add(listener);
    },
    removeEventListener: (_type: string, listener: (event: MediaQueryListEvent) => void) => {
      listeners.delete(listener);
    },
    addListener: () => undefined,
    removeListener: () => undefined,
    dispatchEvent: () => false,
  } as unknown as MediaQueryList;
  window.matchMedia = ((candidate: string) =>
    candidate === query ? mediaQueryList : originalMatchMedia(candidate)) as typeof window.matchMedia;
  return {
    set(next: boolean) {
      matches = next;
      for (const listener of listeners) {
        listener({ matches: next, media: query } as MediaQueryListEvent);
      }
    },
  };
}

afterEach(() => {
  window.matchMedia = originalMatchMedia;
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  if (originalVisibility) {
    Object.defineProperty(document, "visibilityState", originalVisibility);
  } else {
    delete (document as { visibilityState?: DocumentVisibilityState }).visibilityState;
  }
});

describe("application shell", () => {

  it("tracks wrapped header height so sticky navigation stays below it", () => {
    let height = 104;
    let notify: ResizeObserverCallback = () => undefined;
    const disconnect = vi.fn();
    vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(function (this: HTMLElement) {
      return { x: 0, y: 0, top: 0, left: 0, right: 768, bottom: height, width: 768,
        height: this.classList.contains("shell-header") ? height : 0, toJSON: () => ({}) };
    });
    vi.stubGlobal("ResizeObserver", class {
      constructor(callback: ResizeObserverCallback) { notify = callback; }
      observe() {}
      unobserve() {}
      disconnect = disconnect;
    });
    const { container, unmount } = renderShell();
    const root = container.querySelector<HTMLElement>(".shell-root")!;
    expect(root.style.getPropertyValue("--shell-header-height")).toBe("104px");
    height = 152;
    act(() => notify([], {} as ResizeObserver));
    expect(root.style.getPropertyValue("--shell-header-height")).toBe("152px");
    unmount();
    expect(disconnect).toHaveBeenCalled();
  });

  it("test_shell_keyboard_responsive_and_authorized", async () => {
    const user = userEvent.setup();
    const navigate = vi.fn();
    const { unmount } = renderShell({ navigate, user: owner });

    expect(await screen.findByTestId("pipeline-player")).toHaveAccessibleName(
      "Discovery and matching controls",
    );
    const primary = screen.getByRole("navigation", { name: "Primary" });
    const ordered = navigationFor(owner).map((item) => t("en", item.labelKey));
    expect(ordered).toEqual([
      "Today",
      "Jobs",
      "Agent",
      "Progress",
      "Notifications",
      "Settings",
      "Privacy",
      "Account",
      "System",
      "Administration",
    ]);
    expect(within(primary).queryByRole("button", { name: "Today" })).not.toBeInTheDocument();
    expect(within(primary).getByRole("link", { name: "Agent" })).toBeVisible();
    for (const group of ["Insights", "Account"]) {
      const button = within(primary).getByRole("button", { name: group });
      expect(button).toHaveAttribute("aria-expanded", "true");
      await user.click(button);
      expect(button).toHaveAttribute("aria-expanded", "false");
      await user.click(button);
      expect(button).toHaveAttribute("aria-expanded", "true");
    }
    expect(
      within(primary)
        .getAllByRole("listitem")
        .map((item) => item.textContent?.replace(/\s+/g, " ").trim()),
    ).toEqual(ordered.map((label) => expect.stringContaining(label)));

    expect(within(primary).getByRole("link", { name: /Today/ })).toHaveAttribute(
      "aria-current",
      "page",
    );
    expect(within(primary).getAllByRole("link")).toHaveLength(10);
    expect(within(primary).queryByRole("link", { name: /Review/ })).not.toBeInTheDocument();
    expect(within(primary).getByRole("link", { name: /Settings/ })).toHaveAttribute(
      "href",
      "/settings",
    );
    expect(within(primary).getByRole("link", { name: /Jobs/ })).toHaveAttribute(
      "href",
      "/jobs",
    );
    expect(within(primary).queryByRole("link", { name: /Applications/ })).not.toBeInTheDocument();
    expect(within(primary).queryAllByText("Not available in this build")).toHaveLength(0);
    expect(within(primary).getByText("Administration")).toBeInTheDocument();
    expect(screen.getByTestId("account-role")).toHaveTextContent(
      "Owner · Administrator",
    );

    const rail = screen.getByTestId("app-rail");
    const collapse = screen.getByRole("button", { name: "Collapse navigation" });
    expect(collapse).toHaveAttribute("aria-expanded", "true");
    await user.click(collapse);
    expect(rail).toHaveAttribute("data-collapsed", "true");
    expect(localStorage.getItem(RAIL_STORAGE_KEY)).toBe("collapsed");
    expect(
      screen.getByRole("button", { name: "Expand navigation" }),
    ).toHaveAttribute("aria-expanded", "false");

    unmount();
    const second = renderShell({ navigate, user: owner });
    await waitFor(() =>
      expect(screen.getByTestId("app-rail")).toHaveAttribute("data-collapsed", "true"),
    );

    fireEvent.keyDown(document, { key: "b", metaKey: true });
    expect(screen.getByTestId("app-rail")).toHaveAttribute("data-collapsed", "false");
    expect(localStorage.getItem(RAIL_STORAGE_KEY)).toBe("expanded");

    const shortcuts = navigationShortcuts(owner);
    expect(shortcuts).toEqual(expect.arrayContaining([
      { chord: "g o", href: "/", labelKey: "nav.today" },
      { chord: "g j", href: "/jobs", labelKey: "nav.jobs" },
      { chord: "g t", href: "/triage", labelKey: "nav.triage" },
      { chord: "g a", href: "/applications", labelKey: "nav.applications" },
      { chord: "g d", href: "/discovery", labelKey: "nav.discovery" },
      { chord: "g n", href: "/ingest", labelKey: "nav.ingest" },
      { chord: "g c", href: "/score", labelKey: "nav.score" },
      { chord: "g e", href: "/agent", labelKey: "nav.agent" },
      { chord: "g i", href: "/stats", labelKey: "nav.insights" },
      { chord: "g b", href: "/notifications", labelKey: "nav.notifications" },
      { chord: "g s", href: "/settings", labelKey: "nav.settings" },
      { chord: "g p", href: "/data", labelKey: "nav.data" },
      { chord: "g u", href: "/account", labelKey: "nav.account" },
      { chord: "g r", href: "/operator", labelKey: "nav.operator" },
      { chord: "g m", href: "/admin", labelKey: "nav.admin" },
    ]));
    expect(new Set(shortcuts.map((shortcut) => shortcut.chord)).size).toBe(shortcuts.length);
    expect(screen.queryByRole("list", { name: "Keyboard shortcuts" })).not.toBeInTheDocument();
    expect(document.querySelector(".shell-rail-footer")).toBeNull();

    fireEvent.keyDown(document, { key: "g" });
    fireEvent.keyDown(document, { key: "j" });
    expect(navigate).toHaveBeenCalledWith("/jobs");
    navigate.mockClear();
    fireEvent.keyDown(document, { key: "g" });
    fireEvent.keyDown(document, { key: "o" });
    expect(navigate).toHaveBeenCalledWith("/");
    navigate.mockClear();
    fireEvent.keyDown(document, { key: "k", metaKey: true });
    expect(navigate).not.toHaveBeenCalled();
    expect(
      screen.getByRole("dialog", { name: "Command palette" }),
    ).toBeInTheDocument();
    fireEvent.keyDown(document, { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());

    second.unmount();
    renderShell({ navigate, user: member });
    expect(within(primaryOwnerless()).queryByText("Administration")).not.toBeInTheDocument();
    expect(within(primaryOwnerless()).queryAllByText("Not available in this build")).toHaveLength(
      0,
    );
    expect(screen.getByTestId("account-role")).toHaveTextContent("Member");
    expect(screen.getByTestId("account-role")).not.toHaveTextContent("Administrator");

    expect(document.querySelectorAll("video, audio, iframe, object, embed")).toHaveLength(0);
    expect(document.querySelectorAll("[autoplay]")).toHaveLength(0);
  });

  it("test_command_palette_has_a_visible_header_trigger", async () => {
    const user = userEvent.setup();
    renderShell();
    const trigger = screen.getByRole("button", { name: "Search commands" });
    expect(trigger).toBeInTheDocument();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    await user.click(trigger);
    expect(
      screen.getByRole("dialog", { name: "Command palette" }),
    ).toBeInTheDocument();
    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    await waitFor(() => expect(trigger).toHaveFocus());
  });

  it("test_navigation_is_ordered_role_gated_and_only_real_routes_are_links", () => {
    expect(navigationFor(owner).map((item) => item.id)).toEqual([
      "today",
      "jobs",
      "agent",
      "insights",
      "notifications",
      "settings",
      "data",
      "account",
      "operator",
      "admin",
    ]);
    expect(navigationFor(member).map((item) => item.id)).toEqual([
      "today",
      "jobs",
      "agent",
      "insights",
      "notifications",
      "settings",
      "data",
      "account",
    ]);
    expect(navigationFor(owner).at(-1)?.labelKey).toBe("nav.admin");
    expect(navigationFor(owner).filter((item) => item.available).map((item) => item.href)).toEqual([
      "/",
      "/jobs",
      "/agent",
      "/stats",
      "/notifications",
      "/settings",
      "/data",
      "/account",
      "/operator",
      "/admin",
    ]);
    for (const item of navigationFor(owner).filter((entry) => !entry.available)) {
      expect(item.reasonKey).toBeTruthy();
    }

    renderShell();
    const primary = screen.getByRole("navigation", { name: "Primary" });
    expect(within(primary).getAllByRole("link").map((link) => link.getAttribute("href"))).toEqual(
      navigationFor(owner).map((item) => item.href),
    );
    const links = within(primary).getAllByRole("link");
    expect(links).toHaveLength(10);
    expect(links[0]).toHaveAttribute("href", "/");
    expect(links[0]).toHaveAttribute("aria-current", "page");
    expect(links[1]).toHaveAttribute("href", "/jobs");
    expect(links[2]).toHaveAttribute("href", "/agent");
    expect(links[3]).toHaveAttribute("href", "/stats");
    expect(links[8]).toHaveAttribute("href", "/operator");
    expect(links[9]).toHaveAttribute("href", "/admin");
    for (const disabled of primary.querySelectorAll('[aria-disabled="true"]')) {
      expect(disabled.tagName).not.toBe("A");
      expect(disabled.textContent).toContain("Not available in this build");
    }
  });

  it("test_rail_collapse_persists_and_keyboard_toggle_is_input_safe", async () => {
    const user = userEvent.setup();
    const { unmount } = renderShell({}, <input aria-label="Search jobs" />);
    const rail = screen.getByTestId("app-rail");
    await waitFor(() => expect(rail).toHaveAttribute("data-collapsed", "false"));

    await user.click(screen.getByRole("button", { name: "Collapse navigation" }));
    expect(rail).toHaveAttribute("data-collapsed", "true");
    expect(localStorage.getItem(RAIL_STORAGE_KEY)).toBe("collapsed");

    unmount();
    renderShell({}, <input aria-label="Search jobs" />);
    await waitFor(() =>
      expect(screen.getByTestId("app-rail")).toHaveAttribute("data-collapsed", "true"),
    );

    const input = screen.getByRole("textbox", { name: "Search jobs" });
    await user.click(input);
    await user.keyboard("{Meta>}b{/Meta}");
    expect(screen.getByTestId("app-rail")).toHaveAttribute("data-collapsed", "true");
    await user.keyboard("{Meta>}k{/Meta}");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();

    (document.activeElement as HTMLElement | null)?.blur();
    await user.keyboard("{Meta>}b{/Meta}");
    expect(screen.getByTestId("app-rail")).toHaveAttribute("data-collapsed", "false");
    expect(localStorage.getItem(RAIL_STORAGE_KEY)).toBe("expanded");
  });

  it("test_mobile_drawer_traps_and_restores_focus_locks_scroll_and_closes", async () => {
    const user = userEvent.setup();
    const navigate = vi.fn();
    renderShell({ navigate });
    const trigger = screen.getByRole("button", { name: "Open navigation" });
    trigger.focus();
    await user.click(trigger);

    const dialog = await screen.findByRole("dialog", { name: "Navigation" });
    expect(dialog).toHaveAttribute("aria-modal", "true");
    expect(dialog.contains(document.activeElement)).toBe(true);
    expect(dialog.getAttribute("data-side")).toBe("start");

    await user.tab();
    await user.tab();
    await user.tab();
    expect(dialog.contains(document.activeElement)).toBe(true);

    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(trigger).toHaveFocus();

    await user.click(trigger);
    const reopened = await screen.findByRole("dialog", { name: "Navigation" });
    await user.click(within(reopened).getByRole("link", { name: /Today/ }));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(navigate).toHaveBeenCalledWith("/");

    await user.click(trigger);
    await screen.findByRole("dialog", { name: "Navigation" });
    await user.click(screen.getByRole("button", { name: "Close navigation" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(trigger).toHaveFocus();

    await user.click(trigger);
    await screen.findByRole("dialog", { name: "Navigation" });
    const overlay = document.querySelector('[data-slot="dialog-overlay"]');
    expect(overlay).not.toBeNull();
    fireEvent.pointerDown(overlay as Element, { pointerType: "mouse" });
    fireEvent.click(overlay as Element);
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(trigger).toHaveFocus();
  });

  it("test_health_is_polled_only_while_visible_and_is_never_optimistic", async () => {
    vi.useFakeTimers();
    let visibility: DocumentVisibilityState = "visible";
    Object.defineProperty(document, "visibilityState", {
      configurable: true,
      get: () => visibility,
    });
    fetchMock.mockImplementation(() => Promise.resolve(readyResponse()));

    renderShell();
    const health = screen.getByTestId("shell-health");
    expect(health).toHaveTextContent("Checking");
    expect(health).not.toHaveTextContent("Ready");
    expect(fetchMock).toHaveBeenCalledWith("/api/healthz", expect.objectContaining({ cache: "no-store" }));

    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(health).toHaveTextContent("Ready");

    await act(async () => {
      await vi.advanceTimersByTimeAsync(10_000);
    });
    expect(healthCallCount()).toBe(2);

    await act(async () => {
      visibility = "hidden";
      document.dispatchEvent(new Event("visibilitychange"));
      await vi.advanceTimersByTimeAsync(30_000);
    });
    expect(healthCallCount()).toBe(2);

    await act(async () => {
      visibility = "visible";
      document.dispatchEvent(new Event("visibilitychange"));
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(healthCallCount()).toBe(3);
  });

  it("test_health_timestamp_only_appears_after_a_completed_check", async () => {
    vi.useFakeTimers();
    fetchMock.mockImplementation(() => Promise.resolve(readyResponse()));
    renderShell();

    expect(screen.getByTestId("shell-health")).toHaveTextContent("Checking");
    expect(screen.queryByText(/Last checked/)).not.toBeInTheDocument();

    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(screen.getByTestId("shell-health")).toHaveTextContent("Ready");
    expect(screen.queryByText(/Last checked/)).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "API Ready" }));
    const timestamp = document.querySelector(".shell-checked");
    expect(timestamp).toHaveAttribute("dateTime");
    expect(timestamp).toHaveTextContent("Last checked now");
    expect(timestamp).toHaveTextContent(
      new Intl.DateTimeFormat("en", { dateStyle: "medium", timeStyle: "medium" }).format(new Date()),
    );
  });

  it("test_health_timestamp_is_localized_for_hebrew", async () => {
    vi.useFakeTimers();
    fetchMock.mockImplementation(() => Promise.resolve(readyResponse()));
    renderShell({ locale: "he", currentPath: "/he" });

    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    fireEvent.click(screen.getByTestId("shell-health").querySelector("button")!);
    expect(document.querySelector(".shell-checked")).toHaveTextContent("בדיקה אחרונה");
    expect(screen.getByTestId("shell-health")).toHaveTextContent("מוכן");
  });

  it("test_health_reports_not_ready_and_offline_without_inventing_health", async () => {
    vi.useFakeTimers();
    fetchMock.mockImplementation(() => Promise.resolve(readyResponse(false)));
    const { unmount } = renderShell();
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(screen.getByTestId("shell-health")).toHaveTextContent("Not ready");
    expect(screen.getByTestId("shell-health")).not.toHaveTextContent("Ready");

    unmount();
    fetchMock.mockImplementation((url) =>
      String(url) === "/api/healthz"
        ? Promise.reject(new TypeError("network down"))
        : new Promise<Response>(() => undefined),
    );
    renderShell();
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(screen.getByTestId("shell-health")).toHaveTextContent("Offline");
    fireEvent.click(screen.getByTestId("shell-health").querySelector("button")!);
    expect(document.querySelector(".shell-checked")).toHaveTextContent("Last checked");
  });

  it("test_health_proxy_plain_text_500_maps_to_offline_not_not_ready", async () => {
    vi.useFakeTimers();
    fetchMock.mockImplementation(() =>
      Promise.resolve(new Response("Bad Gateway", { status: 500 })),
    );
    renderShell();
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    const health = screen.getByTestId("shell-health");
    expect(health).toHaveTextContent("Offline");
    expect(health).not.toHaveTextContent("Not ready");
    fireEvent.click(health.querySelector("button")!);
    expect(document.querySelector(".shell-checked")).toHaveTextContent("Last checked");
  });

  it("test_health_does_not_poll_a_hidden_tab_on_mount", async () => {
    vi.useFakeTimers();
    Object.defineProperty(document, "visibilityState", {
      configurable: true,
      get: () => "hidden" as DocumentVisibilityState,
    });
    renderShell();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(30_000);
    });
    expect(healthCallCount()).toBe(0);
    expect(screen.getByTestId("shell-health")).toHaveTextContent("Checking");
  });

  it("uses shared shell buttons without changing native navigation and locale semantics", () => {
    renderShell();
    expect(screen.queryByLabelText("Language")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Account and appearance" }));
    for (const name of ["Open navigation", "Collapse navigation", "Light", "Dark", "System"]) {
      expect(screen.getByRole("button", { name })).toHaveAttribute("data-variant", name === "Open navigation" || name === "Collapse navigation" ? "outline" : "ghost");
    }
    expect(within(screen.getByRole("banner")).getByRole("link", { name: t("en", "shell.notifications") })).toHaveAttribute("href", "/notifications");
    expect(screen.getByLabelText("Language").tagName).toBe("SELECT");
  });

  it("test_theme_and_locale_choices_persist_without_a_mixed_document", async () => {
    const user = userEvent.setup();
    const { unmount } = renderShell();
    expect(document.documentElement.classList.contains("dark")).toBe(false);

    await user.click(screen.getByTestId("account-role"));
    await user.click(screen.getByRole("button", { name: "Dark" }));
    expect(document.documentElement.classList.contains("dark")).toBe(true);
    expect(localStorage.getItem(THEME_STORAGE_KEY)).toBe("dark");
    expect(screen.getByRole("button", { name: "Dark" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );

    await user.click(screen.getByRole("button", { name: "Light" }));
    expect(document.documentElement.classList.contains("dark")).toBe(false);
    expect(localStorage.getItem(THEME_STORAGE_KEY)).toBe("light");
    expect(screen.getByRole("button", { name: "Light" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );

    const language = screen.getByLabelText("Language");
    await user.selectOptions(language, "he");
    expect(localStorage.getItem(LOCALE_STORAGE_KEY)).toBe("he");
    expect(document.cookie).toContain("hireex.locale=he");
    expect(routerPush).toHaveBeenCalledWith("/he");
    expect(document.documentElement.lang).toBe("en");
    expect(document.documentElement.dir).toBe("ltr");

    await user.selectOptions(language, "ru");
    expect(routerPush).toHaveBeenCalledWith("/ru");
    expect(document.documentElement.lang).toBe("en");

    expect(localStorage.getItem(LOCALE_STORAGE_KEY)).toBe("ru");
    unmount();

    render(
      <AppShell locale="he" user={owner} currentPath="/he">
        <p>Shell content</p>
      </AppShell>,
    );
    await waitFor(() => expect(document.documentElement.lang).toBe("he"));
    expect(document.documentElement.dir).toBe("rtl");
  });

  it("test_shell_locale_comes_only_from_the_direct_edition", () => {
    localStorage.setItem(LOCALE_STORAGE_KEY, "he");
    renderShell({ locale: "en", currentPath: "/" });

    expect(document.documentElement.lang).toBe("en");
    expect(document.documentElement.dir).toBe("ltr");
    expect(screen.getByRole("navigation", { name: "Primary" })).toBeInTheDocument();
    expect(screen.queryByRole("navigation", { name: "ניווט ראשי" })).not.toBeInTheDocument();
    expect(screen.getByText("Shell content")).toBeInTheDocument();
  });

  it("test_shell_renders_russian_and_hebrew_catalog_strings", () => {
    const { unmount } = renderShell({ locale: "ru", currentPath: "/ru" });
    const primary = screen.getByRole("navigation", { name: "Основная навигация" });
    expect(within(primary).getByRole("link", { name: "Сегодня" })).toHaveAttribute(
      "href",
      "/ru",
    );
    expect(within(primary).queryAllByText("Недоступно в этой сборке")).toHaveLength(0);
    expect(screen.getByRole("link", { name: "Перейти к содержимому" })).toHaveAttribute(
      "href",
      "#main-content",
    );
    fireEvent.click(screen.getByTestId("account-role"));
    expect(screen.getByRole("group", { name: "Тема" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Тёмная" })).toHaveAttribute(
      "title",
      "Тёмная тема",
    );
    expect(screen.getByLabelText("Язык")).toBeInTheDocument();
    const notificationLink = screen
      .getAllByRole("link", { name: "Уведомления" })
      .find((link) => link.getAttribute("href")?.endsWith("/notifications"));
    expect(notificationLink).toHaveAccessibleName("Уведомления");
    expect(screen.getByTestId("account-role")).toHaveTextContent(
      "Владелец · Администратор",
    );
    expect(screen.getByTestId("account-role")).toHaveAttribute(
      "title",
      "Учётная запись: Владелец · Администратор",
    );
    expect(screen.getByRole("button", { name: "Свернуть навигацию" })).toBeInTheDocument();
    expect(screen.getByTestId("shell-health")).toHaveTextContent("Проверка");
    expect(primary).toBeInTheDocument();
    unmount();

    renderShell({ locale: "he", currentPath: "/he" });
    expect(document.documentElement.dir).toBe("rtl");
    const hebrewNav = screen.getByRole("navigation", { name: "ניווט ראשי" });
    expect(within(hebrewNav).getByRole("link", { name: "היום" })).toHaveAttribute(
      "href",
      "/he",
    );
    expect(within(hebrewNav).queryAllByText("לא זמין בבנייה הזו")).toHaveLength(0);
    expect(within(hebrewNav).getByText("סוכן")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "דלג לתוכן" })).toBeInTheDocument();
    expect(screen.getByTestId("account-role")).toHaveTextContent("בעלים · מנהל");
    expect(screen.getByRole("button", { name: "כיווץ הניווט" })).toBeInTheDocument();
    expect(screen.getByTestId("shell-health")).toHaveTextContent("בבדיקה");
  });

  it("test_notifications_link_to_the_inbox", () => {
    renderShell();
    const notifications = screen
      .getAllByRole("link", { name: "Notifications" })
      .find((link) => link.getAttribute("href")?.endsWith("/notifications"));
    expect(notifications).toBeTruthy();
    expect(document.querySelector("[data-notification-count]")).toBeNull();
  });

  it("test_desktop_breakpoint_closes_an_open_mobile_drawer", async () => {
    const breakpoint = installBreakpointMedia(false);
    const user = userEvent.setup();
    renderShell();

    const trigger = screen.getByRole("button", { name: "Open navigation" });
    await user.click(trigger);
    expect(await screen.findByRole("dialog", { name: "Navigation" })).toBeInTheDocument();
    expect(localStorage.getItem(RAIL_STORAGE_KEY)).toBeNull();

    await act(async () => {
      breakpoint.set(true);
    });
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Collapse navigation" })).toHaveFocus(),
    );
    expect(localStorage.getItem(THEME_STORAGE_KEY)).toBeNull();
    expect(localStorage.getItem(LOCALE_STORAGE_KEY)).toBeNull();

    await act(async () => {
      breakpoint.set(false);
    });
    await user.click(trigger);
    expect(await screen.findByRole("dialog", { name: "Navigation" })).toBeInTheDocument();
    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
  });

  it("test_primary_navigation_uses_link_and_preserves_modified_clicks", () => {
    const navigate = vi.fn();
    renderShell({ navigate });
    const link = screen.getByRole("link", { name: "Today" });
    const prevented: boolean[] = [];
    const record = (event: MouseEvent) => prevented.push(event.defaultPrevented);
    document.addEventListener("click", record);

    fireEvent.click(link, { metaKey: true });
    expect(prevented[0]).toBe(false);
    expect(navigate).not.toHaveBeenCalled();
    expect(routerPush).not.toHaveBeenCalled();

    fireEvent.click(link, { ctrlKey: true });
    expect(prevented[1]).toBe(false);
    expect(navigate).not.toHaveBeenCalled();

    fireEvent.click(link, { shiftKey: true });
    expect(prevented[2]).toBe(false);
    expect(navigate).not.toHaveBeenCalled();

    fireEvent.click(link);
    expect(prevented[3]).toBe(true);
    expect(navigate).toHaveBeenCalledWith("/");
    document.removeEventListener("click", record);
  });

  it("test_default_navigation_uses_router_push_not_a_document_load", () => {
    renderShell();
    fireEvent.keyDown(document, { key: "g" });
    fireEvent.keyDown(document, { key: "o" });
    expect(routerPush).toHaveBeenCalledWith("/");
  });

  it("test_drawer_overlay_is_scoped_to_this_drawer", async () => {
    const user = userEvent.setup();
    renderShell();
    await user.click(screen.getByRole("button", { name: "Open navigation" }));
    await screen.findByRole("dialog", { name: "Navigation" });
    const overlay = document.querySelector('[data-slot="dialog-overlay"]');
    expect(overlay).not.toBeNull();
    expect(overlay).toHaveClass("drawer-overlay");
  });

  it("test_health_timeout_maps_to_offline_and_still_schedules", async () => {
    vi.useFakeTimers();
    fetchMock.mockRejectedValue(new DOMException("timed out", "TimeoutError"));
    renderShell();
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(screen.getByTestId("shell-health")).toHaveTextContent("Offline");
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10_000);
    });
    expect(healthCallCount()).toBe(2);
  });

  it("test_stored_theme_is_reapplied_but_locale_never_recolors_english_path", async () => {
    localStorage.setItem(THEME_STORAGE_KEY, "dark");
    localStorage.setItem(LOCALE_STORAGE_KEY, "he");
    const first = renderShell();
    await waitFor(() => expect(document.documentElement.classList.contains("dark")).toBe(true));
    expect(document.documentElement.lang).toBe("en");
    expect(document.documentElement.dir).toBe("ltr");
    expect(localStorage.getItem(LOCALE_STORAGE_KEY)).toBe("he");
    first.unmount();

    document.documentElement.className = "";
    document.documentElement.dataset.theme = "";
    document.documentElement.lang = "en";
    document.documentElement.setAttribute("dir", "ltr");

    renderShell();
    await waitFor(() => expect(document.documentElement.classList.contains("dark")).toBe(true));
    expect(document.documentElement.dataset.theme).toBe("dark");
    expect(document.documentElement.lang).toBe("en");
    expect(document.documentElement.dir).toBe("ltr");
  });

  it("test_storage_keys_live_in_a_shared_module", () => {
    expect(SHELL_STORAGE_KEYS).toEqual(LIB_STORAGE_KEYS);
    expect(SHELL_STORAGE_KEYS).toEqual({
      theme: "hireex.theme",
      palette: "hireex.palette",
      rail: "hireex.rail",
      locale: "hireex.locale",
    });
  });

  it("test_shortcut_token_guard_handles_single_token_chords", () => {
    expect(shortcutTokens("g")).toEqual(["g"]);
    expect(shortcutTokens("g o")).toEqual(["g", "o"]);
    expect(shortcutTokens("  ")).toEqual([]);
    expect(() => shortcutTokens("g")[1]?.toUpperCase()).not.toThrow();
  });

  it("test_bootstrap_source_and_root_layout_wiring", () => {
    const bootstrap = readFileSync(join(webRoot, "lib/bootstrap.ts"), "utf8");
    expect(bootstrap).toContain("SHELL_STORAGE_KEYS.theme");
    expect(bootstrap).toContain("SHELL_STORAGE_KEYS.locale");
    expect(bootstrap).toContain("LOCALE_RUNTIME_SOURCE");
    expect(bootstrap).toContain("readLocaleCookie");
    expect(bootstrap).toContain("resolveLocale");
    expect(bootstrap).toContain("localeFromPath");
    expect(bootstrap).toContain("localePath");
    expect(bootstrap).toContain("navigator.languages");
    expect(bootstrap).toContain("window.location.replace");
    expect(bootstrap).toContain("prefers-color-scheme: dark");
    expect(bootstrap).toContain('theme!=="light"');
    expect(bootstrap).toContain('theme!=="dark"');
    expect(bootstrap).toContain('theme!=="system"');

    const runtime = readFileSync(join(webRoot, "lib/locale-core.ts"), "utf8");
    expect(runtime).toContain("LOCALE_RUNTIME_SOURCE");
    expect(runtime).toContain("function readLocaleCookie");
    expect(runtime).toContain("function resolveLocale");
    expect(runtime).toContain("function negotiateLocale");

    const englishLayout = readFileSync(join(webRoot, "app/(en)/layout.tsx"), "utf8");
    expect(englishLayout).toContain("BOOTSTRAP_SCRIPT");
    expect(englishLayout).toContain('lang="en"');
    expect(englishLayout).toContain('dir="ltr"');
    expect(englishLayout).toContain("suppressHydrationWarning");

    const localizedLayout = readFileSync(
      join(webRoot, "app/(localized)/[lang]/layout.tsx"),
      "utf8",
    );
    expect(localizedLayout).toContain("generateStaticParams");
    expect(localizedLayout).toContain('{ lang: "ru" }');
    expect(localizedLayout).toContain('{ lang: "he" }');
    expect(localizedLayout).toContain("direction(lang)");
    expect(localizedLayout).toContain("lang={lang}");
  });
});

function primaryOwnerless() {
  return screen.getByRole("navigation", { name: "Primary" });
}

const REPO_ROOT = join(webRoot, "..");

describe("espresso palette and build footer", () => {
  it("palette selector persists and applies data-palette without mixing theme/locale", async () => {
    localStorage.setItem(THEME_STORAGE_KEY, "dark");
    localStorage.setItem(LOCALE_STORAGE_KEY, "he");
    renderShell();
    await waitFor(() => expect(document.documentElement.classList.contains("dark")).toBe(true));
    expect(document.documentElement.dataset.palette).toBe("oat");
    const user = userEvent.setup();
    await user.click(screen.getByTestId("account-role"));
    const group = screen.getByRole("group", { name: /Palette/ });
    expect(within(group).getByRole("button", { name: "Oat" })).toHaveAttribute("aria-pressed", "true");
    await user.click(within(group).getByRole("button", { name: "Espresso" }));
    expect(document.documentElement.dataset.palette).toBe("espresso");
    expect(localStorage.getItem(PALETTE_STORAGE_KEY)).toBe("espresso");
    expect(localStorage.getItem(THEME_STORAGE_KEY)).toBe("dark");
    expect(localStorage.getItem(LOCALE_STORAGE_KEY)).toBe("he");
    expect(document.documentElement.classList.contains("dark")).toBe(true);
  });

  it("stored espresso restores on reload", async () => {
    localStorage.setItem(PALETTE_STORAGE_KEY, "espresso");
    renderShell();
    await waitFor(() => expect(document.documentElement.dataset.palette).toBe("espresso"));
  });

  it("footer shows GH version short-sha linking to exact tree sha", async () => {
    vi.useFakeTimers();
    fetchMock.mockImplementation(() =>
      Promise.resolve(new Response(JSON.stringify({
        status: "ready", ready: true,
        build: { version: "0.1.0", sha: "abcdef1234567890abcdef1234567890abcdef1234" },
        checks: { migrations: true, database: true, static: true, static_required: true, demo_seed: true },
      }), { status: 200, headers: { "content-type": "application/json" } })),
    );
    renderShell();
    await act(async () => { await Promise.resolve(); await Promise.resolve(); });
    const link = screen.getByRole("link", { name: /GH · 0\.1\.0 · abcdef1/ });
    expect(link).toHaveAttribute("href", "https://github.com/sipyourdrink-ltd/hireex/tree/abcdef1234567890abcdef1234567890abcdef1234");
    expect(link).toHaveAttribute("target", "_blank");
    expect(link).toHaveAttribute("rel", expect.stringContaining("noopener"));
  });

  it("footer collapses to GH without losing the accessible build identity", async () => {
    vi.useFakeTimers();
    fetchMock.mockImplementation(() =>
      Promise.resolve(new Response(JSON.stringify({
        status: "ready", ready: true,
        build: { version: "0.3.2", sha: "abcdef1234567890abcdef1234567890abcdef1234" },
        checks: { migrations: true, database: true, static: true, static_required: true, demo_seed: true },
      }), { status: 200, headers: { "content-type": "application/json" } })),
    );
    renderShell();
    await act(async () => { await Promise.resolve(); await Promise.resolve(); });
    const link = screen.getByTestId("shell-build-footer");
    const buildLabel = "GH · 0.3.2 · abcdef1";

    fireEvent.click(screen.getByRole("button", { name: "Collapse navigation" }));
    expect(link.textContent).toBe("GH");
    expect(link).toHaveAttribute("aria-label", buildLabel);

    fireEvent.click(screen.getByRole("button", { name: "Expand navigation" }));
    expect(link.textContent).toBe(buildLabel);
  });

  it("footer dev fallback uses dev sha without faking a version", async () => {
    vi.useFakeTimers();
    fetchMock.mockImplementation(() =>
      Promise.resolve(new Response(JSON.stringify({
        status: "ready", ready: true,
        build: { version: "0.1.0", sha: "dev" },
        checks: { migrations: true, database: true, static: true, static_required: true, demo_seed: true },
      }), { status: 200, headers: { "content-type": "application/json" } })),
    );
    renderShell();
    await act(async () => { await Promise.resolve(); await Promise.resolve(); });
    const link = screen.getByRole("link", { name: /GH · 0\.1\.0 · dev/ });
    expect(link).toHaveAttribute("href", "https://github.com/sipyourdrink-ltd/hireex");
  });

  it("footer links to the operator's source URL when the instance configures one", async () => {
    fetchMock.mockImplementation((url) =>
      Promise.resolve(new Response(JSON.stringify(String(url).endsWith("/about")
        ? { source_url: "https://code.example.test/hireex", source_url_configured: true }
        : {
          status: "ready", ready: true,
          build: { version: "0.8.0", sha: "abcdef1234567890abcdef1234567890abcdef1234" },
          checks: { migrations: true, database: true, static: true, static_required: true, demo_seed: true },
        }), { status: 200, headers: { "content-type": "application/json" } })),
    );
    renderShell();
    await waitFor(() =>
      expect(screen.getByTestId("shell-build-footer")).toHaveAttribute("href", "https://code.example.test/hireex"),
    );
  });

  it("preferences link to the About this installation page", async () => {
    renderShell();
    fireEvent.click(screen.getByTestId("account-role"));
    expect(await screen.findByRole("link", { name: "About this installation" })).toHaveAttribute("href", "/about");
  });

  it("Dockerfile and CI forward the full SHA", () => {
    const docker = readFileSync(join(REPO_ROOT, "Dockerfile"), "utf8");
    expect(docker).toMatch(/ARG HIREEX_BUILD_SHA/);
    expect(docker).toMatch(/HIREEX_BUILD_SHA=\$\{HIREEX_BUILD_SHA:-dev\}/);
    const image = readFileSync(join(REPO_ROOT, ".github/workflows/image.yml"), "utf8");
    expect(image).toMatch(/HIREEX_BUILD_SHA=.*github\.sha/);
    const release = readFileSync(join(REPO_ROOT, ".github/workflows/release.yml"), "utf8");
    expect(release).toMatch(/HIREEX_BUILD_SHA=.*github\.sha/);
  });

  it("bootstrap restores palette on first paint", () => {
    const bootstrap = readFileSync(join(REPO_ROOT, "web/lib/bootstrap.ts"), "utf8");
    expect(bootstrap).toContain("SHELL_STORAGE_KEYS.palette");
    expect(bootstrap).toContain('data-palette');
  });
});
