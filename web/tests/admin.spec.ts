import { createElement } from "react";

import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("next/navigation", () => ({
  usePathname: () => "/admin",
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
}));
vi.mock("next/link", () => ({
  default: ({ href, children, ...props }: { href: string; children: React.ReactNode }) =>
    createElement("a", { href, ...props }, children),
}));

import AdminPage from "@/components/admin";

const USER_A = {
  id: "11111111-1111-1111-1111-111111111111",
  email: "ada@example.com",
  role: "member",
  status: "active",
  is_owner: false,
  created_at: "2026-11-01T10:00:00Z",
  deactivated_at: null as string | null,
  deleted_at: null as string | null,
  active_sessions: 2,
};

const USER_B = {
  ...USER_A,
  id: "22222222-2222-2222-2222-222222222222",
  email: "grace@example.com",
  active_sessions: 0,
};

const SESSION = {
  id: "33333333-3333-3333-3333-333333333333",
  user_id: USER_A.id,
  created_at: "2026-12-01T10:00:00Z",
  expires_at: "2027-01-01T10:00:00Z",
  revoked_at: null as string | null,
};

const INVITATION = {
  id: "44444444-4444-4444-4444-444444444444",
  email: "new@example.com",
  role: "member",
  created_at: "2026-12-08T08:00:00Z",
  expires_at: "2026-12-15T08:00:00Z",
  accepted_at: null,
  revoked_at: null,
};

const JOB = {
  id: "55555555-5555-5555-5555-555555555555",
  title: "Staff Engineer",
  company: "Example",
  source: "greenhouse",
  collected_at: "2026-12-07T10:00:00Z",
};

const RUN = {
  id: "66666666-6666-6666-6666-666666666666",
  user_id: USER_A.id,
  user_email: USER_A.email,
  status: "running",
  stop_actor: null,
  stop_reason: null,
  created_at: "2026-12-08T07:00:00Z",
  stopped_at: null,
};

const AUDIT = {
  id: 91,
  actor_user_id: USER_A.id,
  action: "invitation.created",
  target_user_id: null,
  detail: { email: "new@example.com", role: "member" },
  created_at: "2026-12-08T08:00:00Z",
};

const MONITORING = {
  checked_at: "2026-12-08T09:00:00Z",
  database_ok: true,
  users_total: 12,
  users_active: 9,
  active_sessions: 4,
  open_discovery_runs: 1,
  jobs_total: 34,
  last_audit_at: "2026-12-08T08:00:00Z",
  redis: { configured: true, probed: false, note: "not probed" },
};

function jsonResponse(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

type Call = { path: string; method: string; body: string | null };
type Handler = (url: URL, method: string, body: string | null) => Response | null;

function installFetch(handler: Handler = () => null) {
  const calls: Call[] = [];
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init: RequestInit = {}) => {
    const url = new URL(String(input), "http://localhost");
    const method = init.method ?? "GET";
    const body = typeof init.body === "string" ? init.body : null;
    calls.push({ path: `${url.pathname}${url.search}`, method, body });
    if (url.pathname === "/api/account") {
      return jsonResponse({ role: "owner" });
    }
    if (url.pathname === "/api/healthz") {
      return jsonResponse({ status: "ok" });
    }
    return handler(url, method, body) ?? jsonResponse({ detail: "not mocked" }, 404);
  });
  vi.stubGlobal("fetch", fetchMock);
  return calls;
}

function posts(calls: Call[], suffix: string) {
  return calls.filter((call) => call.method === "POST" && call.path.endsWith(suffix));
}

function gets(calls: Call[], prefix: string) {
  return calls.filter((call) => call.method === "GET" && call.path.startsWith(prefix));
}

async function openReady(handler: Handler) {
  const calls = installFetch(handler);
  render(createElement(AdminPage, { locale: "en" }));
  await screen.findByTestId("admin-tabs");
  return calls;
}

beforeEach(() => {
  localStorage.clear();
  document.documentElement.className = "";
  document.documentElement.lang = "en";
  document.documentElement.setAttribute("dir", "ltr");
  window.history.replaceState(null, "", "/admin");
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("admin console", () => {
  it("moves focus without switching panels until keyboard activation", async () => {
    const calls = await openReady((url) => url.pathname === "/api/admin/monitoring" ? jsonResponse(MONITORING) : null);
    const user = userEvent.setup();
    const tabs = within(screen.getByTestId("admin-tabs")).getAllByRole("tab");
    expect(tabs).toHaveLength(6);
    tabs[0].focus();
    await user.keyboard("{End}");
    await waitFor(() => expect(tabs[5]).toHaveFocus());
    expect(tabs[0]).toHaveAttribute("aria-selected", "true");
    expect(gets(calls, "/api/admin/audit")).toHaveLength(0);
    await user.keyboard("{Home}");
    await waitFor(() => expect(tabs[0]).toHaveFocus());
    await user.keyboard("{ArrowRight}");
    await waitFor(() => expect(tabs[1]).toHaveFocus());
    expect(gets(calls, "/api/admin/users")).toHaveLength(0);
    await user.keyboard("{Enter}");
    await waitFor(() => expect(tabs[1]).toHaveAttribute("aria-selected", "true"));
    expect(screen.queryByTestId("admin-monitoring")).toBeNull();
  });
  it("test_admin_denies_non_admin_without_dashboard", async () => {
    const calls = installFetch((url) =>
      url.pathname === "/api/admin/monitoring"
        ? jsonResponse({ detail: "Admin access required" }, 403)
        : null,
    );
    render(createElement(AdminPage, { locale: "en" }));

    const denied = await screen.findByTestId("admin-denied");
    expect(within(denied).getByText("Admin access required")).toBeInTheDocument();
    expect(screen.getByTestId("admin-denied-status")).toHaveTextContent("403");
    expect(screen.queryByTestId("admin-tabs")).toBeNull();
    expect(screen.queryByTestId("admin-monitoring")).toBeNull();
    expect(screen.queryByTestId("admin-page")).toBeNull();
    expect(gets(calls, "/api/admin/monitoring")).toHaveLength(1);

    cleanup();
    installFetch((url) =>
      url.pathname === "/api/admin/monitoring"
        ? jsonResponse({ detail: "Authentication required" }, 401)
        : null,
    );
    render(createElement(AdminPage, { locale: "en" }));
    expect(await screen.findByTestId("admin-denied")).toBeInTheDocument();
    expect(screen.getByTestId("admin-denied-status")).toHaveTextContent("401");
  });

  it("test_monitoring_shows_real_probe_and_honest_not_probed_components", async () => {
    await openReady((url) =>
      url.pathname === "/api/admin/monitoring" ? jsonResponse(MONITORING) : null,
    );

    const database = await screen.findByTestId("admin-probe-database");
    expect(within(database).getByText("OK")).toBeInTheDocument();
    expect(within(database).getByText("Probed · query succeeded")).toBeInTheDocument();

    const redis = screen.getByTestId("admin-probe-redis");
    expect(within(redis).getByText("Not probed")).toBeInTheDocument();
    expect(
      within(redis).getByText(/queue health is reported by workers/),
    ).toBeInTheDocument();

    expect(screen.getByTestId("admin-count-users-total")).toHaveTextContent("12");
    expect(screen.getByTestId("admin-count-open-runs")).toHaveTextContent("1");
    expect(screen.getByTestId("admin-count-jobs-total")).toHaveTextContent("34");
  });

  it("test_users_pagination_and_state_change_requires_confirmation", async () => {
    const user = userEvent.setup();
    const calls = await openReady((url, method) => {
      if (url.pathname === "/api/admin/monitoring") return jsonResponse(MONITORING);
      if (url.pathname === "/api/admin/users" && method === "GET") {
        const page = Number(url.searchParams.get("page") ?? 1);
        return jsonResponse({
          items: page === 2 ? [USER_B] : [USER_A],
          total: 25,
          page,
          page_size: 20,
        });
      }
      if (url.pathname === `/api/admin/users/${USER_A.id}/state` && method === "POST") {
        return jsonResponse({ ...USER_A, status: "deactivated", deactivated_at: "2026-12-08T09:30:00Z" });
      }
      return null;
    });

    await user.click(screen.getByRole("tab", { name: "Users" }));

    const row = await screen.findByTestId(`admin-user-${USER_A.id}`);
    expect(within(row).getByText("ada@example.com")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Next" }));
    await waitFor(() =>
      expect(
        gets(calls, "/api/admin/users").some((call) => call.path.includes("page=2")),
      ).toBe(true),
    );
    const secondRow = await screen.findByTestId(`admin-user-${USER_B.id}`);
    expect(within(secondRow).getByText("grace@example.com")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Previous" }));
    const firstRow = await screen.findByTestId(`admin-user-${USER_A.id}`);
    const menu = within(firstRow).getByRole("button", { name: /Actions.*ada@example.com/ });
    await user.click(menu);
    await user.click(await screen.findByRole("menuitem", { name: "Deactivate" }));
    const cancel = await screen.findByRole("button", { name: "Cancel" });
    await waitFor(() => expect(cancel).toHaveFocus());
    await user.keyboard("{Escape}");
    await waitFor(() => expect(screen.queryByTestId("admin-confirm")).toBeNull());
    expect(posts(calls, `/api/admin/users/${USER_A.id}/state`)).toHaveLength(0);
    await user.click(menu);
    await user.click(await screen.findByRole("menuitem", { name: "Deactivate" }));

    const confirm = await screen.findByTestId("admin-confirm");
    expect(confirm).toHaveTextContent("Set ada@example.com to Deactivate?");
    expect(posts(calls, `/api/admin/users/${USER_A.id}/state`)).toHaveLength(0);

    await user.click(within(confirm).getByRole("button", { name: "Confirm" }));

    await waitFor(() => expect(posts(calls, `/api/admin/users/${USER_A.id}/state`)).toHaveLength(1));
    const call = posts(calls, `/api/admin/users/${USER_A.id}/state`)[0];
    expect(JSON.parse(call.body ?? "{}")).toEqual({ state: "deactivated" });
    await waitFor(() => expect(screen.queryByTestId("admin-confirm")).toBeNull());
  });

  it("rechecks account state after an uncertain timeout without replaying a change", async () => {
    const user = userEvent.setup();
    const calls = await openReady((url, method) => {
      if (url.pathname === "/api/admin/monitoring") return jsonResponse(MONITORING);
      if (url.pathname === "/api/admin/users" && method === "GET") {
        return jsonResponse({ items: [USER_A], total: 1, page: 1, page_size: 20 });
      }
      if (method === "POST") throw new DOMException("Timed out", "TimeoutError");
      return null;
    });
    await user.click(screen.getByRole("tab", { name: "Users" }));
    await user.click(await screen.findByRole("button", { name: /Actions.*ada@example.com/ }));
    await user.click(await screen.findByRole("menuitem", { name: "Deactivate" }));
    await user.click(await screen.findByRole("button", { name: "Confirm" }));
    expect(await screen.findByText(/server did not confirm/i)).toBeVisible();
    expect(screen.queryByRole("alertdialog")).toBeNull();
    expect(gets(calls, "/api/admin/users")).toHaveLength(2);
    expect(posts(calls, `/api/admin/users/${USER_A.id}/state`)).toHaveLength(1);
  });

  it("test_user_detail_revokes_a_session_through_the_admin_api", async () => {
    const user = userEvent.setup();
    const calls = await openReady((url, method) => {
      if (url.pathname === "/api/admin/monitoring") return jsonResponse(MONITORING);
      if (url.pathname === "/api/admin/users" && method === "GET") {
        return jsonResponse({ items: [USER_A], total: 1, page: 1, page_size: 20 });
      }
      if (url.pathname === `/api/admin/users/${USER_A.id}` && method === "GET") {
        return jsonResponse({ ...USER_A, sessions: [SESSION] });
      }
      if (url.pathname === `/api/admin/sessions/${SESSION.id}/revoke` && method === "POST") {
        return jsonResponse({ ...SESSION, revoked_at: "2026-12-08T09:40:00Z" });
      }
      return null;
    });

    await user.click(screen.getByRole("tab", { name: "Users" }));
    const row = await screen.findByTestId(`admin-user-${USER_A.id}`);
    await user.click(within(row).getByRole("button", { name: "Details" }));

    const detail = await screen.findByTestId("admin-user-detail");
    const sessionRow = await within(detail).findByTestId(`admin-session-${SESSION.id}`);
    await user.click(within(sessionRow).getByRole("button", { name: "Revoke" }));

    await waitFor(() =>
      expect(posts(calls, `/api/admin/sessions/${SESSION.id}/revoke`)).toHaveLength(1),
    );
    await waitFor(() =>
      expect(within(sessionRow).getByText("Revoked")).toBeInTheDocument(),
    );
  });

  it("shows revocation errors in the dialog and can retry without closing it", async () => {
    let attempts = 0;
    const user = userEvent.setup();
    const calls = await openReady((url, method) => {
      if (url.pathname === "/api/admin/monitoring") return jsonResponse(MONITORING);
      if (url.pathname === "/api/admin/users" && method === "GET") {
        return jsonResponse({ items: [USER_A], total: 1, page: 1, page_size: 10 });
      }
      if (url.pathname === `/api/admin/users/${USER_A.id}/sessions` && method === "GET") {
        return jsonResponse([SESSION]);
      }
      if (url.pathname === `/api/admin/users/${USER_A.id}/sessions/revoke` && method === "POST") {
        if (++attempts === 1) return jsonResponse({ detail: "offline" }, 503);
        return jsonResponse({ revoked: 1 });
      }
      return null;
    });

    await user.click(screen.getByRole("tab", { name: "Sessions" }));
    await user.type(
      screen.getByLabelText("Search"),
      "ada",
    );
    await user.click(screen.getByRole("button", { name: "Search" }));

    const choice = await screen.findByRole("button", { name: "ada@example.com" });
    await user.click(choice);

    const sessions = await screen.findByTestId("admin-sessions");
    expect(
      await within(sessions).findByTestId(`admin-session-${SESSION.id}`),
    ).toBeInTheDocument();

    await user.click(within(sessions).getByRole("button", { name: "Revoke all" }));
    const confirm = await screen.findByTestId("admin-confirm");
    await user.click(within(confirm).getByRole("button", { name: "Confirm" }));

    expect(await within(confirm).findByRole("alert")).toHaveTextContent("The session could not be revoked.");
    expect(attempts).toBe(1);
    await user.click(within(confirm).getByRole("button", { name: "Confirm" }));
    await waitFor(() =>
      expect(posts(calls, `/api/admin/users/${USER_A.id}/sessions/revoke`)).toHaveLength(2),
    );
    expect(await screen.findByText("Revoked 1 sessions.")).toBeInTheDocument();
  });

  it("test_invitation_token_is_shown_once_and_listed", async () => {
    const user = userEvent.setup();
    const calls = await openReady((url, method) => {
      if (url.pathname === "/api/admin/monitoring") return jsonResponse(MONITORING);
      if (url.pathname === "/api/admin/invitations" && method === "GET") {
        return jsonResponse([INVITATION]);
      }
      if (url.pathname === "/api/admin/invitations" && method === "POST") {
        return jsonResponse({
          invitation: INVITATION,
          token: "tok_live_123456",
          accept_path: "/api/auth/invitations/accept",
        });
      }
      return null;
    });

    await user.click(screen.getByRole("tab", { name: "Invitations" }));
    const email = await screen.findByLabelText("Email");
    await user.type(email, "new@example.com");
    await user.click(screen.getByRole("button", { name: "Create invitation" }));

    const result = await screen.findByTestId("admin-invitation-result");
    expect(within(result).getByTestId("admin-invitation-token")).toHaveTextContent(
      "tok_live_123456",
    );
    expect(within(result).getByText("/api/auth/invitations/accept")).toBeInTheDocument();
    expect(within(result).getByText(/shown once/)).toBeInTheDocument();

    const createCall = posts(calls, "/api/admin/invitations")[0];
    expect(JSON.parse(createCall.body ?? "{}")).toEqual({
      email: "new@example.com",
      role: "member",
    });

    expect(
      await screen.findByTestId(`admin-invitation-${INVITATION.id}`),
    ).toBeInTheDocument();

    await user.click(within(result).getByRole("button", { name: "I copied it" }));
    expect(screen.queryByTestId("admin-invitation-token")).toBeNull();
  });

  it("test_jobs_and_discovery_stop_requires_a_reason", async () => {
    const user = userEvent.setup();
    const calls = await openReady((url, method) => {
      if (url.pathname === "/api/admin/monitoring") return jsonResponse(MONITORING);
      if (url.pathname === "/api/admin/jobs") {
        return jsonResponse({ items: [JOB], total: 1, page: 1, page_size: 20 });
      }
      if (url.pathname === "/api/admin/discovery/runs") {
        return jsonResponse({ items: [RUN], total: 1, page: 1, page_size: 20 });
      }
      if (
        url.pathname === `/api/admin/discovery/runs/${RUN.id}/stop` &&
        method === "POST"
      ) {
        return jsonResponse({
          ...RUN,
          status: "stopped_by_user",
          stop_actor: "admin",
          stop_reason: "operator check",
          stopped_at: "2026-12-08T09:50:00Z",
        });
      }
      return null;
    });

    await user.click(screen.getByRole("tab", { name: "Jobs & discovery" }));

    const jobs = await screen.findByTestId("admin-jobs");
    expect(await within(jobs).findByText("Staff Engineer")).toBeInTheDocument();

    const runRow = await screen.findByTestId(`admin-run-${RUN.id}`);
    await user.click(within(runRow).getByRole("button", { name: "Stop run" }));

    const confirm = await screen.findByTestId("admin-stop-confirm");
    const stopButton = within(confirm).getByRole("button", { name: "Stop now" });
    expect(stopButton).toBeDisabled();

    await user.type(within(confirm).getByLabelText("Reason"), "operator check");
    await user.click(stopButton);

    await waitFor(() =>
      expect(posts(calls, `/api/admin/discovery/runs/${RUN.id}/stop`)).toHaveLength(1),
    );
    const call = posts(calls, `/api/admin/discovery/runs/${RUN.id}/stop`)[0];
    expect(JSON.parse(call.body ?? "{}")).toEqual({ reason: "operator check" });
    await waitFor(() => expect(screen.queryByTestId("admin-stop-confirm")).toBeNull());
  });

  it("test_audit_lists_recent_events", async () => {
    const user = userEvent.setup();
    await openReady((url) => {
      if (url.pathname === "/api/admin/monitoring") return jsonResponse(MONITORING);
      if (url.pathname === "/api/admin/audit") return jsonResponse([AUDIT]);
      return null;
    });

    await user.click(screen.getByRole("tab", { name: "Audit" }));
    const row = await screen.findByTestId(`admin-audit-${AUDIT.id}`);
    expect(within(row).getByText("invitation.created")).toBeInTheDocument();
    expect(within(row).getByText(/new@example.com/)).toBeInTheDocument();
  });

  it("test_localized_headings_and_tabs_render_from_the_lane_catalog", async () => {
    installFetch((url) =>
      url.pathname === "/api/admin/monitoring" ? jsonResponse(MONITORING) : null,
    );
    render(createElement(AdminPage, { locale: "ru" }));
    expect(
      await screen.findByRole("heading", { level: 1, name: "Администрирование" }),
    ).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "Пользователи" })).toBeInTheDocument();

    cleanup();
    installFetch((url) =>
      url.pathname === "/api/admin/monitoring" ? jsonResponse(MONITORING) : null,
    );
    render(createElement(AdminPage, { locale: "he" }));
    expect(
      await screen.findByRole("heading", { level: 1, name: "ניהול" }),
    ).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "משתמשים" })).toBeInTheDocument();
  });
});
