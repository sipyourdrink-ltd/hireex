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

function jsonResponse(body: unknown, status = 200) {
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

function job(overrides: Record<string, unknown> = {}) {
  return {
    id: "job-1",
    url: "https://example.test/job-1",
    attribution: "Example",
    source: "greenhouse",
    source_job_id: "gh-1",
    title: "Senior Platform Engineer",
    company: "Acme",
    location: "Remote",
    work_type: "remote",
    salary_min: null,
    salary_max: null,
    salary_currency: null,
    salary_period: null,
    keywords: [],
    description: "Build the platform that carries every product team.",
    posted_at: null,
    collected_at: "2026-12-01T00:00:00Z",
    first_seen_at: "2026-12-01T00:00:00Z",
    last_seen_at: "2026-12-01T00:00:00Z",
    action: "open",
    archived: false,
    score: null,
    raw_score: null,
    duplicate: null,
    ...overrides,
  };
}

const emptyPage = {
  items: [],
  total: 0,
  page: 1,
  page_size: 5,
  has_next: false,
};

type FetchOptions = {
  account?: AccountFixture;
  onboarding?: () => Response | Promise<Response>;
  jobs?: () => Response | Promise<Response>;
  stats?: () => Response | Promise<Response>;
};

function installFetch(options: FetchOptions = {}) {
  const fixture = options.account ?? "owner";
  const fetchMock = vi.fn((input: RequestInfo | URL) => {
    const url = String(input);
    if (url.endsWith("/api/account")) {
      switch (fixture) {
        case "owner":
          return Promise.resolve(jsonResponse({ role: "owner" }));
        case "member":
          return Promise.resolve(jsonResponse({ role: "member" }));
        case "missing-role":
          return Promise.resolve(jsonResponse({ id: "user-1" }));
        case "unknown-role":
          return Promise.resolve(jsonResponse({ role: "superuser" }));
        case "error":
          return Promise.resolve(jsonResponse({ detail: "boom" }, 500));
        case "timeout":
          return Promise.reject(new DOMException("timed out", "TimeoutError"));
        default:
          return new Promise<Response>(() => undefined);
      }
    }
    if (url.endsWith("/api/onboarding/draft")) {
      return options.onboarding
        ? options.onboarding()
        : Promise.resolve(jsonResponse(onboardingStatus()));
    }
    if (url.includes("/api/jobs/stats")) {
      return options.stats
        ? options.stats()
        : Promise.resolve(jsonResponse({ total: 0, scored: 0, min_score: null, max_score: null, avg_score: null }));
    }
    if (url.includes("/api/jobs?")) {
      return options.jobs ? options.jobs() : Promise.resolve(jsonResponse(emptyPage));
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
    expect(screen.queryByText("Administration")).not.toBeInTheDocument();
    await waitFor(() => expect(screen.getByTestId("today-queue")).toBeInTheDocument());
  });

  it("test_owner_account_presents_administrator", async () => {
    installFetch({ account: "owner" });
    render(<Home locale="en" />);

    await waitFor(() =>
      expect(screen.getByTestId("account-role")).toHaveTextContent("Owner · Administrator"),
    );
    expect(screen.getAllByText("Administration").length).toBeGreaterThan(0);
    await waitFor(() =>
      expect(screen.getByRole("heading", { level: 2, name: "Decision briefing" })).toBeInTheDocument(),
    );
  });

  it("test_member_account_cannot_see_administration", async () => {
    installFetch({ account: "member" });
    render(<Home locale="en" />);

    await waitFor(() => expect(screen.getByTestId("account-role")).toHaveTextContent("Member"));
    expect(screen.queryByText("Administration")).not.toBeInTheDocument();
  });

  it("test_http_500_maps_to_an_unavailable_role", async () => {
    installFetch({ account: "error" });
    render(<Home locale="en" />);

    await waitFor(() =>
      expect(screen.getByTestId("account-role")).toHaveTextContent("Role unavailable"),
    );
    expect(screen.queryByText("Administration")).not.toBeInTheDocument();
  });

  it("test_missing_role_maps_to_unavailable", async () => {
    installFetch({ account: "missing-role" });
    render(<Home locale="en" />);

    await waitFor(() =>
      expect(screen.getByTestId("account-role")).toHaveTextContent("Role unavailable"),
    );
  });

  it("test_unknown_role_maps_to_unavailable", async () => {
    installFetch({ account: "unknown-role" });
    render(<Home locale="en" />);

    await waitFor(() =>
      expect(screen.getByTestId("account-role")).toHaveTextContent("Role unavailable"),
    );
    expect(screen.queryByText("Administration")).not.toBeInTheDocument();
  });

  it("test_account_timeout_maps_to_unavailable", async () => {
    installFetch({ account: "timeout" });
    render(<Home locale="en" />);

    await waitFor(() =>
      expect(screen.getByTestId("account-role")).toHaveTextContent("Role unavailable"),
    );
  });
});

describe("today briefing", () => {
  it("test_initialized_user_sees_an_honest_empty_briefing_and_source_action", async () => {
    installFetch();
    render(<Home locale="en" />);

    await waitFor(() => expect(screen.getByTestId("today-queue")).toBeInTheDocument());
    await waitFor(() => expect(screen.getByTestId("today-empty")).toBeInTheDocument());
    expect(screen.getByTestId("today-empty")).toHaveTextContent("No jobs yet");
    expect(screen.getByTestId("briefing-counts")).toHaveTextContent("Open0");
    expect(screen.getByTestId("briefing-counts")).toHaveTextContent("Scored0");
    expect(screen.getByTestId("next-action")).toHaveTextContent("Next action");
    expect(screen.getAllByRole("link", { name: "Connect job sources" })[0]).toHaveAttribute(
      "href",
      "/settings?tab=sources",
    );
    expect(screen.getAllByRole("link", { name: "Open jobs" })[0]).toHaveAttribute("href", "/jobs");
    expect(screen.queryByTestId("sample-job")).not.toBeInTheDocument();
    expect(screen.queryByTestId("briefing-job")).not.toBeInTheDocument();
  });

  it("test_live_jobs_render_cards_with_honest_scores_and_live_counts", async () => {
    installFetch({
      jobs: () =>
        Promise.resolve(
          jsonResponse({
            items: [
              job({ id: "a", title: "Staff Engineer", score: 84.4 }),
              job({ id: "b", title: "Unscored Role", score: null, company: "Beta" }),
            ],
            total: 12,
            page: 1,
            page_size: 5,
            has_next: true,
          }),
        ),
      stats: () => Promise.resolve(jsonResponse({ total: 12, scored: 7 })),
    });
    render(<Home locale="en" />);

    await waitFor(() => expect(screen.getAllByTestId("briefing-job")).toHaveLength(2));
    expect(screen.getByText("Staff Engineer")).toBeInTheDocument();
    expect(screen.getByText("84% match")).toBeInTheDocument();
    expect(screen.getByText("Unscored Role")).toBeInTheDocument();
    expect(screen.getByText("Not scored")).toBeInTheDocument();
    expect(screen.getByTestId("briefing-counts")).toHaveTextContent("Open12");
    expect(screen.getByTestId("briefing-counts")).toHaveTextContent("Scored7");
    expect(screen.getAllByText("Posting date unknown").length).toBe(2);
    expect(screen.getAllByText("Build the platform that carries every product team.")).toHaveLength(2);
    expect(screen.getByRole("link", { name: "Staff Engineer" })).toHaveAttribute(
      "target",
      "_blank",
    );
    expect(screen.getByRole("link", { name: "Review in Triage" })).toHaveAttribute(
      "href",
      "/triage",
    );
  });

  it("test_jobs_failure_is_retryable_without_losing_the_page", async () => {
    let attempts = 0;
    installFetch({
      jobs: () => {
        attempts += 1;
        return attempts === 1
          ? Promise.resolve(jsonResponse({ detail: "unavailable" }, 503))
          : Promise.resolve(jsonResponse(emptyPage));
      },
    });
    render(<Home locale="en" />);

    await waitFor(() => expect(screen.getByTestId("briefing-error")).toBeInTheDocument());
    expect(screen.getByTestId("briefing-error")).toHaveTextContent("Jobs could not load");

    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(screen.getByTestId("today-empty")).toBeInTheDocument());
    expect(screen.queryByTestId("briefing-error")).not.toBeInTheDocument();
  });

  it("test_stats_failure_keeps_total_and_marks_scored_unknown", async () => {
    installFetch({
      jobs: () =>
        Promise.resolve(
          jsonResponse({
            items: [job({ score: 55 })],
            total: 4,
            page: 1,
            page_size: 5,
            has_next: false,
          }),
        ),
      stats: () => Promise.resolve(jsonResponse({ detail: "boom" }, 500)),
    });
    render(<Home locale="en" />);

    await waitFor(() => expect(screen.getByTestId("briefing-job")).toBeInTheDocument());
    expect(screen.getByTestId("briefing-counts")).toHaveTextContent("Open4");
    expect(screen.getByTestId("briefing-counts")).toHaveTextContent("Scored—");
  });

  it("test_sample_data_is_marked_synthetic_and_never_fetches_jobs", async () => {
    const fetchMock = installFetch({
      onboarding: () =>
        Promise.resolve(
          jsonResponse(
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
    expect(screen.getByRole("link", { name: /Replace sample data/ })).toHaveAttribute(
      "href",
      "/onboarding",
    );
    expect(fetchMock.mock.calls.some(([input]) => String(input).includes("/api/jobs"))).toBe(false);
  });

  it("test_uninitialized_user_is_redirected_to_localized_onboarding", async () => {
    installFetch({
      onboarding: () =>
        Promise.resolve(
          jsonResponse(onboardingStatus({ initialized: false, needs_onboarding: true })),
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
          ? Promise.resolve(jsonResponse({ detail: "unavailable" }, 503))
          : Promise.resolve(jsonResponse(onboardingStatus()));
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
    expect(
      screen.getByRole("navigation", { name: "Основная навигация" }),
    ).toBeInTheDocument();
    expect(screen.getAllByText("Недоступно в этой сборке").length).toBeGreaterThan(0);
    expect(document.documentElement.dir).toBe("ltr");
    await waitFor(() =>
      expect(screen.getByRole("heading", { level: 2, name: "Сводка решений" })).toBeInTheDocument(),
    );
    await waitFor(() => expect(screen.getByText("Вакансий пока нет")).toBeInTheDocument());
    expect(screen.getByText("Открыто")).toBeInTheDocument();
  });

  it("test_hebrew_home_uses_rtl_and_hebrew_briefing", async () => {
    installFetch({ account: "pending" });
    render(<Home locale="he" />);

    expect(screen.getByRole("heading", { level: 1, name: "היום" })).toBeInTheDocument();
    expect(screen.getByRole("navigation", { name: "ניווט ראשי" })).toBeInTheDocument();
    expect(document.documentElement.dir).toBe("rtl");
    expect(document.documentElement.lang).toBe("he");
    await waitFor(() =>
      expect(screen.getByRole("heading", { level: 2, name: "תקציר החלטות" })).toBeInTheDocument(),
    );
    await waitFor(() => expect(screen.getByText("אין עדיין משרות")).toBeInTheDocument());
    expect(screen.getByText("פתוחות")).toBeInTheDocument();
  });
});
