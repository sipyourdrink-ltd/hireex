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
import { conflictingRegion, employerRegion } from "./fixtures/review-jobs";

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

// The real GET /onboarding/draft omits the committed profile even when one
// exists. Model GET /settings/profile independently instead of marking the
// onboarding status itself as a scoring-ready profile.
const emptyProfile = {
  full_name: null, headline: null, seniority: null, summary: null,
  role_titles: [], locations: [], work_modes: [], skills: [], dealbreakers: [],
  salary: null, equity: null,
};
const savedProfile = { ...emptyProfile, headline: "Synthetic engineer", role_titles: ["Engineer"] };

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

function evaluation(overrides: Record<string, unknown> = {}) {
  return {
    posting_id: "job-1",
    score: 84,
    raw_score: 0.84,
    model_fit: 0.9,
    freshness: 0.95,
    criteria: [{ name: "Platform ownership", met: true, note: "Owns the platform." }],
    evidence: [{ source: "posting", quote: "Build the platform." }],
    missing_requirements: [],
    reasoning: "Strong fit.",
    tailoring: "Highlight platform work.",
    model: "deepseek-chat",
    provider: "openai",
    profile_version: 1,
    updated_at: "2026-12-01T00:00:00Z",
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

function scoreResult(id: string, overrides: Record<string, unknown> = {}) {
  return {
    posting_id: id,
    score: 84,
    raw_score: 0.84,
    model_fit: 0.9,
    freshness: 0.95,
    criteria: [{ name: "Platform ownership", met: true, note: "Owns the platform." }],
    evidence: [{ source: "posting", quote: "Build the platform." }],
    missing_requirements: [],
    reasoning: "Strong fit.",
    tailoring: "Highlight platform work.",
    model: "deepseek-chat",
    provider: "openai",
    profile_version: 1,
    updated_at: "2026-12-01T00:00:00Z",
    usage: {
      prompt_tokens: 10,
      completion_tokens: 20,
      total_tokens: 30,
      cost_usd: "0.001",
      measured: true,
    },
    cost_usd: "0.001",
    created_at: "2026-12-01T00:00:00Z",
    ...overrides,
  };
}

type FetchOptions = {
  account?: AccountFixture;
  onboarding?: () => Response | Promise<Response>;
  profile?: () => Response | Promise<Response>;
  history?: () => Response | Promise<Response>;
  jobs?: (call: number, input: RequestInfo | URL) => Response | Promise<Response>;
  stats?: () => Response | Promise<Response>;
  details?: (id: string) => Response | Promise<Response>;
  score?: (id: string) => Response | Promise<Response>;
  bulkScore?: (body: unknown, signal?: AbortSignal | null) => Response | Promise<Response>;
};

function installFetch(options: FetchOptions = {}) {
  const fixture = options.account ?? "owner";
  const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (url.endsWith("/api/demo/status")) return Promise.resolve(jsonResponse({}, 404));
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
    if (url.endsWith("/api/settings/profile")) {
      return options.profile ? options.profile() : Promise.resolve(jsonResponse({ version: 1, profile: savedProfile }));
    }
    if (url.includes("/api/jobs/stats")) {
      return options.stats
        ? options.stats()
        : Promise.resolve(jsonResponse({ total: 0, scored: 0, min_score: null, max_score: null, avg_score: null }));
    }
    if (url.endsWith("/api/jobs/score") && init?.method === "POST") {
      return options.bulkScore
        ? options.bulkScore(init.body ? JSON.parse(String(init.body)) : null, init.signal)
        : Promise.resolve(jsonResponse({ results: [], errors: [] }));
    }
    if (url.includes("/api/discovery/runs?")) {
      return options.history ? options.history() : Promise.resolve(jsonResponse({ items: [], total: 0, page: 1, page_size: 1 }));
    }
    if (url.includes("/api/jobs?")) {
      const call = fetchMock.mock.calls.filter(
        ([candidate]) => String(candidate).includes("/api/jobs?"),
      ).length;
      return options.jobs ? options.jobs(call, input) : Promise.resolve(jsonResponse(emptyPage));
    }
    if (/\/api\/jobs\/[^/]+\/evidence$/.test(url)) {
      return Promise.resolve(jsonResponse({ profile_version: 1, requirements: [], links: [] }));
    }
    const scoreMatch = url.match(/\/api\/jobs\/([^/?]+)\/score$/);
    if (scoreMatch && init?.method === "POST") {
      return options.score
        ? options.score(scoreMatch[1])
        : Promise.resolve(jsonResponse({ detail: "unavailable" }, 503));
    }
    const detailMatch = url.match(/\/api\/jobs\/([^/?]+)$/);
    if (detailMatch) {
      return options.details
        ? options.details(detailMatch[1])
        : Promise.resolve(
            jsonResponse({
              item: job({ id: detailMatch[1] }),
              previous_id: null,
              next_id: null,
              evaluation: null,
            }),
          );
    }
    return new Promise<Response>(() => undefined);
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

function bulkCalls(fetchMock: ReturnType<typeof vi.fn>) {
  return fetchMock.mock.calls.filter(
    ([input, init]) => String(input).endsWith("/api/jobs/score") && init?.method === "POST",
  );
}

function listCalls(fetchMock: ReturnType<typeof vi.fn>) {
  return fetchMock.mock.calls.filter(([input]) => String(input).includes("/api/jobs?")).length;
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
      expect(screen.getByRole("heading", { level: 2, name: "Your next step" })).toBeInTheDocument(),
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

describe("today dashboard", () => {
  const profileJobs = () => jsonResponse({ items: [job()], total: 1, page: 1, page_size: 20, has_next: false });
  const profileStats = () => jsonResponse({ total: 1, scored: 0, applied: 0, in_progress: 0 });

  it.each([0, 7])("offers Add profile with no scoring for empty snapshot version %s", async (version) => {
    const fetchMock = installFetch({ profile: () => jsonResponse({ version, profile: emptyProfile }), jobs: profileJobs, stats: profileStats });
    render(<Home locale="en" />);
    expect(await screen.findByRole("link", { name: "Add profile" })).toHaveAttribute("href", "/onboarding");
    expect(screen.queryByRole("button", { name: /Score up to 20 (more )?jobs/ })).not.toBeInTheDocument();
    expect(screen.queryByTestId("match-card")).not.toBeInTheDocument();
    expect(bulkCalls(fetchMock)).toHaveLength(0);
  });

  it.each(["ru", "he"] as const)("localizes missing profile CTA for %s", async (locale) => {
    const fetchMock = installFetch({ profile: () => jsonResponse({ version: 0, profile: emptyProfile }), jobs: profileJobs, stats: profileStats });
    render(<Home locale={locale} />);
    const name = locale === "ru" ? "Добавить профиль" : "הוספת פרופיל";
    expect(await screen.findByRole("link", { name })).toHaveAttribute("href", `/${locale}/onboarding`);
    expect(bulkCalls(fetchMock)).toHaveLength(0);
  });

  it("does not mistake loading or failed profile readiness for absence or readiness", async () => {
    let release!: (response: Response) => void;
    const pending = new Promise<Response>((resolve) => { release = resolve; });
    let checking = true;
    const fetchMock = installFetch({ profile: () => checking ? pending.then((reply) => reply.clone()) : jsonResponse({ version: 1, profile: savedProfile }), jobs: profileJobs, stats: profileStats });
    render(<Home locale="en" />);
    expect(await screen.findByText("Checking your profile…")).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Add profile" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Score up to 20 (more )?jobs/ })).not.toBeInTheDocument();
    release(jsonResponse({ detail: "unavailable" }, 503));
    expect(await screen.findByText("Profile could not be checked")).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Add profile" })).not.toBeInTheDocument();
    checking = false;
    await userEvent.click(screen.getByRole("button", { name: "Retry profile check" }));
    expect(await screen.findByRole("button", { name: /Score up to 20 (more )?jobs/ })).toBeEnabled();
    expect(bulkCalls(fetchMock)).toHaveLength(0);
  });

  it("fails closed on an unrecognised profile response", async () => {
    const fetchMock = installFetch({ profile: () => jsonResponse({ version: 2, profile: {} }), jobs: profileJobs, stats: profileStats });
    render(<Home locale="en" />);
    expect(await screen.findByText("Profile could not be checked")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Score up to 20 (more )?jobs/ })).not.toBeInTheDocument();
    expect(bulkCalls(fetchMock)).toHaveLength(0);
  });

  it("rechecks the committed profile before dispatch and never scores a newly cleared profile", async () => {
    let present = true;
    let reads = 0;
    const fetchMock = installFetch({ profile: () => { reads += 1; return present ? jsonResponse({ version: 1, profile: savedProfile }) : jsonResponse({ version: 0, profile: emptyProfile }); }, jobs: profileJobs, stats: profileStats });
    render(<Home locale="en" />);
    const match = await screen.findByRole("button", { name: /Score up to 20 (more )?jobs/ });
    present = false;
    await userEvent.click(match);
    const action = await screen.findByRole("link", { name: "Add profile" });
    expect(action).toBeInTheDocument();
    await waitFor(() => expect(action).toHaveFocus());
    expect(reads).toBeGreaterThanOrEqual(3);
    expect(bulkCalls(fetchMock)).toHaveLength(0);
  });

  it("test_empty_pipeline_offers_collection_and_marks_unreported_counts_unknown", async () => {
    installFetch();
    render(<Home locale="en" />);

    await waitFor(() => expect(screen.getByTestId("today-queue")).toBeInTheDocument());
    await waitFor(() =>
      expect(screen.getByTestId("next-step")).toHaveTextContent("Collect your first jobs"),
    );
    expect(screen.getByRole("link", { name: /Collect jobs/ })).toHaveAttribute("href", "/ingest");
    expect(screen.getByTestId("progress-strip")).toHaveTextContent(
      "Collected0Matched0Applied—In progress—",
    );
    expect(screen.queryAllByTestId("match-card")).toHaveLength(0);
    expect(screen.queryByTestId("sample-job")).not.toBeInTheDocument();
  });

  it.each([
    ["HTTP error", () => jsonResponse({}, 503)],
    ["network error", () => Promise.reject(new TypeError("offline"))],
    ["invalid JSON", () => new Response("{")],
    ["missing history", () => jsonResponse({})],
    ["inconsistent count", () => jsonResponse({ items: [], total: 1, page: 1, page_size: 1 })],
    ["missing run ID", () => jsonResponse({ items: [{ id: " " }], total: 1, page: 1, page_size: 1 })],
  ] as const)("keeps saved scores out of Today when run history has a %s", async (_, history) => {
    const oldJob = job({ title: "Previously saved role", score: 97 });
    installFetch({
      history,
      jobs: () => jsonResponse({ ...emptyPage, items: [oldJob], total: 1 }),
      stats: () => jsonResponse({ total: 1, scored: 1 }),
    });
    render(<Home locale="en" />);
    expect(await screen.findByTestId("today-action")).toHaveTextContent("Search history is unavailable");
    expect(screen.getByRole("link", { name: "Check the search" })).toHaveAttribute("href", "/discovery");
    expect(screen.queryByText(oldJob.title)).not.toBeInTheDocument();
    expect(screen.queryByRole("img", { name: /^Score 97 / })).not.toBeInTheDocument();
  });

  it.each([
    ["two sources disagree", conflictingRegion, "Where must the employee be based?"],
    ["one employer limits the region", employerRegion, "Does the employer’s hiring region include where you will work?"],
  ] as const)("shows the current location question on Today when %s", async (_, card, question) => {
    const item = job({ score: 97, location: "Remote worldwide" });
    installFetch({
      history: () => jsonResponse({ items: [{ id: "latest" }], total: 1, page: 1, page_size: 1 }),
      jobs: (_, input) => jsonResponse({
        ...emptyPage, items: [item], total: 1,
        ...(String(input).includes("run_id=latest")
          ? { scope: "run", run: { id: "latest", status: "completed", state: "ok", observed_count: 1 } }
          : {}),
      }),
      details: () => jsonResponse({
        item, evaluation: evaluation({ score: 97 }), public_check: card, previous_id: null, next_id: null,
      }),
    });
    render(<Home locale="en" />);
    const action = await screen.findByTestId("today-action");
    expect(action).toHaveTextContent(question);
    expect(action).toHaveTextContent("US only");
  });

  it("keeps a known run selected when the jobs endpoint returns unscoped saved scores", async () => {
    const oldJob = job({ title: "Previously saved role", score: 97 });
    installFetch({
      history: () => jsonResponse({ items: [{ id: "latest" }], total: 1, page: 1, page_size: 1 }),
      jobs: () => jsonResponse({ ...emptyPage, items: [oldJob], total: 1 }),
      stats: () => jsonResponse({ total: 1, scored: 1 }),
    });
    render(<Home locale="en" />);
    expect(await screen.findByTestId("today-action")).toHaveTextContent("Results for this run are unavailable");
    expect(screen.getByRole("link", { name: "Check the search" })).toHaveAttribute("href", "/discovery?run_id=latest");
    expect(screen.queryByText(oldJob.title)).not.toBeInTheDocument();
  });

  it.each([false, true])("excludes expired scored roles from Today with run history = %s", async (withRun) => {
    const expired = job({ id: "expired", title: "Expired role", source: "jobicy", score: 99, closed: true });
    const current = job({ id: "current", title: "Current role", score: 95, closed: false });
    const fetchMock = installFetch({
      history: () => jsonResponse({ items: withRun ? [{ id: "latest" }] : [], total: withRun ? 1 : 0, page: 1, page_size: 1 }),
      jobs: (_, input) => jsonResponse({
        ...emptyPage, items: [expired, current], total: 1,
        ...(String(input).includes("run_id=latest")
          ? { scope: "run", run: { id: "latest", status: "completed", state: "ok", observed_count: 2 } }
          : {}),
      }),
      stats: () => jsonResponse({ total: 1, scored: 1 }),
      details: () => jsonResponse({ item: current, previous_id: null, next_id: null }),
    });
    render(<Home locale="en" />);
    expect(await screen.findByTestId(withRun ? "today-action" : "match-card")).toHaveTextContent("Current role");
    expect(screen.queryByText("Expired role")).toBeNull();
    const reads = fetchMock.mock.calls.map(([input]) => new URL(String(input), "http://localhost"))
      .filter(({ pathname }) => ["/api/jobs", "/api/jobs/stats"].includes(pathname));
    expect(reads.some(({ pathname }) => pathname.endsWith("/stats"))).toBe(true);
    expect(reads.some(({ searchParams }) => searchParams.has("run_id"))).toBe(withRun);
    for (const { searchParams } of reads) {
      expect(searchParams.get("closed")).toBe("false");
    }
  });

  it("test_live_jobs_render_three_match_cards_with_tone_and_reason", async () => {
    const jobs = [
      job({ id: "a", title: "Staff Engineer", score: 84.4 }),
      job({ id: "b", title: "Mid Engineer", score: 72, company: "Beta" }),
      job({ id: "c", title: "Unscored Role", score: null, company: "Gamma" }),
      job({ id: "d", title: "Fourth Role", score: 40, company: "Delta" }),
    ];
    installFetch({
      jobs: () =>
        Promise.resolve(
          jsonResponse({ items: jobs, total: 12, page: 1, page_size: 5, has_next: true }),
        ),
      stats: () => Promise.resolve(jsonResponse({ total: 12, scored: 7, applied: 3, in_progress: 2 })),
      details: (id) => Promise.resolve(
        jsonResponse({
          item: job({ id }),
          previous_id: null,
          next_id: null,
          evaluation: evaluation({ posting_id: id }),
        }),
      ),
    });
    render(<Home locale="en" />);

    await waitFor(() => expect(screen.getAllByTestId("match-card")).toHaveLength(3));
    expect(screen.getByText("Staff Engineer")).toBeInTheDocument();
    expect(screen.getByRole("img", { name: "Score 84 out of 100, tier next" })).toBeInTheDocument();
    expect(screen.getByRole("img", { name: "Score 72 out of 100, tier next" })).toBeInTheDocument();
    expect(screen.getByText("Not scored")).toBeInTheDocument();
    expect(screen.queryByText("Fourth Role")).not.toBeInTheDocument();
    expect(screen.getByRole("img", { name: /^Score 84 / }).parentElement).toHaveAttribute(
      "data-tier",
      "next",
    );
    expect(screen.getByRole("img", { name: /^Score 72 / }).parentElement).toHaveAttribute(
      "data-tier",
      "next",
    );
    expect(screen.getByRole("link", { name: "See match details · 84% · Staff Engineer" }))
      .toHaveAttribute("href", "/jobs?job=a&detail=match");
    expect(screen.getByText("Not scored").closest("a")).toBeNull();
    expect(screen.getByRole("link", { name: "Staff Engineer" })).toHaveAttribute(
      "href",
      "/jobs?job=a",
    );
    await waitFor(() => expect(screen.getAllByTestId("match-reason").length).toBeGreaterThan(0));
    expect(screen.getAllByText("Platform ownership").length).toBe(2);
    for (const [id, title] of [["a", "Staff Engineer"], ["b", "Mid Engineer"], ["c", "Unscored Role"]] as const) {
      const card = screen.getByRole("link", { name: title }).closest('[data-testid="match-card"]');
      expect(card).not.toBeNull();
      const reviewLinks = card ? Array.from(card.querySelectorAll("a")).filter((a) => a.textContent?.includes("Review")) : [];
      expect(reviewLinks).toHaveLength(1);
      const primary = reviewLinks[0];
      expect(primary).toHaveAttribute("href", `/jobs?job=${id}`);
    }
    expect(screen.getByTestId("progress-strip")).toHaveTextContent(
      "Collected12Matched7Applied3In progress2",
    );
    expect(screen.getByTestId("next-step")).toHaveTextContent("7 of 12 jobs scored");
  });

  it("does not celebrate low scores and distinguishes zero from a missing score", async () => {
    const items = [0, 34, 49.4].map((score, id) => job({ id: String(id), title: `Sample ${id}`, score }));
    installFetch({
      jobs: () => jsonResponse({ ...emptyPage, items, total: 99 }),
      stats: () => jsonResponse({ total: 99, scored: 6 }),
    });
    render(<Home locale="ru" />);
    const next = await screen.findByText("Оценено 6 из 99 вакансий");
    expect(next).toBeInTheDocument();
    expect(screen.getByText("Среди показанных вакансий сильных совпадений нет.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Оценить ещё до 20 вакансий" })).toBeEnabled();
    expect(screen.getByRole("link", { name: "Посмотреть оценки" })).toHaveAttribute("href", "/ru/triage");
    expect(screen.getByRole("link", { name: /0% · Sample 0/ })).toHaveAttribute("href", "/ru/jobs?job=0&detail=match");
  });

  it("promotes a strong match once with its recorded criterion and a link to the score", async () => {
    const item = job({ id: "job-1", score: 84.5, title: "Synthetic engineer" });
    installFetch({
      jobs: () => jsonResponse({ ...emptyPage, items: [item], total: 1 }),
      stats: () => jsonResponse({ total: 1, scored: 1 }),
      details: () => jsonResponse({ item, previous_id: null, next_id: null, evaluation: evaluation({ score: 84.5 }) }),
    });
    render(<Home locale="en" />);
    expect(await screen.findByTestId("match-reason")).toHaveTextContent("Owns the platform.");
    expect(screen.getByTestId("match-reason")).toHaveTextContent("AI-generated");
    const next = screen.getByTestId("next-step");
    expect(next).toHaveTextContent("Synthetic engineer");
    expect(screen.getAllByTestId("match-card")).toHaveLength(1);
    expect(screen.getByRole("link", { name: /85% · Synthetic/ })).toHaveAttribute("href", "/jobs?job=job-1&detail=match");
  });

  it("test_partial_scores_keep_match_available_with_remaining_count", async () => {
    installFetch({
      jobs: () =>
        Promise.resolve(
          jsonResponse({
            items: [
              job({ id: "scored", title: "Scored Engineer", score: 84 }),
              job({ id: "unscored-1", title: "First Unscored", score: null }),
              job({ id: "unscored-2", title: "Second Unscored", score: null }),
            ],
            total: 104,
            page: 1,
            page_size: 20,
            has_next: true,
          }),
        ),
      stats: () => Promise.resolve(jsonResponse({ total: 104, scored: 1 })),
      details: (id) =>
        Promise.resolve(
          jsonResponse({
            item: job({ id }),
            previous_id: null,
            next_id: null,
            evaluation: evaluation({ posting_id: id }),
          }),
        ),
    });
    render(<Home locale="en" />);

    await waitFor(() =>
      expect(screen.getByRole("button", { name: /Score up to 20 (more )?jobs/ })).toBeInTheDocument(),
    );
    expect(screen.getByTestId("next-step")).toHaveTextContent("1 of 104 jobs scored");
    expect(screen.queryByRole("link", { name: /Review your best match/ })).not.toBeInTheDocument();
  });

  it("test_matching_uses_one_bulk_request_and_refreshes_server_data", async () => {
    let bulkCompleted = false;
    const fetchMock = installFetch({
      jobs: () =>
        Promise.resolve(
          jsonResponse({
            items: bulkCompleted
              ? [
                  job({ id: "refreshed", title: "Refreshed Server Title", score: 77 }),
                  job({ id: "a", title: "Staff Engineer", score: 84 }),
                  job({ id: "b", title: "Second Engineer", score: 84 }),
                ]
              : [
                  job({ id: "expired", title: "Expired job", closed: true }),
                  job({ id: "a", title: "Staff Engineer", score: null }),
                  job({ id: "b", title: "Second Engineer", score: null }),
                ],
            total: 3,
            page: 1,
            page_size: 20,
            has_next: false,
          }),
        ),
      stats: () => Promise.resolve(jsonResponse({ total: 2, scored: 0 })),
      bulkScore: () => {
        bulkCompleted = true;
        return Promise.resolve(
          jsonResponse({
            results: [scoreResult("a"), scoreResult("b")],
            errors: [],
          }),
        );
      },
    });
    render(<Home locale="en" />);

    await waitFor(() =>
      expect(screen.getByRole("button", { name: /Score up to 20 (more )?jobs/ })).toBeInTheDocument(),
    );
    const callsBeforeClick = listCalls(fetchMock);

    await userEvent.click(screen.getByRole("button", { name: /Score up to 20 (more )?jobs/ }));

    await waitFor(() => expect(bulkCalls(fetchMock)).toHaveLength(1));
    const bulkIndex = fetchMock.mock.calls.findIndex(
      ([input, init]) => String(input).endsWith("/api/jobs/score") && init?.method === "POST",
    );
    expect(bulkIndex).toBeGreaterThanOrEqual(callsBeforeClick + 1);
    const bulkBody = JSON.parse(String(bulkCalls(fetchMock)[0][1].body));
    expect(bulkBody).toEqual({ kind: "ids", ids: ["a", "b"] });
    const batchRead = fetchMock.mock.calls.find(([input]) => String(input).includes("sort=recent"));
    expect(String(batchRead?.[0])).toContain("closed=false");
    expect(bulkCalls(fetchMock)).toHaveLength(1);
    await waitFor(() => expect(screen.getByText("Refreshed Server Title")).toBeInTheDocument());
    expect(listCalls(fetchMock)).toBeGreaterThan(callsBeforeClick + 1);
    expect(screen.queryByText("Matching…")).not.toBeInTheDocument();
  });

  it("test_server_refresh_does_not_regress_bulk_confirmed_scores", async () => {
    let bulkCompleted = false;
    let refreshCalls = 0;
    installFetch({
      jobs: () => {
        if (bulkCompleted) {
          refreshCalls += 1;
        }
        return Promise.resolve(
          jsonResponse({
            items: bulkCompleted
              ? [
                  job({ id: "a", title: "Staff Engineer", score: 84 }),
                  job({ id: "b", title: "Second Engineer", score: 84 }),
                ]
              : [
                  job({ id: "a", title: "Staff Engineer", score: null }),
                  job({ id: "b", title: "Second Engineer", score: null }),
                ],
            total: 2,
            page: 1,
            page_size: 20,
            has_next: false,
          }),
        );
      },
      stats: () => Promise.resolve(jsonResponse({ total: 2, scored: 0 })),
      bulkScore: () => {
        bulkCompleted = true;
        return Promise.resolve(
          jsonResponse({
            results: [scoreResult("a"), scoreResult("b")],
            errors: [],
          }),
        );
      },
    });
    render(<Home locale="en" />);

    await waitFor(() =>
      expect(screen.getByRole("button", { name: /Score up to 20 (more )?jobs/ })).toBeInTheDocument(),
    );
    await userEvent.click(screen.getByRole("button", { name: /Score up to 20 (more )?jobs/ }));

    await waitFor(() => expect(refreshCalls).toBeGreaterThan(0));
    await waitFor(() =>
      expect(screen.getAllByRole("img", { name: "Score 84 out of 100, tier next" })).toHaveLength(2),
    );
    expect(screen.queryByText("New")).not.toBeInTheDocument();
  });

  it("test_failed_refresh_after_bulk_surfaces_retry_without_losing_confirmed_scores", async () => {
    let bulkCompleted = false;
    let refreshAttempts = 0;
    installFetch({
      jobs: (call) => {
        if (bulkCompleted && call > 2) {
          refreshAttempts += 1;
          if (refreshAttempts === 1) {
            return Promise.resolve(jsonResponse({ detail: "refresh unavailable" }, 503));
          }
        }
        return Promise.resolve(
          jsonResponse({
            items: [
              job({ id: "a", title: "Staff Engineer", score: bulkCompleted ? 84 : null }),
              job({ id: "b", title: "Second Engineer", score: bulkCompleted ? 84 : null }),
            ],
            total: 2,
            page: 1,
            page_size: 20,
            has_next: false,
          }),
        );
      },
      stats: () => Promise.resolve(jsonResponse({ total: 2, scored: 0 })),
      bulkScore: () => {
        bulkCompleted = true;
        return Promise.resolve(
          jsonResponse({
            results: [scoreResult("a"), scoreResult("b")],
            errors: [],
          }),
        );
      },
    });
    render(<Home locale="en" />);

    await waitFor(() =>
      expect(screen.getByRole("button", { name: /Score up to 20 (more )?jobs/ })).toBeInTheDocument(),
    );
    await userEvent.click(screen.getByRole("button", { name: /Score up to 20 (more )?jobs/ }));

    await waitFor(() =>
      expect(screen.getByText("Server scoring finished, but Today could not refresh.")).toBeInTheDocument(),
    );
    expect(screen.getByRole("button", { name: /Retry refresh/ })).toBeInTheDocument();
    expect(screen.getAllByRole("img", { name: "Score 84 out of 100, tier next" })).toHaveLength(2);
    expect(screen.getByText("2 of 2 postings matched")).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: /Retry refresh/ }));

    await waitFor(() =>
      expect(
        screen.queryByText("Server scoring finished, but Today could not refresh."),
      ).not.toBeInTheDocument(),
    );
    expect(screen.getByText("2 of 2 postings matched")).toBeInTheDocument();
  });

  it("test_exhausted_discovery_window_is_reported_instead_of_a_false_idle", async () => {
    const scoredItems = Array.from({ length: 600 }, (_, index) =>
      job({ id: `scored-${index}`, title: `Scored ${index}`, score: 50, action: "open" }),
    );
    installFetch({
      jobs: (_call, input) => {
        const url = String(input);
        if (url.endsWith("/api/demo/status")) return Promise.resolve(jsonResponse({}, 404));
        if (url.includes("sort=recent")) {
          return Promise.resolve(
            jsonResponse({
              items: scoredItems,
              total: 600,
              page: 1,
              page_size: 100,
              has_next: true,
            }),
          );
        }
        return Promise.resolve(
          jsonResponse({
            items: scoredItems.slice(0, 20),
            total: 600,
            page: 1,
            page_size: 20,
            has_next: true,
          }),
        );
      },
      stats: () => Promise.resolve(jsonResponse({ total: 600, scored: 100 })),
      bulkScore: () => Promise.resolve(jsonResponse({ results: [], errors: [] })),
    });
    render(<Home locale="en" />);

    const button = await screen.findByRole("button", { name: /Score up to 20 (more )?jobs/ });
    await userEvent.click(button);

    await waitFor(() =>
      expect(screen.getByText(/could not find the next batch in the scanned window/i)).toBeInTheDocument(),
    );
    expect(screen.getByRole("button", { name: /Retry refresh/ })).toBeInTheDocument();
    expect(screen.getByTestId("next-step")).toHaveTextContent("100 of 600 jobs scored");
  });

  it("test_stats_unavailable_uses_the_bulk_batch_count", async () => {
    installFetch({
      jobs: () =>
        Promise.resolve(
          jsonResponse({
            items: [job({ score: 55 })],
            total: 4,
            page: 1,
            page_size: 20,
            has_next: false,
          }),
        ),
      stats: () => Promise.resolve(jsonResponse({ detail: "boom" }, 500)),
    });
    render(<Home locale="en" />);

    await waitFor(() => expect(screen.getByTestId("match-card")).toBeInTheDocument());
    expect(screen.getByTestId("next-step")).toHaveTextContent("Score up to 20 jobs");
  });

  it("test_partial_bulk_failure_is_itemized_and_retry_re_sends_only_failed_ids", async () => {
    let bulkAttempts = 0;
    const fetchMock = installFetch({
      jobs: () =>
        Promise.resolve(
          jsonResponse({
            items: [
              job({ id: "successful", title: "Successful Role", score: null }),
              job({ id: "failed", title: "Failed Role", score: null }),
            ],
            total: 2,
            page: 1,
            page_size: 20,
            has_next: false,
          }),
        ),
      stats: () => Promise.resolve(jsonResponse({ total: 2, scored: 0 })),
      bulkScore: () => {
        bulkAttempts += 1;
        return Promise.resolve(
          jsonResponse(
            bulkAttempts === 1
              ? {
                  results: [scoreResult("successful")],
                  errors: [{ posting_id: "failed", status: 503, detail: "Provider unavailable" }],
                }
              : { results: [scoreResult("failed")], errors: [] },
          ),
        );
      },
    });
    render(<Home locale="en" />);

    await waitFor(() =>
      expect(screen.getByRole("button", { name: /Score up to 20 (more )?jobs/ })).toBeInTheDocument(),
    );
    await userEvent.click(screen.getByRole("button", { name: /Score up to 20 (more )?jobs/ }));

    await waitFor(() =>
      expect(screen.getByText("Failed Role — Provider unavailable")).toBeInTheDocument(),
    );
    expect(screen.getByText("1 of 2 postings matched")).toBeInTheDocument();
    expect(bulkCalls(fetchMock)).toHaveLength(1);

    await userEvent.click(screen.getByRole("button", { name: /Retry failed postings/ }));

    await waitFor(() => expect(bulkCalls(fetchMock)).toHaveLength(2));
    expect(JSON.parse(String(bulkCalls(fetchMock)[1][1].body))).toEqual({
      kind: "ids",
      ids: ["failed"],
    });
    await waitFor(() =>
      expect(screen.queryByText("Failed Role — Provider unavailable")).not.toBeInTheDocument(),
    );
  });

  it("test_matching_disables_double_submit_and_ignores_a_stale_response", async () => {
    let releaseStale: ((response: Response) => void) | undefined;
    let bulkAttempts = 0;
    const fetchMock = installFetch({
      jobs: () =>
        Promise.resolve(
          jsonResponse({
            items: [job({ id: "a", title: "Staff Engineer", score: null })],
            total: 1,
            page: 1,
            page_size: 20,
            has_next: false,
          }),
        ),
      stats: () => Promise.resolve(jsonResponse({ total: 1, scored: 0 })),
      bulkScore: () => {
        bulkAttempts += 1;
        if (bulkAttempts === 1) {
          return new Promise<Response>((resolve) => {
            releaseStale = resolve;
          });
        }
        return Promise.resolve(jsonResponse({ results: [scoreResult("a")], errors: [] }));
      },
    });
    const { unmount } = render(<Home locale="en" />);

    const button = await screen.findByRole("button", { name: /Score up to 20 (more )?jobs/ });
    await userEvent.click(button);
    await waitFor(() => expect(bulkCalls(fetchMock)).toHaveLength(1));
    expect(button).toBeDisabled();

    await userEvent.click(button);
    expect(bulkCalls(fetchMock)).toHaveLength(1);

    expect(button).toBeDisabled();
    unmount();
    releaseStale?.(jsonResponse({ results: [scoreResult("a", { score: 91 })], errors: [] }));
    await new Promise<void>((resolve) => setTimeout(resolve, 0));

    render(<Home locale="en" />);
    await waitFor(() =>
      expect(
        screen.getByRole("button", { name: /Score up to 20 (more )?jobs/ }),
      ).not.toBeDisabled(),
    );
    expect(screen.queryByText("1 of 1 postings matched")).not.toBeInTheDocument();
  });

  it("test_bulk_configuration_failure_is_actionable_and_keeps_match_available", async () => {
    installFetch({
      jobs: () =>
        Promise.resolve(
          jsonResponse({
            items: [job({ id: "a", title: "Staff Engineer", score: null })],
            total: 1,
            page: 1,
            page_size: 20,
            has_next: false,
          }),
        ),
      stats: () => Promise.resolve(jsonResponse({ total: 1, scored: 0 })),
      bulkScore: () => Promise.resolve(jsonResponse({ detail: "No model is configured" }, 422)),
    });
    render(<Home locale="en" />);

    const button = await screen.findByRole("button", { name: /Score up to 20 (more )?jobs/ });
    await userEvent.click(button);

    await waitFor(() =>
      expect(screen.getByText("Matching needs setup: No model is configured")).toBeInTheDocument(),
    );
    expect(button).not.toBeDisabled();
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

    await waitFor(() =>
      expect(screen.getByTestId("next-step")).toHaveTextContent("Jobs could not load"),
    );

    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() =>
      expect(screen.getByTestId("next-step")).toHaveTextContent("Collect your first jobs"),
    );
  });

  it("test_stats_failure_keeps_total_and_marks_matched_unknown", async () => {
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

    await waitFor(() => expect(screen.getByTestId("match-card")).toBeInTheDocument());
    expect(screen.getByTestId("progress-strip")).toHaveTextContent("Collected4Matched—");
    expect(screen.getByTestId("next-step")).toHaveTextContent("Score up to 20 jobs");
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
    expect(screen.getByRole("link", { name: /Upload your CV/ })).toHaveAttribute(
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
    expect(screen.queryAllByText("Недоступно в этой сборке")).toHaveLength(0);
    expect(document.documentElement.dir).toBe("ltr");
    await waitFor(() =>
      expect(screen.getByRole("heading", { level: 2, name: "Ваш следующий шаг" })).toBeInTheDocument(),
    );
    await waitFor(() =>
      expect(screen.getByTestId("next-step")).toHaveTextContent("Соберите первые вакансии"),
    );
    expect(screen.getByText("Собрано")).toBeInTheDocument();
  });

  it("test_hebrew_home_uses_rtl_and_hebrew_dashboard", async () => {
    installFetch({ account: "pending" });
    render(<Home locale="he" />);

    expect(screen.getByRole("heading", { level: 1, name: "היום" })).toBeInTheDocument();
    expect(screen.getByRole("navigation", { name: "ניווט ראשי" })).toBeInTheDocument();
    expect(document.documentElement.dir).toBe("rtl");
    expect(document.documentElement.lang).toBe("he");
    await waitFor(() =>
      expect(screen.getByRole("heading", { level: 2, name: "הצעד הבא שלך" })).toBeInTheDocument(),
    );
    await waitFor(() =>
      expect(screen.getByTestId("next-step")).toHaveTextContent("אספו את המשרות הראשונות"),
    );
    expect(screen.getByText("נאספו")).toBeInTheDocument();
  });
});

describe("Today user-initiated profile recovery focus", () => {
  it.each(["ready", "missing", "unavailable"] as const)("restores focus for %s without scoring", async (outcome) => {
    let retry = false;
    const fetchMock = installFetch({
      profile: () => !retry || outcome === "unavailable"
        ? jsonResponse({}, 503)
        : jsonResponse({ version: outcome === "ready" ? 1 : 0, profile: outcome === "ready" ? savedProfile : emptyProfile }),
      jobs: () => jsonResponse({ items: [job()], total: 1, page: 1, page_size: 20, has_next: false }),
      stats: () => jsonResponse({ total: 1, scored: 0 }),
    });
    const user = userEvent.setup();
    render(<Home locale="en" />);
    const check = await screen.findByRole("button", { name: "Retry profile check" });
    check.focus();
    retry = true;
    await user.click(check);
    const action = outcome === "ready"
      ? await screen.findByRole("button", { name: /Score up to 20 (more )?jobs/ })
      : outcome === "missing"
        ? await screen.findByRole("link", { name: "Add profile" })
        : await screen.findByRole("button", { name: "Retry profile check" });
    await waitFor(() => expect(action).toHaveFocus());
    expect(bulkCalls(fetchMock)).toHaveLength(0);
  });

  it("does not steal focus during an initial background profile check", async () => {
    installFetch();
    render(<><button type="button" data-testid="outside-action">Outside</button><Home locale="en" /></>);
    const outside = screen.getByTestId("outside-action");
    outside.focus();
    await screen.findByRole("link", { name: /Collect jobs/ });
    expect(outside).toHaveFocus();
  });
});

describe("Today failed-ID recovery", () => {
  it("keeps the previous failed IDs through an unavailable profile and requires a fresh click", async () => {
    let available = true;
    let posted = 0;
    const fetchMock = installFetch({
      profile: () => available ? jsonResponse({ version: 1, profile: savedProfile }) : jsonResponse({}, 503),
      jobs: () => jsonResponse({ items: [job({ id: "failed" })], total: 1, page: 1, page_size: 20, has_next: false }),
      stats: () => jsonResponse({ total: 1, scored: 0 }),
      bulkScore: () => {
        posted += 1;
        return jsonResponse(posted === 1
          ? { results: [], errors: [{ posting_id: "failed", status: 503, detail: "Synthetic unavailable" }] }
          : { results: [scoreResult("failed")], errors: [] });
      },
    });
    const user = userEvent.setup();
    render(<Home locale="en" />);
    await user.click(await screen.findByRole("button", { name: /Score up to 20 (more )?jobs/ }));
    const retry = await screen.findByRole("button", { name: "Retry failed postings" });
    available = false;
    await user.click(retry);
    const check = await screen.findByRole("button", { name: "Retry profile check" });
    expect(bulkCalls(fetchMock)).toHaveLength(1);
    available = true;
    await user.click(check);
    const restored = await screen.findByRole("button", { name: "Retry failed postings" });
    await waitFor(() => expect(restored).toHaveFocus());
    expect(bulkCalls(fetchMock)).toHaveLength(1);
    await user.click(restored);
    await waitFor(() => expect(bulkCalls(fetchMock)).toHaveLength(2));
    expect(JSON.parse(String(bulkCalls(fetchMock)[1][1].body))).toEqual({ kind: "ids", ids: ["failed"] });
  });
});
