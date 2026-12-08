import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const routerMock = vi.hoisted(() => ({ push: vi.fn(), replace: vi.fn() }));

vi.mock("next/navigation", () => ({
  usePathname: () => "/",
  useRouter: () => routerMock,
}));
vi.mock("next/link", () => ({
  default: ({ href, children, ...props }: { href: string; children: React.ReactNode }) => (
    <a href={href} {...props}>
      {children}
    </a>
  ),
}));

import Home from "@/components/home";

type AccountFixture = "owner" | "member" | "missing-role" | "unknown-role" | "error" | "timeout" | "pending";

function accountResponse(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

function onboardingStatus(overrides: Record<string, unknown> = {}) {
  return {
    initialized: true,
    ready: true,
    needs_onboarding: false,
    sample_data: false,
    sample_profile: null,
    draft: null,
    recovery: [],
    profile: null,
    profile_version: null,
    settings: {
      sources: { greenhouse: false, lever: false, ashby: false, remoteok: false },
      onboarding: {
        initialized: true,
        completed_steps: ["profile", "sources", "ai"],
        skipped_steps: [],
        llm_provider: "none",
        llm_model: null,
      },
    },
    ...overrides,
  };
}

function statusResponse(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

type FetchOptions = {
  account?: AccountFixture;
  onboarding?: () => Response | Promise<Response>;
};

function installFetch(options: FetchOptions = {}) {
  const fixture = options.account ?? "owner";
  const fetchMock = vi.fn((input: RequestInfo | URL) => {
    const url = String(input);
    if (url.endsWith("/api/account")) {
      switch (fixture) {
        case "owner":
          return Promise.resolve(accountResponse({ role: "owner" }));
        case "member":
          return Promise.resolve(accountResponse({ role: "member" }));
        case "missing-role":
          return Promise.resolve(accountResponse({ id: "user-1" }));
        case "unknown-role":
          return Promise.resolve(accountResponse({ role: "superuser" }));
        case "error":
          return Promise.resolve(accountResponse({ detail: "boom" }, 500));
        case "timeout":
          return Promise.reject(new DOMException("timed out", "TimeoutError"));
        default:
          return new Promise<Response>(() => undefined);
      }
    }
    if (url.endsWith("/api/onboarding/draft")) {
      return options.onboarding
        ? options.onboarding()
        : Promise.resolve(statusResponse(onboardingStatus()));
    }
    return new Promise<Response>(() => undefined);
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

beforeEach(() => {
  localStorage.clear();
  document.documentElement.className = "";
  document.documentElement.lang = "en";
  document.documentElement.setAttribute("dir", "ltr");
  routerMock.push.mockClear();
  routerMock.replace.mockClear();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("home account boundary", () => {
  it("test_account_loading_state_is_explicit_and_admin_is_hidden", async () => {
    installFetch({ account: "pending" });
    render(<Home locale="en" />);

    expect(screen.getByTestId("account-role")).toHaveTextContent("Role loading");
    expect(screen.getByText("Loading the local account")).toBeInTheDocument();
    expect(screen.getByText("1 of 6")).toBeInTheDocument();
    expect(screen.queryByText("Administration")).not.toBeInTheDocument();
    await waitFor(() => expect(screen.getByTestId("today-queue")).toBeInTheDocument());
  });

  it("test_owner_account_presents_administrator_and_seven_destinations", async () => {
    installFetch({ account: "owner" });
    render(<Home locale="en" />);

    await waitFor(() =>
      expect(screen.getByTestId("account-role")).toHaveTextContent("Owner · Administrator"),
    );
    expect(screen.getByText("1 of 7")).toBeInTheDocument();
    expect(screen.getAllByText("Administration").length).toBeGreaterThan(0);
    await waitFor(() =>
      expect(screen.getByRole("heading", { level: 2, name: "Decision queue" })).toBeInTheDocument(),
    );
  });

  it("test_member_account_cannot_see_administration", async () => {
    installFetch({ account: "member" });
    render(<Home locale="en" />);

    await waitFor(() => expect(screen.getByTestId("account-role")).toHaveTextContent("Member"));
    expect(screen.getByText("1 of 6")).toBeInTheDocument();
    expect(screen.queryByText("Administration")).not.toBeInTheDocument();
  });

  it("test_http_500_maps_to_an_unavailable_role", async () => {
    installFetch({ account: "error" });
    render(<Home locale="en" />);

    await waitFor(() =>
      expect(screen.getByTestId("account-role")).toHaveTextContent("Role unavailable"),
    );
    expect(screen.getByText("Account role unavailable")).toBeInTheDocument();
    expect(screen.getByText("1 of 6")).toBeInTheDocument();
    expect(screen.queryByText("Administration")).not.toBeInTheDocument();
  });

  it("test_missing_role_maps_to_unavailable", async () => {
    installFetch({ account: "missing-role" });
    render(<Home locale="en" />);

    await waitFor(() =>
      expect(screen.getByTestId("account-role")).toHaveTextContent("Role unavailable"),
    );
    expect(screen.getByText("Account role unavailable")).toBeInTheDocument();
  });

  it("test_unknown_role_maps_to_unavailable", async () => {
    installFetch({ account: "unknown-role" });
    render(<Home locale="en" />);

    await waitFor(() =>
      expect(screen.getByTestId("account-role")).toHaveTextContent("Role unavailable"),
    );
    expect(screen.getByText("Account role unavailable")).toBeInTheDocument();
    expect(screen.queryByText("Administration")).not.toBeInTheDocument();
  });

  it("test_account_timeout_maps_to_unavailable", async () => {
    installFetch({ account: "timeout" });
    render(<Home locale="en" />);

    await waitFor(() =>
      expect(screen.getByTestId("account-role")).toHaveTextContent("Role unavailable"),
    );
    expect(screen.getByText("Account role unavailable")).toBeInTheDocument();
  });
});

describe("today landing", () => {
  it("test_initialized_user_sees_an_honest_empty_queue_and_next_action", async () => {
    installFetch();
    render(<Home locale="en" />);

    await waitFor(() => expect(screen.getByTestId("today-queue")).toBeInTheDocument());
    expect(screen.getByTestId("today-empty")).toHaveTextContent("No jobs yet");
    expect(screen.getByTestId("next-action")).toHaveTextContent("Next action");
    expect(screen.getByRole("link", { name: "Review your setup" })).toHaveAttribute(
      "href",
      "/onboarding",
    );
    expect(screen.queryByTestId("sample-job")).not.toBeInTheDocument();
  });

  it("test_sample_data_is_marked_synthetic_and_never_looks_real", async () => {
    installFetch({
      onboarding: () =>
        Promise.resolve(
          statusResponse(
            onboardingStatus({
              sample_data: true,
              sample_profile: { full_name: "Sample Candidate" },
            }),
          ),
        ),
    });
    render(<Home locale="en" />);

    await waitFor(() => expect(screen.getByTestId("sample-job")).toBeInTheDocument());
    const sample = screen.getByTestId("sample-job");
    expect(sample).toHaveTextContent("Sample data");
    expect(sample).toHaveTextContent(/synthetic/i);
    expect(screen.getByRole("link", { name: "Replace sample data" })).toHaveAttribute(
      "href",
      "/onboarding",
    );
  });

  it("test_uninitialized_user_is_redirected_to_localized_onboarding", async () => {
    installFetch({
      onboarding: () =>
        Promise.resolve(
          statusResponse(onboardingStatus({ initialized: false, needs_onboarding: true })),
        ),
    });
    render(<Home locale="ru" />);

    await waitFor(() => expect(routerMock.replace).toHaveBeenCalledWith("/ru/onboarding"));
    expect(screen.getByText("Открываем настройку")).toBeInTheDocument();
  });

  it("test_api_failure_is_a_retryable_error_not_a_redirect_loop", async () => {
    let attempts = 0;
    installFetch({
      onboarding: () => {
        attempts += 1;
        return attempts === 1
          ? Promise.resolve(statusResponse({ detail: "unavailable" }, 503))
          : Promise.resolve(statusResponse(onboardingStatus()));
      },
    });
    render(<Home locale="en" />);

    await waitFor(() => expect(screen.getByTestId("landing-error")).toBeInTheDocument());
    expect(screen.getByTestId("landing-error")).toHaveTextContent("Today could not load");
    expect(routerMock.replace).not.toHaveBeenCalled();

    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(screen.getByTestId("today-queue")).toBeInTheDocument());
  });
});

describe("localized home", () => {
  it("test_russian_home_content_is_present_before_account_data", async () => {
    installFetch({ account: "pending" });
    render(<Home locale="ru" />);

    expect(screen.getByRole("heading", { level: 1, name: "Сегодня" })).toBeInTheDocument();
    expect(screen.getByText("1 из 6")).toBeInTheDocument();
    expect(screen.getByText("Загружается локальная учётная запись")).toBeInTheDocument();
    expect(
      screen.getByRole("navigation", { name: "Основная навигация" }),
    ).toBeInTheDocument();
    expect(screen.getAllByText("Недоступно в этой сборке").length).toBeGreaterThan(0);
    expect(document.documentElement.dir).toBe("ltr");
    await waitFor(() =>
      expect(screen.getByRole("heading", { level: 2, name: "Очередь решений" })).toBeInTheDocument(),
    );
    expect(screen.getByText("Вакансий пока нет")).toBeInTheDocument();
  });

  it("test_hebrew_home_uses_rtl_and_hebrew_queue", async () => {
    installFetch({ account: "pending" });
    render(<Home locale="he" />);

    expect(screen.getByRole("heading", { level: 1, name: "היום" })).toBeInTheDocument();
    expect(screen.getByText("1 מתוך 6")).toBeInTheDocument();
    expect(screen.getByText("החשבון המקומי נטען")).toBeInTheDocument();
    expect(screen.getByRole("navigation", { name: "ניווט ראשי" })).toBeInTheDocument();
    expect(document.documentElement.dir).toBe("rtl");
    expect(document.documentElement.lang).toBe("he");
    await waitFor(() =>
      expect(screen.getByRole("heading", { level: 2, name: "תור החלטות" })).toBeInTheDocument(),
    );
    expect(screen.getByText("אין עדיין משרות")).toBeInTheDocument();
  });
});
