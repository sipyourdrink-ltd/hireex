import { createElement } from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const routerMock = vi.hoisted(() => ({ push: vi.fn(), replace: vi.fn() }));
vi.mock("next/navigation", () => ({ usePathname: () => "/", useRouter: () => routerMock }));
vi.mock("next/link", () => ({
  default: ({ href, children, ...props }: { href: string; children: React.ReactNode }) => createElement("a", { href, ...props }, children),
}));

import { ExperienceProvider, useExperience } from "@/lib/use-experience";
import Home from "@/components/home";
import SettingsWorkbench from "@/components/settings-workbench";
import Onboarding from "@/components/onboarding";
import { AccountPage } from "@/components/privacy";
import laneCopy from "@/messages/lanes/experience.json";

function jsonResponse(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
}

type ExpOptions = {
  onboarding?: Record<string, unknown> | (() => Response | Promise<Response>);
  jobs?: unknown[];
  jobsResponse?: () => Response | Promise<Response>;
  settings?: () => Response | Promise<Response>;
  settingsPut?: (body: Record<string, unknown>) => Response | Promise<Response>;
};

function onboardingStatus(over: Record<string, unknown> = {}) {
  return {
    initialized: true, ready: true, needs_onboarding: false, sample_data: false, sample_profile: null,
    draft: null, recovery: [], profile: { full_name: "Ada", headline: "Engineer" }, profile_version: 1,
    settings: { sources: { greenhouse: false, lever: false, ashby: false, remoteok: false }, onboarding: { initialized: true, completed_steps: ["profile","sources","ai"], skipped_steps: [], llm_provider: "none", llm_model: null } },
    ...over,
  };
}
function job(over: Record<string, unknown> = {}) {
  return { id: "j1", url: "https://x/j1", attribution: "X", source: "greenhouse", source_job_id: "g1", title: "Staff Engineer", company: "Acme", location: "Remote", work_type: "remote", salary_min: null, salary_max: null, salary_currency: null, salary_period: null, keywords: [], description: "Build.", posted_at: null, collected_at: "2026-12-01T00:00:00Z", first_seen_at: "2026-12-01T00:00:00Z", last_seen_at: "2026-12-01T00:00:00Z", action: "open", archived: false, score: null, raw_score: null, duplicate: null, ...over };
}

function installFetch(opts: ExpOptions = {}) {
  let serverMode = "standard";
  let serverSettings: Record<string, unknown> = {
    sources: { greenhouse: false, lever: false, ashby: false, remoteok: false },
    dedup_threshold: 0.97, followed_companies: [], followed_keywords: [], blocked_companies: [], auto_pipeline: false, experience_mode: "standard",
  };
  const putBodies: Record<string, unknown>[] = [];
  const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? "GET";
    const body = init?.body ? JSON.parse(String(init.body)) : null;
    if (url.endsWith("/api/account")) return Promise.resolve(jsonResponse({ role: "owner", id: "u1", auth_mode: "local", created_at: "2026-12-01T00:00:00Z" }));
    if (url.includes("/api/onboarding/draft")) return typeof opts.onboarding === "function" ? (opts.onboarding() as Promise<Response>) : Promise.resolve(jsonResponse(opts.onboarding ?? onboardingStatus()));
    if (url.endsWith("/api/settings/profile")) return Promise.resolve(jsonResponse({ profile: { full_name: "Ada Lovelace", headline: "Engineer" }, version: 1 }));
    if (url.endsWith("/api/llm/settings")) {
      if (method === "PUT") { const p = body as Record<string, unknown>; putBodies.push(p); return Promise.resolve(jsonResponse({ provider: p.provider ?? "own_key", model: p.model ?? "m", local_base_url: null, num_ctx: 4096, reasoning: p.reasoning ?? "off", api_key_configured: true, updated_at: null })); }
      return Promise.resolve(jsonResponse({ provider: "own_key", model: "m", local_base_url: null, num_ctx: 4096, reasoning: "off", api_key_configured: true, updated_at: null }));
    }
    if (url.endsWith("/api/llm/test")) return Promise.resolve(jsonResponse({ ok: true, provider: "own_key", model: "m", latency_ms: 10, usage: {} }));
    if (url.endsWith("/api/llm/recommend")) return Promise.resolve(jsonResponse({ models: [], recommended_model: null, key: { configured: true, checked: false, status: "not_configured", limit_usd: null, limit_remaining_usd: null, requests_today: 0, requests_per_minute: 0, is_free_tier: null } }));
    if (url.endsWith("/api/settings")) {
      if (method === "PUT") {
        const p = body as Record<string, unknown>;
        putBodies.push(p);
        if (opts.settingsPut) return Promise.resolve(opts.settingsPut(p));
        if (p.experience_mode) serverMode = String(p.experience_mode);
        serverSettings = { ...serverSettings, ...p, experience_mode: serverMode };
        return Promise.resolve(jsonResponse(serverSettings));
      }
      if (opts.settings) return Promise.resolve(opts.settings());
      return Promise.resolve(jsonResponse({ ...serverSettings, experience_mode: serverMode }));
    }
    if (url.endsWith("/api/sources")) return Promise.resolve(jsonResponse([{ id: "greenhouse", label: "Greenhouse", available: true, enabled: false }]));
    // First-run guidance requires a confirmed empty history, not an unavailable response.
    if (url.includes("/api/discovery/runs?")) return Promise.resolve(jsonResponse({ items: [], total: 0, page: 1, page_size: 1 }));
    if (url.includes("/api/jobs/stats")) return Promise.resolve(jsonResponse({ total: (opts.jobs ?? []).length, scored: 0, min_score: null, max_score: null, avg_score: null }));
    if (url.includes("/api/jobs?")) return Promise.resolve(opts.jobsResponse?.() ?? jsonResponse({ items: opts.jobs ?? [], total: (opts.jobs ?? []).length, page: 1, page_size: 20, has_next: false }));
    if (url.endsWith("/api/jobs/score")) return Promise.resolve(jsonResponse({ results: [], errors: [] }));
    if (/\/api\/jobs\/[^/]+$/.test(url)) return Promise.resolve(jsonResponse({ item: job(), previous_id: null, next_id: null, evaluation: null }));
    return Promise.resolve(jsonResponse({ ok: true }));
  });
  vi.stubGlobal("fetch", fetchMock);
  return { fetchMock, putBodies, calls: fetchMock, setServerMode: (m: string) => { serverMode = m; } };
}

function Probe() { const e = useExperience(); return createElement("div", { "data-testid": "probe" }, `${e.mode}|${e.status}`); }
function Switcher() { const e = useExperience(); return createElement("button", { onClick: () => void e.setExperienceMode("guided") }, "go-guided"); }
function wrap(children: React.ReactNode) { return createElement(ExperienceProvider, null, children); }

beforeEach(() => { localStorage.clear(); routerMock.push.mockClear(); routerMock.replace.mockClear(); window.history.replaceState(null, "", "/"); });
afterEach(() => { vi.unstubAllGlobals(); vi.useRealTimers(); });

describe("experience provider persistence", () => {
  it("defaults to standard and never uses localStorage", async () => {
    localStorage.setItem("hireex.experience", "guided");
    const { fetchMock } = installFetch();
    render(wrap(createElement(Probe)));
    await waitFor(() => expect(screen.getByTestId("probe")).toHaveTextContent("standard|ready"));
    expect(fetchMock.mock.calls.some(([u]) => String(u).endsWith("/api/settings"))).toBe(true);
    expect(localStorage.getItem("hireex.experience")).toBe("guided");
  });
  it("preserves server power after reload", async () => {
    const f = installFetch(); f.setServerMode("power");
    const first = render(wrap(createElement(Probe)));
    await waitFor(() => expect(screen.getByTestId("probe")).toHaveTextContent("power|ready"));
    first.unmount();
    render(wrap(createElement(Probe)));
    await waitFor(() => expect(screen.getByTestId("probe")).toHaveTextContent("power|ready"));
  });
  it("writes PUT and survives reload", async () => {
    const { putBodies } = installFetch();
    const first = render(wrap(createElement(Switcher)));
    await userEvent.click(screen.getByText("go-guided"));
    await waitFor(() => expect(putBodies.some((p) => p.experience_mode === "guided")).toBe(true));
    first.unmount();
    render(wrap(createElement(Probe)));
    await waitFor(() => expect(screen.getByTestId("probe")).toHaveTextContent("guided|ready"));
  });
  it("error state does not rewrite server mode", async () => {
    installFetch({ settings: () => jsonResponse({ detail: "down" }, 500) });
    render(wrap(createElement(Probe)));
    await waitFor(() => expect(screen.getByTestId("probe")).toHaveTextContent("standard|error"));
  });
  it("rolls back on failed PUT", async () => {
    const { putBodies } = installFetch({ settingsPut: () => jsonResponse({ detail: "nope" }, 500) });
    function ProbeWithButton() {
      const e = useExperience();
      return createElement("div", null, createElement("button", { onClick: () => void e.setExperienceMode("guided") }, "go-guided"), createElement("span", { "data-testid": "probe" }, `${e.mode}|${e.status}`));
    }
    render(wrap(createElement(ProbeWithButton)));
    await userEvent.click(screen.getByText("go-guided"));
    await waitFor(() => expect(screen.getByTestId("probe")).toHaveTextContent("standard|error"));
    expect(putBodies.some((p) => p.experience_mode === "guided")).toBe(true);
  });
});

describe("settings switch integration", () => {
  it("preferences shows switch and persists immediately", async () => {
    const { putBodies } = installFetch();
    render(wrap(createElement(SettingsWorkbench, { locale: "en" })));
    await userEvent.click(await screen.findByRole("tab", { name: "Preferences" }));
    await screen.findByRole("radiogroup", { name: "Experience" });
    await userEvent.click(screen.getByRole("radio", { name: /Guided/ }));
    await waitFor(() => expect(putBodies.some((p) => p.experience_mode === "guided")).toBe(true));
  });
  it("account page shows switch and reads server mode", async () => {
    installFetch();
    render(wrap(createElement(AccountPage, { locale: "en" })));
    await waitFor(() => expect(screen.getByTestId("account-experience")).toBeInTheDocument());
    expect(screen.getByRole("radiogroup", { name: "Experience" })).toBeInTheDocument();
    expect(screen.getByRole("radio", { name: /Standard/ })).toBeChecked();
  });
});

describe("onboarding default", () => {
  it("newcomer defaults to guided without requiring model", async () => {
    // Note: profile must be null here (newcomer has no profile yet); formFromProfile
    // spreads undefined arrays otherwise. This mirrors page.test.tsx.
    installFetch({ onboarding: onboardingStatus({ initialized: false, needs_onboarding: true, profile: null }) });
    render(wrap(createElement(Onboarding, { locale: "en" })));
    await waitFor(() => expect(screen.getByTestId("onboarding-experience")).toBeInTheDocument());
    expect(screen.getByRole("radio", { name: /Guided/ })).toBeChecked();
  });
  it("existing initialized user is not reset", async () => {
    installFetch({ onboarding: onboardingStatus({ initialized: true }) });
    render(wrap(createElement(Onboarding, { locale: "en" })));
    await waitFor(() => expect(screen.queryByTestId("onboarding-experience")).not.toBeInTheDocument());
  });
});

describe("guided home and shell", () => {
  it("guided home shows collect-match-review and all tools", async () => {
    const f = installFetch({ jobs: [job({ score: 84 })] }); f.setServerMode("guided");
    render(wrap(createElement(Home, { locale: "en" })));
    await waitFor(() => expect(screen.getByTestId("guided-steps")).toBeInTheDocument());
    const steps = screen.getByTestId("guided-steps");
    expect(steps.textContent).toContain(laneCopy.en["experience.step.collect"]);
    expect(steps.textContent).toContain(laneCopy.en["experience.step.match"]);
    expect(steps.textContent).toContain(laneCopy.en["experience.step.review"]);
    expect(steps.textContent).toMatch(/Collect/);
    const tools = screen.getAllByTestId("all-tools");
    expect(tools.length).toBeGreaterThan(0);
    const btn = tools[0].querySelector("button[aria-expanded]");
    expect(btn).toHaveAttribute("aria-expanded", "false");
    await userEvent.click(btn as HTMLElement);
    expect(btn).toHaveAttribute("aria-expanded", "true");
  });
  it("standard keeps full workspace and no guided steps", async () => {
    let resolveJobs!: (response: Response) => void;
    const jobsResponse = new Promise<Response>((resolve) => { resolveJobs = resolve; });
    installFetch({ jobsResponse: () => jobsResponse });
    render(wrap(createElement(Home, { locale: "en" })));
    await waitFor(() => expect(screen.getByTestId("today-queue")).toBeInTheDocument());
    // The workspace mounts before its separate briefing request completes.
    expect(screen.queryByText("Collect your first jobs")).not.toBeInTheDocument();
    resolveJobs(jsonResponse({ items: [], total: 0, page: 1, page_size: 20, has_next: false }));
    expect(await screen.findByText("Collect your first jobs")).toBeInTheDocument();
    expect(screen.queryByTestId("guided-steps")).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Collect jobs" })).toHaveAttribute("href", "/ingest");
  });
  it("power shows diagnostics entry points", async () => {
    const f = installFetch(); f.setServerMode("power");
    render(wrap(createElement(Home, { locale: "en" })));
    await waitFor(() => expect(screen.getAllByTestId("power-tools").length).toBeGreaterThan(0));
  });
  it("en/ru/he guided copy is present", async () => {
    for (const [locale, key] of [["en","experience.step.collect"],["ru","experience.step.collect"],["he","experience.step.collect"]] as const) {
      const catalog = laneCopy[locale] as Record<string, string>;
      expect(catalog[key]).toBeTruthy();
    }
    const f = installFetch(); f.setServerMode("guided");
    render(wrap(createElement(Home, { locale: "ru" })));
    await waitFor(() => expect(screen.getByTestId("guided-steps")).toHaveTextContent(laneCopy.ru["experience.step.collect"]));
  });
});
