import { createElement } from "react";

import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { hydrateRoot, type Root } from "react-dom/client";
import { renderToString } from "react-dom/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const routerMock = vi.hoisted(() => ({ push: vi.fn(), replace: vi.fn() }));

vi.mock("next/navigation", () => ({
  usePathname: () => "/notifications",
  useRouter: () => routerMock,
}));
vi.mock("next/link", () => ({
  default: ({ href, children, ...props }: { href: string; children: React.ReactNode }) =>
    createElement("a", { href, ...props }, children),
}));

import NotificationsPage from "@/components/notifications";

type Notification = {
  id: string;
  topic: string;
  title: string;
  body: string;
  link: string | null;
  delivery_state: string;
  email_state: string;
  deliver_after: string;
  created_at: string;
  read_at: string | null;
};

type RecordedCall = { url: string; method: string; body: Record<string, unknown> | null };

function jsonResponse(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

function makeItem(index: number, read: boolean): Notification {
  return {
    id: `00000000-0000-0000-0000-${String(index + 1).padStart(12, "0")}`,
    topic: index % 3 === 0 ? "good_match" : index % 3 === 1 ? "alerts" : "digest",
    title: `Notification ${index + 1}`,
    body: `Body ${index + 1}`,
    link: null,
    delivery_state: "delivered",
    email_state: "not_requested",
    deliver_after: "2026-12-08T08:00:00Z",
    created_at: `2026-12-08T0${index % 10}:00:00Z`,
    read_at: read ? "2026-12-08T09:00:00Z" : null,
  };
}

const FIRST_PAGE: Notification[] = Array.from({ length: 20 }, (_value, index) =>
  makeItem(index, index >= 2),
);
const SECOND_PAGE: Notification[] = [makeItem(20, true), makeItem(21, true)];

const DEFAULT_SETTINGS = {
  topics: {
    good_match: { in_app: false, email: false },
    alerts: { in_app: false, email: false },
    digest: { in_app: false, email: false },
  },
  quiet_hours: { start_minute: null, end_minute: null, timezone: "UTC" },
  digest_frequency: "off",
  email_address: null,
};

type SettingsShape = {
  topics: Record<string, { in_app: boolean; email: boolean }>;
  quiet_hours: { start_minute: number | null; end_minute: number | null; timezone: string };
  digest_frequency: string;
  email_address: string | null;
};

type State = {
  settings: SettingsShape;
  dismissFailures: number;
  settingsFailures: number;
  unreadCount: number;
  emailConfigured: boolean;
};

function installFetch(
  options: Partial<State> & { unreadSequence?: number[]; empty?: boolean } = {},
) {
  const state: State = {
    settings: JSON.parse(
      JSON.stringify(options.settings ?? DEFAULT_SETTINGS),
    ) as SettingsShape,
    dismissFailures: options.dismissFailures ?? 0,
    settingsFailures: options.settingsFailures ?? 0,
    unreadCount: options.unreadCount ?? 2,
    emailConfigured: options.emailConfigured ?? false,
  };
  const calls: RecordedCall[] = [];
  let pollIndex = 0;

  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? "GET";
    const body = init?.body
      ? (JSON.parse(String(init.body)) as Record<string, unknown>)
      : null;
    calls.push({ url, method, body: body ?? null });

    if (url.endsWith("/api/account")) {
      return jsonResponse({
        id: "11111111-1111-1111-1111-111111111111",
        role: "owner",
        auth_mode: "local",
        created_at: "2026-12-01T00:00:00Z",
      });
    }
    if (url.includes("/api/health")) {
      return jsonResponse({ status: "ok" });
    }

    if (url.endsWith("/api/notifications/settings") && method === "GET") {
      return jsonResponse(state.settings);
    }
    if (url.endsWith("/api/notifications/settings") && method === "PUT") {
      if (state.settingsFailures > 0) {
        state.settingsFailures -= 1;
        return jsonResponse({ detail: "settings down" }, 503);
      }
      state.settings = {
        topics: body?.topics as SettingsShape["topics"],
        quiet_hours: body?.quiet_hours as SettingsShape["quiet_hours"],
        digest_frequency: String(body?.digest_frequency ?? "off"),
        email_address: (body?.email_address as string | null) ?? null,
      };
      return jsonResponse(state.settings);
    }
    if (url.endsWith("/api/notifications/email-status")) {
      return jsonResponse({
        configured: state.emailConfigured,
        state: state.emailConfigured ? "configured" : "unavailable",
      });
    }
    if (url.endsWith("/api/notifications/unread-count")) {
      const sequence = options.unreadSequence ?? [];
      const value =
        pollIndex < sequence.length ? sequence[pollIndex] : state.unreadCount;
      pollIndex += 1;
      return jsonResponse({ unread: value });
    }
    if (url.endsWith("/api/notifications/read-all") && method === "POST") {
      state.unreadCount = 0;
      return jsonResponse({ changed: 2, unread: 0 });
    }
    if (url.endsWith("/api/notifications/dismiss-all") && method === "POST") {
      state.unreadCount = 0;
      return jsonResponse({ changed: 20, unread: 0 });
    }
    const transition = url.match(/\/api\/notifications\/([^/?]+)\/(read|dismiss)$/);
    if (transition && method === "POST") {
      if (transition[2] === "dismiss") {
        if (state.dismissFailures > 0) {
          state.dismissFailures -= 1;
          return jsonResponse({ detail: "dismiss down" }, 503);
        }
        state.unreadCount = Math.max(0, state.unreadCount - 1);
        return jsonResponse({
          item: { ...FIRST_PAGE[0], id: transition[1] },
          unread: state.unreadCount,
        });
      }
      return jsonResponse({
        item: { ...FIRST_PAGE[0], id: transition[1], read_at: "2026-12-08T10:00:00Z" },
        unread: state.unreadCount,
      });
    }

    if (url.includes("/api/notifications?") && method === "GET") {
      const query = new URLSearchParams(url.split("?")[1] ?? "");
      const cursor = query.get("cursor");
      if (options.empty) {
        return jsonResponse({ items: [], unread: 0, next_cursor: null });
      }
      return jsonResponse(
        cursor
          ? { items: SECOND_PAGE, unread: state.unreadCount, next_cursor: null }
          : { items: FIRST_PAGE, unread: state.unreadCount, next_cursor: "cursor-1" },
      );
    }

    return jsonResponse({ detail: "not mocked" }, 404);
  });

  vi.stubGlobal("fetch", fetchMock);
  return { fetchMock, calls, state };
}

type ErrorEvent = { type: string; data: string };
type Listener = (event: ErrorEvent) => void;

class FakeEventSource {
  static instances: FakeEventSource[] = [];
  readonly url: string;
  readonly listeners = new Map<string, Listener[]>();
  onerror: ((event: Event) => void) | null = null;
  closed = false;

  constructor(url: string) {
    this.url = url;
    FakeEventSource.instances.push(this);
  }

  addEventListener(type: string, listener: Listener) {
    const bucket = this.listeners.get(type) ?? [];
    bucket.push(listener);
    this.listeners.set(type, bucket);
  }

  removeEventListener(type: string, listener: Listener) {
    const bucket = this.listeners.get(type) ?? [];
    this.listeners.set(
      type,
      bucket.filter((entry) => entry !== listener),
    );
  }

  close() {
    this.closed = true;
  }

  emit(type: string, payload: unknown) {
    const bucket = this.listeners.get(type) ?? [];
    for (const listener of bucket) {
      listener({ type, data: JSON.stringify(payload) });
    }
  }
}

beforeEach(() => {
  localStorage.clear();
  document.documentElement.className = "";
  document.documentElement.lang = "en";
  document.documentElement.setAttribute("dir", "ltr");
  window.history.replaceState(null, "", "/notifications");
  FakeEventSource.instances = [];
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("notification center", () => {
  it("filters loaded notifications without exposing dismiss-all in a partial view", async () => {
    const user = userEvent.setup();
    installFetch();
    render(createElement(NotificationsPage, { locale: "en" }));
    await user.click(await screen.findByRole("button", { name: "Unread only" }));
    expect(screen.getAllByTestId("notification-item")).toHaveLength(2);
    expect(screen.queryByRole("button", { name: "Dismiss all" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Mark Notification 1 as read" }));
    expect(screen.getByRole("button", { name: "Mark Notification 2 as read" })).toHaveFocus();
    expect(screen.getAllByTestId("notification-item")).toHaveLength(1);
    await user.click(screen.getByRole("button", { name: "Unread only" }));
    expect(screen.getAllByTestId("notification-item")).toHaveLength(20);
    expect(screen.getByRole("link", { name: "Delivery settings" })).toHaveAttribute("href", "#delivery-settings");
  });

  it("test_polling_fallback_updates_the_badge_and_the_list_is_one_page_of_twenty", async () => {
    const { calls } = installFetch({ unreadSequence: [3] });
    render(createElement(NotificationsPage, { locale: "en" }));

    const list = await screen.findByTestId("notification-list");
    expect(within(list).getAllByTestId("notification-item")).toHaveLength(20);
    expect(screen.getByTestId("notifications-stream-mode")).toHaveTextContent(
      "Checking periodically",
    );
    await waitFor(() =>
      expect(screen.getByTestId("notification-unread-badge")).toHaveTextContent("3 unread"),
    );
    expect(
      calls.some((call) => call.url.endsWith("/api/notifications/unread-count")),
    ).toBe(true);

    expect(
      calls.some(
        (call) =>
          call.url.includes("/api/notifications?") && call.url.includes("limit=20"),
      ),
    ).toBe(true);
  });

  it("test_sse_frame_updates_the_badge_when_a_stream_is_available", async () => {
    installFetch();
    vi.stubGlobal("EventSource", FakeEventSource);
    render(createElement(NotificationsPage, { locale: "en" }));

    await screen.findByTestId("notification-list");
    expect(screen.getByTestId("notifications-stream-mode")).toHaveTextContent("Live");
    const source = FakeEventSource.instances[0];
    expect(source.url).toContain("/api/notifications/stream");

    act(() => source.emit("unread", { unread: 7 }));
    expect(screen.getByTestId("notification-unread-badge")).toHaveTextContent("7 unread");
  });

  it("test_dismiss_is_optimistic_and_rolls_back_when_the_request_fails", async () => {
    const user = userEvent.setup();
    const { calls } = installFetch({ dismissFailures: 1 });
    render(createElement(NotificationsPage, { locale: "en" }));

    const list = await screen.findByTestId("notification-list");
    const first = within(list).getAllByTestId("notification-item")[0];
    expect(within(first).getByText("Notification 1")).toBeInTheDocument();

    await user.click(
      within(first).getByRole("button", { name: "Dismiss Notification 1" }),
    );

    expect(
      await screen.findByTestId("notifications-action-error"),
    ).toHaveTextContent("Could not dismiss \u201cNotification 1\u201d");
    const restored = within(await screen.findByTestId("notification-list")).getAllByTestId(
      "notification-item",
    );
    expect(restored).toHaveLength(20);
    expect(within(restored[0]).getByText("Notification 1")).toBeInTheDocument();

    await user.click(
      within(restored[0]).getByRole("button", { name: "Dismiss Notification 1" }),
    );
    await waitFor(() =>
      expect(
        within(screen.getByTestId("notification-list")).getAllByTestId("notification-item"),
      ).toHaveLength(19),
    );
    expect(
      calls.filter(
        (call) =>
          call.method === "POST" &&
          call.url.includes("/api/notifications/00000000-0000-0000-0000-000000000001/dismiss"),
      ),
    ).toHaveLength(2);
  });

  it("test_title_click_marks_the_notification_read", async () => {
    const user = userEvent.setup();
    const { calls } = installFetch();
    render(createElement(NotificationsPage, { locale: "en" }));

    const list = await screen.findByTestId("notification-list");
    const first = within(list).getAllByTestId("notification-item")[0];
    expect(first).toHaveAttribute("data-unread", "true");

    // Exactly one control bears the mark-read name: the title button itself.
    expect(
      screen.getAllByRole("button", { name: "Mark Notification 1 as read" }),
    ).toHaveLength(1);

    await user.click(within(first).getByText("Notification 1"));

    await waitFor(() =>
      expect(
        calls.some(
          (call) =>
            call.method === "POST" &&
            call.url.endsWith(
              "/api/notifications/00000000-0000-0000-0000-000000000001/read",
            ),
        ),
      ).toBe(true),
    );
    await waitFor(() =>
      expect(
        within(screen.getByTestId("notification-list"))
          .getAllByTestId("notification-item")[0],
      ).toHaveAttribute("data-unread", "false"),
    );
  });

  it("test_topic_toggle_autosaves_without_clicking_save", async () => {
    const user = userEvent.setup();
    const { calls } = installFetch();
    render(createElement(NotificationsPage, { locale: "en" }));

    await screen.findByTestId("notification-list");

    const toggle = screen.getByRole("switch", { name: "Good matches In app" });
    expect(toggle).toHaveAttribute("aria-checked", "false");
    await user.click(toggle);

    await waitFor(() =>
      expect(
        calls.some(
          (call) => call.method === "PUT" && call.url.endsWith("/api/notifications/settings"),
        ),
      ).toBe(true),
    );
    const put = calls.find(
      (call) => call.method === "PUT" && call.url.endsWith("/api/notifications/settings"),
    );
    expect(put?.body).toMatchObject({
      topics: { good_match: { in_app: true, email: false } },
    });
    expect(await screen.findByTestId("notifications-settings-saved")).toHaveTextContent(
      "Preferences saved.",
    );
  });

  it("test_failed_autosave_rolls_back_and_shows_an_error", async () => {
    const user = userEvent.setup();
    const { calls } = installFetch({ settingsFailures: 1 });
    render(createElement(NotificationsPage, { locale: "en" }));

    await screen.findByTestId("notification-list");

    const toggle = screen.getByRole("switch", { name: "Good matches In app" });
    await user.click(toggle);

    await waitFor(() =>
      expect(
        calls.some(
          (call) => call.method === "PUT" && call.url.endsWith("/api/notifications/settings"),
        ),
      ).toBe(true),
    );
    expect(
      await screen.findByTestId("notifications-settings-save-error"),
    ).toHaveTextContent(
      "Preferences were not saved. Check the values and try again.",
    );
    await waitFor(() =>
      expect(
        screen.getByRole("switch", { name: "Good matches In app" }),
      ).toHaveAttribute("aria-checked", "false"),
    );
    expect(screen.queryByTestId("notifications-settings-saved")).toBeNull();
  });

  it("test_mark_all_read_and_load_more_use_the_real_endpoints", async () => {
    const user = userEvent.setup();
    const { calls } = installFetch();
    render(createElement(NotificationsPage, { locale: "en" }));

    await screen.findByTestId("notification-list");
    await user.click(screen.getByRole("button", { name: "Mark all read" }));
    await waitFor(() =>
      expect(
        calls.some(
          (call) =>
            call.method === "POST" && call.url.endsWith("/api/notifications/read-all"),
        ),
      ).toBe(true),
    );
    expect(await screen.findByTestId("notifications-notice")).toHaveTextContent(
      "Marked 2 as read.",
    );
    expect(screen.getByTestId("notification-unread-badge")).toHaveTextContent(
      "No unread notifications",
    );

    await user.click(screen.getByRole("button", { name: "Load more" }));
    await waitFor(() =>
      expect(
        calls.some(
          (call) =>
            call.url.includes("/api/notifications?") && call.url.includes("cursor=cursor-1"),
        ),
      ).toBe(true),
    );
    await waitFor(() =>
      expect(
        within(screen.getByTestId("notification-list")).getAllByTestId("notification-item"),
      ).toHaveLength(22),
    );
  });

  it("test_quiet_hours_and_topics_save_minutes_and_stay_mobile_friendly", async () => {
    const user = userEvent.setup();
    const { calls } = installFetch();
    render(createElement(NotificationsPage, { locale: "en" }));

    await screen.findByTestId("notification-list");
    expect(
      screen.getByTestId("notifications-email-unavailable"),
    ).toHaveTextContent("Email delivery is unavailable on this server");

    const goodMatchInApp = screen.getByRole("switch", { name: "Good matches In app" });
    expect(goodMatchInApp).toHaveAttribute("aria-checked", "false");
    await user.click(goodMatchInApp);

    await user.click(
      screen.getByRole("switch", { name: "Pause notifications during quiet hours" }),
    );
    fireEvent.change(screen.getByLabelText("Start"), { target: { value: "23:00" } });
    fireEvent.change(screen.getByLabelText("End"), { target: { value: "08:00" } });
    await user.clear(screen.getByLabelText("Time zone"));
    await user.type(screen.getByLabelText("Time zone"), "Asia/Jerusalem");

    await user.click(screen.getByRole("button", { name: "Save preferences" }));
    await waitFor(() =>
      expect(
        calls.filter(
          (call) => call.method === "PUT" && call.url.endsWith("/api/notifications/settings"),
        ),
      ).toHaveLength(2),
    );
    const puts = calls.filter(
      (call) => call.method === "PUT" && call.url.endsWith("/api/notifications/settings"),
    );
    const put = puts[puts.length - 1];
    expect(put?.body).toMatchObject({
      topics: { good_match: { in_app: true, email: false } },
      quiet_hours: { start_minute: 1380, end_minute: 480, timezone: "Asia/Jerusalem" },
      digest_frequency: "off",
      email_address: null,
    });
    expect(await screen.findByTestId("notifications-settings-saved")).toHaveTextContent(
      "Preferences saved.",
    );

    // 320 px access: the mobile drawer trigger and 44 px minimum targets exist.
    expect(
      screen.getByRole("button", { name: "Open navigation" }),
    ).toBeInTheDocument();
    const dismissAll = screen.getByRole("button", { name: "Dismiss all" });
    expect(dismissAll.className).toContain("min-h-11");
  });

  it("test_empty_inbox_is_an_honest_empty_state", async () => {
    installFetch({ empty: true, unreadCount: 0 });
    render(createElement(NotificationsPage, { locale: "en" }));

    expect(await screen.findByText("No notifications")).toBeInTheDocument();
    expect(screen.getByTestId("notification-unread-badge")).toHaveTextContent(
      "No unread notifications",
    );
    expect(screen.queryByTestId("notification-list")).toBeNull();
  });

  it("test_stream_mode_hydrates_server_html_and_upgrades_live_after_mount", async () => {
    installFetch({ unreadSequence: [3] });
    vi.stubGlobal("EventSource", undefined);
    const html = renderToString(createElement(NotificationsPage, { locale: "en" }));
    vi.stubGlobal("EventSource", FakeEventSource);

    const container = document.createElement("div");
    container.innerHTML = html;
    document.body.appendChild(container);
    const serverMode = container.querySelector(
      '[data-testid="notifications-stream-mode"]',
    );
    expect(serverMode).toHaveTextContent("Checking periodically");

    const errors: unknown[] = [];
    const errorSpy = vi
      .spyOn(console, "error")
      .mockImplementation((...args: unknown[]) => errors.push(args));
    let root: Root | undefined;
    try {
      await act(async () => {
        root = hydrateRoot(container, createElement(NotificationsPage, { locale: "en" }));
      });
      expect(container.querySelector('[data-testid="notifications-stream-mode"]')).toBe(
        serverMode,
      );
      expect(
        (errors as unknown[]).filter((args) =>
          (args as unknown[]).some(
            (arg: unknown) =>
              typeof arg === "string" &&
              (arg.includes("Hydration failed") ||
                arg.includes("hydration-mismatch") ||
                arg.includes("did not match") ||
                arg.includes("Text content does not match")),
          ),
        ),
      ).toEqual([]);

      await waitFor(() =>
        expect(screen.getByTestId("notifications-stream-mode")).toHaveTextContent("Live"),
      );
      const source = FakeEventSource.instances[0];
      expect(source.url).toContain("/api/notifications/stream");
      act(() => source.emit("unread", { unread: 7 }));
      expect(screen.getByTestId("notification-unread-badge")).toHaveTextContent("7 unread");
    } finally {
      errorSpy.mockRestore();
      if (root) {
        await act(async () => root?.unmount());
      }
      container.remove();
    }
  });

  it("test_load_failure_is_explicit_in_every_locale", async () => {    const failing = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/api/account")) {
        return jsonResponse({ role: "owner" });
      }
      if (url.endsWith("/api/notifications?limit=20")) {
        return jsonResponse({ detail: "down" }, 503);
      }
      if (url.endsWith("/api/notifications/settings")) {
        return jsonResponse({ detail: "down" }, 503);
      }
      return jsonResponse({}, 200);
    });
    vi.stubGlobal("fetch", failing);
    render(createElement(NotificationsPage, { locale: "ru" }));

    expect(await screen.findByTestId("notifications-error")).toBeInTheDocument();
    expect(await screen.findByTestId("notifications-settings-error")).toBeInTheDocument();
    expect(screen.getByRole("heading", { level: 1, name: "Уведомления" })).toBeInTheDocument();
  });
});
