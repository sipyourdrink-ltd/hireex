import { createElement } from "react";

import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const routerMock = vi.hoisted(() => ({ push: vi.fn(), replace: vi.fn() }));

vi.mock("next/navigation", () => ({
  usePathname: () => "/agent",
  useRouter: () => routerMock,
}));
vi.mock("next/link", () => ({
  default: ({ href, children, ...props }: { href: string; children: React.ReactNode }) =>
    createElement("a", { href, ...props }, children),
}));

import AgentDataPage from "@/components/agent-data";

type Company = {
  id: string;
  name: string;
  source: string | null;
  slug: string | null;
  created_at: string;
  updated_at: string;
};

type Signal = {
  id: string;
  channel: string;
  source_url: string;
  source_text: string;
  mentions: string[];
  strength: number;
  resolution: string;
  company_id: string | null;
  company_name: string | null;
  classification: string;
  model: string | null;
  observed_at: string;
  created_at: string;
  consumed_at: string | null;
};

type QueryView = {
  id: string;
  text: string;
  intent: string;
  channel: string;
  filters: Record<string, unknown>;
  priority: number;
  fired_at: string | null;
  yield_count: number;
  cost_decay: number;
  created_at: string;
};

type ProbeView = {
  id: string;
  kind: string;
  input_hash: string;
  output: Record<string, unknown>;
  model: string;
  tokens: number | null;
  duration_ms: number | null;
  created_at: string;
  expires_at: string;
};

type RecordedCall = { url: string; method: string; body: Record<string, unknown> | null };

function jsonResponse(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

const COMPANY_BOARD: Company = {
  id: "aaaaaaaa-1111-1111-1111-111111111111",
  name: "Acme",
  source: "greenhouse",
  slug: "acme",
  created_at: "2026-12-07T09:00:00Z",
  updated_at: "2026-12-07T09:00:00Z",
};

const COMPANY_NAME_ONLY: Company = {
  id: "bbbbbbbb-2222-2222-2222-222222222222",
  name: "Globex",
  source: null,
  slug: null,
  created_at: "2026-12-07T10:00:00Z",
  updated_at: "2026-12-07T10:00:00Z",
};

const SIGNAL_RESOLVED: Signal = {
  id: "cccccccc-3333-3333-3333-333333333333",
  channel: "hn",
  source_url: "https://news.ycombinator.com/item?id=1",
  source_text: "Acme is hiring a staff engineer for its platform team.",
  mentions: ["Acme"],
  strength: 0.82,
  resolution: "resolved",
  company_id: COMPANY_BOARD.id,
  company_name: "Acme",
  classification: "deterministic",
  model: null,
  observed_at: "2026-12-08T07:00:00Z",
  created_at: "2026-12-08T07:00:00Z",
  consumed_at: null,
};

const SIGNAL_AMBIGUOUS: Signal = {
  id: "dddddddd-4444-4444-4444-444444444444",
  channel: "funding_rss",
  source_url: "https://example.com/funding.xml",
  source_text: "Two companies named Globex raised rounds this week.",
  mentions: [],
  strength: 0.41,
  resolution: "ambiguous",
  company_id: null,
  company_name: null,
  classification: "model",
  model: "test-model",
  observed_at: "2026-12-08T06:00:00Z",
  created_at: "2026-12-08T06:00:00Z",
  consumed_at: "2026-12-08T06:30:00Z",
};

const QUERY_WEB: QueryView = {
  id: "eeeeeeee-5555-5555-5555-555555555555",
  text: "site:boards.greenhouse.io startup senior engineer",
  intent: "seed",
  channel: "web_search",
  filters: {},
  priority: 5,
  fired_at: null,
  yield_count: 0,
  cost_decay: 1,
  created_at: "2026-12-08T05:00:00Z",
};

const PROBE_VIEW: ProbeView = {
  id: "ffffffff-6666-6666-6666-666666666666",
  kind: "relevance_gate",
  input_hash: "abc123",
  output: { keep: true, confidence: 0.9 },
  model: "test-model",
  tokens: 120,
  duration_ms: 800,
  created_at: "2026-12-08T04:00:00Z",
  expires_at: "2027-01-07T04:00:00Z",
};

type Options = {
  companies?: Company[];
  signals?: Signal[];
  queries?: QueryView[];
  probes?: ProbeView[];
  signalsFailures?: number;
  collectStatus?: string;
  fireStatus?: string;
  probeStatus?: string;
  huntResults?: Array<{
    id: string;
    run_id: string;
    query_id: string | null;
    posting_id: string;
    source: string;
    url: string;
    created_at: string;
  }>;
  override?: (
    url: string,
    method: string,
    body: Record<string, unknown> | null,
  ) => Response | undefined;
};

function installFetch(options: Options = {}) {
  let companies = (options.companies ?? [COMPANY_BOARD, COMPANY_NAME_ONLY]).slice();
  const signals = (options.signals ?? [SIGNAL_RESOLVED, SIGNAL_AMBIGUOUS]).slice();
  let queries = (options.queries ?? [QUERY_WEB]).slice();
  const probes = (options.probes ?? [PROBE_VIEW]).slice();
  let signalsFailures = options.signalsFailures ?? 0;
  const calls: RecordedCall[] = [];

  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? "GET";
    const body = init?.body
      ? (JSON.parse(String(init.body)) as Record<string, unknown>)
      : null;
    calls.push({ url, method, body: body ?? null });

    if (url.endsWith("/api/account")) {
      return jsonResponse({ role: "owner" });
    }
    if (url.includes("/api/health")) {
      return jsonResponse({ status: "ok" });
    }

    const overridden = options.override?.(url, method, body);
    if (overridden) {
      return overridden;
    }

    if (url.endsWith("/api/agent/companies") && method === "GET") {
      return jsonResponse({ items: companies });
    }
    if (url.endsWith("/api/agent/companies") && method === "POST") {
      const created: Company = {
        id: "99999999-9999-9999-9999-999999999999",
        name: String(body?.name ?? ""),
        source: typeof body?.source === "string" ? body.source : null,
        slug: typeof body?.slug === "string" ? body.slug : null,
        created_at: "2026-12-08T09:00:00Z",
        updated_at: "2026-12-08T09:00:00Z",
      };
      companies = [...companies, created];
      return jsonResponse(created);
    }

    const companyMatch = url.match(/\/api\/agent\/companies\/([^/?]+)$/);
    if (companyMatch && method === "DELETE") {
      companies = companies.filter((entry) => entry.id !== companyMatch[1]);
      return new Response(null, { status: 204 });
    }

    if (url.endsWith("/api/agent/signals/consume") && method === "POST") {
      const ids = Array.isArray(body?.signal_ids) ? (body.signal_ids as string[]) : [];
      return jsonResponse({
        items: ids.map((id) => ({
          signal_id: id,
          consumed_at: "2026-12-08T09:30:00Z",
          already_consumed: false,
        })),
      });
    }

    if (url.endsWith("/api/agent/signals/collect") && method === "POST") {
      const status = options.collectStatus ?? "not_configured";
      return jsonResponse({
        status,
        observed: status === "collected" ? 2 : 0,
        deduplicated: 1,
        requests_made: status === "not_configured" ? 0 : 1,
        failures: [],
        signals: [],
      });
    }

    if (url.includes("/api/agent/signals") && method === "GET") {
      if (signalsFailures > 0) {
        signalsFailures -= 1;
        return jsonResponse({ detail: "signals down" }, 503);
      }
      const query = new URLSearchParams(url.split("?")[1] ?? "");
      const resolution = query.get("resolution");
      const channel = query.get("channel");
      const filtered = signals.filter(
        (entry) =>
          (resolution === null || entry.resolution === resolution) &&
          (channel === null || entry.channel === channel),
      );
      return jsonResponse({
        items: filtered,
        next_cursor: null,
        facets: {
          channels: { hn: 1, funding_rss: 1 },
          resolutions: { resolved: 1, ambiguous: 1 },
          companies: { Acme: 1 },
        },
      });
    }

    if (url.includes("/api/agent/queries") && method === "GET") {
      const query = new URLSearchParams(url.split("?")[1] ?? "");
      const intent = query.get("intent");
      const channel = query.get("channel");
      const filtered = queries.filter(
        (entry) =>
          (intent === null || entry.intent === intent) &&
          (channel === null || entry.channel === channel),
      );
      return jsonResponse({ items: filtered, next_cursor: null, facets: {} });
    }
    if (url.endsWith("/api/agent/queries") && method === "POST") {
      const created: QueryView = {
        id: "12121212-7777-7777-7777-777777777777",
        text: String(body?.text ?? ""),
        intent: String(body?.intent ?? "seed"),
        channel: String(body?.channel ?? "web_search"),
        filters: {},
        priority: Number(body?.priority ?? 0),
        fired_at: null,
        yield_count: 0,
        cost_decay: 1,
        created_at: "2026-12-08T09:00:00Z",
      };
      queries = [created, ...queries];
      return jsonResponse({ items: [created] });
    }

    const fireMatch = url.match(/\/api\/agent\/queries\/([^/?]+)\/fire$/);
    if (fireMatch && method === "POST") {
      const status = options.fireStatus ?? "not_configured";
      const fired = status === "fired" || status === "already_fired";
      const outcome = {
        query_id: fireMatch[1],
        status,
        fired,
        fired_at: fired ? "2026-12-08T09:10:00Z" : null,
        yield_count: fired ? 3 : 0,
        cost_decay: fired ? 1 : 0.5,
        reason:
          status === "not_configured"
            ? "no web-search client is configured"
            : status === "unsupported_channel"
              ? "only a configured web-search channel can fire a query"
              : null,
      };
      queries = queries.map((entry) =>
        entry.id === fireMatch[1]
          ? {
              ...entry,
              fired_at: outcome.fired_at,
              yield_count: outcome.yield_count,
              cost_decay: outcome.cost_decay,
            }
          : entry,
      );
      return jsonResponse(outcome);
    }

    if (url.endsWith("/api/agent/probes/resolve") && method === "POST") {
      const status = options.probeStatus ?? "not_configured";
      return jsonResponse({
        status,
        cached: false,
        probe: status === "answered" ? PROBE_VIEW : null,
        reason: status === "not_configured" ? "no model is configured" : null,
      });
    }

    if (url.includes("/api/agent/probes") && method === "GET") {
      const query = new URLSearchParams(url.split("?")[1] ?? "");
      const kind = query.get("kind");
      const filtered = probes.filter((entry) => kind === null || entry.kind === kind);
      return jsonResponse({ items: filtered, next_cursor: null, facets: {} });
    }

    if (url.endsWith("/api/agent/hunts") && method === "POST") {
      return jsonResponse({
        run_id: "34343434-8888-8888-8888-888888888888",
        status: "queued",
        max_wall_seconds: 3600,
        max_network_calls: 5000,
        max_tokens: 50000,
        tick: {
          max_wall_seconds: 120,
          max_network_calls: 500,
          max_tokens: 5000,
          max_search_calls: 20,
        },
      });
    }

    const huntResultsMatch = url.match(/\/api\/agent\/hunts\/([^/?]+)\/results/);
    if (huntResultsMatch && method === "GET") {
      return jsonResponse({
        items: options.huntResults ?? [],
        next_cursor: null,
        facets: { sources: {} },
      });
    }

    return jsonResponse({ detail: "not mocked" }, 404);
  });

  vi.stubGlobal("fetch", fetchMock);
  return { fetchMock, calls, getCompanies: () => companies };
}

beforeEach(() => {
  localStorage.clear();
  document.documentElement.className = "";
  document.documentElement.lang = "en";
  document.documentElement.setAttribute("dir", "ltr");
  window.history.replaceState(null, "", "/agent");
});

afterEach(() => {
  vi.unstubAllGlobals();
});

async function openTab(user: ReturnType<typeof userEvent.setup>, name: string) {
  await user.click(screen.getByRole("combobox", { name: "Section" }));
  await user.click(await screen.findByRole("option", { name }));
}

describe("agent data", () => {
  it("only requests a board identifier for the selected source", async () => {
    const user = userEvent.setup();
    installFetch();
    render(createElement(AgentDataPage, { locale: "en" }));
    await screen.findByTestId("agent-company-list");
    expect(screen.queryByLabelText("Board slug")).not.toBeInTheDocument();
    await user.click(screen.getByRole("combobox", { name: "Board source" }));
    await user.click(await screen.findByRole("option", { name: "greenhouse" }));
    await user.type(screen.getByLabelText("Board slug"), "acme");
    await user.click(screen.getByRole("combobox", { name: "Board source" }));
    await user.click(await screen.findByRole("option", { name: "lever" }));
    expect(screen.getByLabelText("Board slug")).toHaveValue("");
    expect(screen.getByLabelText("Board slug")).toHaveAccessibleDescription(/jobs.lever.co/);
  });

  it("test_loads_real_watched_companies_with_their_board_state", async () => {
    installFetch();
    render(createElement(AgentDataPage, { locale: "en" }));

    expect(screen.getByRole("heading", { level: 1, name: "Agent data" })).toBeInTheDocument();
    const list = await screen.findByTestId("agent-company-list");
    expect(within(list).getByText("Acme")).toBeInTheDocument();
    expect(within(list).getByText("greenhouse · acme")).toBeInTheDocument();
    expect(within(list).getByText("Globex")).toBeInTheDocument();
    expect(within(list).getByText("Name only")).toBeInTheDocument();
    expect(screen.getByText("Watching 2")).toBeInTheDocument();
  });

  it("test_add_company_sends_only_the_explicit_pair_and_delete_confirms", async () => {
    const user = userEvent.setup();
    const { calls, getCompanies } = installFetch();
    render(createElement(AgentDataPage, { locale: "en" }));

    await screen.findByTestId("agent-company-list");

    await user.type(screen.getByLabelText("Company name"), "Initech");
    await user.click(screen.getByRole("button", { name: "Watch company" }));
    await waitFor(() =>
      expect(calls.some((call) => call.method === "POST" && call.url.endsWith("/api/agent/companies"))).toBe(true),
    );
    const firstPost = calls.find(
      (call) => call.method === "POST" && call.url.endsWith("/api/agent/companies"),
    );
    expect(firstPost?.body).toEqual({ name: "Initech" });
    expect(await screen.findByText("Initech")).toBeInTheDocument();

    await user.type(screen.getByLabelText("Company name"), "Acme Labs");
    await user.click(screen.getByRole("combobox", { name: "Board source" }));
    await user.click(await screen.findByRole("option", { name: "greenhouse" }));
    await user.type(screen.getByLabelText("Board slug"), "!invalid");
    await user.click(screen.getByRole("button", { name: "Watch company" }));
    expect(await screen.findByTestId("agent-companies-form-error")).toHaveTextContent(
      "The slug must start with a letter or digit",
    );
    const posts = calls.filter(
      (call) => call.method === "POST" && call.url.endsWith("/api/agent/companies"),
    );
    expect(posts).toHaveLength(1);

    await user.clear(screen.getByLabelText("Board slug"));
    await user.type(screen.getByLabelText("Board slug"), "acme-labs");
    await user.click(screen.getByRole("button", { name: "Watch company" }));
    await waitFor(() => {
      const latest = calls.filter(
        (call) => call.method === "POST" && call.url.endsWith("/api/agent/companies"),
      );
      expect(latest).toHaveLength(2);
      expect(latest[1].body).toEqual({
        name: "Acme Labs",
        source: "greenhouse",
        slug: "acme-labs",
      });
    });

    await user.click(screen.getByRole("button", { name: "Remove Acme" }));
    const dialog = await screen.findByRole("dialog");
    expect(within(dialog).getByText("Stop watching Acme?")).toBeInTheDocument();
    await user.click(within(dialog).getByRole("button", { name: "Remove" }));
    await waitFor(() =>
      expect(calls.some((call) => call.method === "DELETE" && call.url.includes(COMPANY_BOARD.id))).toBe(true),
    );
    expect(getCompanies().some((entry) => entry.id === COMPANY_BOARD.id)).toBe(false);
  });

  it("test_signals_show_resolution_state_and_consume_posts_the_signal_id", async () => {
    const user = userEvent.setup();
    const { calls } = installFetch();
    render(createElement(AgentDataPage, { locale: "en" }));

    await openTab(user, "Signals");
    const list = await screen.findByTestId("agent-signal-list");
    expect(within(list).getByText("Resolved")).toBeInTheDocument();
    expect(within(list).getByText("Ambiguous")).toBeInTheDocument();
    expect(within(list).getByText("Not linked to a watched company")).toBeInTheDocument();
    expect(within(list).getByText(/Consumed /)).toBeInTheDocument();
    expect(within(list).getAllByText("Acme").length).toBeGreaterThan(0);

    const exportLink = screen.getByTestId("agent-signals-export");
    expect(exportLink).toHaveAttribute("href", "/api/agent/signals/export.csv");

    await user.click(within(list).getByRole("button", { name: "Mark consumed" }));
    await waitFor(() =>
      expect(
        calls.some(
          (call) =>
            call.method === "POST" && call.url.endsWith("/api/agent/signals/consume"),
        ),
      ).toBe(true),
    );
    const consume = calls.find((call) => call.url.endsWith("/api/agent/signals/consume"));
    expect(consume?.body).toEqual({ signal_ids: [SIGNAL_RESOLVED.id] });
    await waitFor(() => expect(within(list).getAllByText(/Consumed /)).toHaveLength(2));

    await user.click(screen.getByRole("combobox", { name: "Resolution" }));
    await user.click(await screen.findByRole("option", { name: "Ambiguous" }));
    await waitFor(() =>
      expect(
        calls.some(
          (call) =>
            call.url.includes("/api/agent/signals?") && call.url.includes("resolution=ambiguous"),
        ),
      ).toBe(true),
    );
  });

  it("test_signals_load_failure_is_explicit_and_retry_recovers", async () => {
    const user = userEvent.setup();
    installFetch({ signalsFailures: 1 });
    render(createElement(AgentDataPage, { locale: "en" }));

    await openTab(user, "Signals");
    const error = await screen.findByTestId("agent-signals-error");
    expect(error).toHaveTextContent("Signals could not be read.");

    await user.click(within(error).getByRole("button", { name: "Retry" }));
    expect(await screen.findByTestId("agent-signal-list")).toBeInTheDocument();
  });

  it("test_collection_reports_a_missing_registry_instead_of_pretending", async () => {
    const user = userEvent.setup();
    const { calls } = installFetch({ collectStatus: "not_configured" });
    render(createElement(AgentDataPage, { locale: "en" }));

    await openTab(user, "Signals");
    await screen.findByTestId("agent-signal-list");

    await user.click(screen.getByRole("button", { name: "Collect" }));
    expect(await screen.findByTestId("agent-collect-missing")).toBeInTheDocument();
    expect(
      calls.some((call) => call.url.endsWith("/api/agent/signals/collect")),
    ).toBe(false);

    await user.type(screen.getByLabelText("Hacker News query"), "acme hiring");
    await user.click(screen.getByRole("button", { name: "Collect" }));
    await waitFor(() =>
      expect(
        calls.some((call) => call.url.endsWith("/api/agent/signals/collect")),
      ).toBe(true),
    );
    const collect = calls.find((call) => call.url.endsWith("/api/agent/signals/collect"));
    expect(collect?.body).toEqual({ channel: "hn", query: "acme hiring" });
    expect(await screen.findByTestId("agent-collect-status")).toHaveTextContent(
      "No signal registry is configured on this server",
    );
  });

  it("test_fire_query_reports_not_configured_and_stores_nothing_fake", async () => {
    const user = userEvent.setup();
    const { calls } = installFetch({ fireStatus: "not_configured" });
    render(createElement(AgentDataPage, { locale: "en" }));

    await openTab(user, "Queries");
    const list = await screen.findByTestId("agent-query-list");
    expect(within(list).getByText("Not fired")).toBeInTheDocument();

    await user.click(within(list).getByRole("button", { name: "Fire" }));
    await waitFor(() =>
      expect(
        calls.some(
          (call) => call.method === "POST" && call.url.endsWith(`/api/agent/queries/${QUERY_WEB.id}/fire`),
        ),
      ).toBe(true),
    );
    expect(await screen.findByTestId("agent-query-outcome")).toHaveTextContent(
      "Not configured: no web-search client is configured",
    );
    expect(within(list).getByText("Not fired")).toBeInTheDocument();
  });

  it("test_query_creation_validates_priority_and_posts_the_real_plan", async () => {
    const user = userEvent.setup();
    const { calls } = installFetch({ queries: [] });
    render(createElement(AgentDataPage, { locale: "en" }));

    await openTab(user, "Queries");
    await screen.findByText("No queries yet");

    await user.type(screen.getByLabelText("Query text"), "startup hiring platform engineer");
    const priority = screen.getByLabelText("Priority");
    await user.clear(priority);
    await user.type(priority, "101");
    await user.click(screen.getByRole("button", { name: "Save query" }));
    expect(await screen.findByTestId("agent-queries-form-error")).toHaveTextContent(
      "Priority must be a whole number from 0 to 100.",
    );
    expect(
      calls.some((call) => call.method === "POST" && call.url.endsWith("/api/agent/queries")),
    ).toBe(false);

    await user.clear(priority);
    await user.type(priority, "7");
    await user.click(screen.getByRole("combobox", { name: "Intent" }));
    await user.click(await screen.findByRole("option", { name: "Expansion probe" }));
    await user.click(screen.getByRole("button", { name: "Save query" }));

    await waitFor(() => {
      const posted = calls.find(
        (call) => call.method === "POST" && call.url.endsWith("/api/agent/queries"),
      );
      expect(posted?.body).toEqual({
        text: "startup hiring platform engineer",
        intent: "expansion_probe",
        channel: "web_search",
        filters: {},
        priority: 7,
      });
    });
    expect(await screen.findByText("startup hiring platform engineer")).toBeInTheDocument();
  });

  it("test_probe_list_and_resolve_show_the_cached_or_missing_model_state", async () => {
    const user = userEvent.setup();
    const { calls } = installFetch({ probeStatus: "not_configured" });
    render(createElement(AgentDataPage, { locale: "en" }));

    await openTab(user, "Probes");
    const list = await screen.findByTestId("agent-probe-list");
    expect(within(list).getByText("Relevance gate")).toBeInTheDocument();
    expect(within(list).getByText(/test-model/)).toBeInTheDocument();

    await user.clear(screen.getByLabelText("Payload (JSON object)"));
    await user.type(screen.getByLabelText("Payload (JSON object)"), "not json");
    await user.click(screen.getByRole("button", { name: "Resolve probe" }));
    expect(await screen.findByTestId("agent-probe-form-error")).toBeInTheDocument();
    expect(
      calls.some((call) => call.url.endsWith("/api/agent/probes/resolve")),
    ).toBe(false);

    const payloadField = screen.getByLabelText("Payload (JSON object)") as HTMLTextAreaElement;
    fireEvent.change(payloadField, { target: { value: '{"title":"x"}' } });
    await user.click(screen.getByRole("button", { name: "Resolve probe" }));

    await waitFor(() =>
      expect(
        calls.some(
          (call) => call.method === "POST" && call.url.endsWith("/api/agent/probes/resolve"),
        ),
      ).toBe(true),
    );
    const resolve = calls.find((call) => call.url.endsWith("/api/agent/probes/resolve"));
    expect(resolve?.body).toEqual({ kind: "classify_signal", payload: { title: "x" } });
    expect(await screen.findByTestId("agent-probe-outcome")).toHaveTextContent(
      "No model is configured on this server, so the probe was not answered.",
    );
  });

  it("test_hunt_starts_a_bounded_run_and_shows_an_honest_empty_result", async () => {
    const user = userEvent.setup();
    const { calls } = installFetch({ huntResults: [] });
    render(createElement(AgentDataPage, { locale: "en" }));

    await openTab(user, "Hunts");
    expect(await screen.findByText("No hunt started")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Start hunt" }));
    const summary = await screen.findByTestId("agent-hunt-summary");
    expect(within(summary).getByText("Queued")).toBeInTheDocument();
    expect(within(summary).getByText(/34343434/)).toBeInTheDocument();
    expect(within(summary).getByText(/3,600 s/)).toBeInTheDocument();

    expect(
      calls.some((call) => call.method === "POST" && call.url.endsWith("/api/agent/hunts")),
    ).toBe(true);
    await waitFor(() =>
      expect(
        calls.some((call) => call.url.includes("/api/agent/hunts/34343434-8888-8888-8888-888888888888/results")),
      ).toBe(true),
    );
    expect(await screen.findByText("No results yet")).toBeInTheDocument();
    expect(screen.getByTestId("agent-hunts-export")).toHaveAttribute(
      "href",
      "/api/agent/hunts/34343434-8888-8888-8888-888888888888/results/export.csv",
    );
  });

  it("test_hunt_results_render_real_postings_linked_to_the_run", async () => {
    const user = userEvent.setup();
    installFetch({
      huntResults: [
        {
          id: "56565656-9999-9999-9999-999999999999",
          run_id: "34343434-8888-8888-8888-888888888888",
          query_id: QUERY_WEB.id,
          posting_id: "78787878-1212-1212-1212-121212121212",
          source: "greenhouse",
          url: "https://boards.greenhouse.io/acme/jobs/1",
          created_at: "2026-12-08T10:00:00Z",
        },
      ],
    });
    render(createElement(AgentDataPage, { locale: "en" }));

    await openTab(user, "Hunts");
    await user.click(await screen.findByRole("button", { name: "Start hunt" }));
    const link = await screen.findByRole("link", {
      name: "Open posting 78787878",
    });
    expect(link).toHaveAttribute("href", "https://boards.greenhouse.io/acme/jobs/1");
    expect(screen.getByRole("link", { name: "Greenhouse" })).toBeInTheDocument();
  });

  it("test_russian_and_hebrew_copy_render_from_the_lane", async () => {
    installFetch();
    const { unmount } = render(createElement(AgentDataPage, { locale: "ru" }));
    expect(screen.getByRole("heading", { level: 1, name: "Данные агента" })).toBeInTheDocument();
    expect(screen.getByRole("combobox", { name: "Раздел" })).toHaveTextContent("Компании");
    await screen.findByText("Наблюдаем: 2");
    unmount();

    installFetch();
    render(createElement(AgentDataPage, { locale: "he" }));
    expect(screen.getByRole("heading", { level: 1, name: "נתוני הסוכן" })).toBeInTheDocument();
    expect(screen.getByRole("combobox", { name: "קטגוריה" })).toHaveTextContent("חברות");
    expect(await screen.findByText("במעקב: 2")).toBeInTheDocument();
  });
});
