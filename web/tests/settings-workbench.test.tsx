import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const routerMock = vi.hoisted(() => ({ push: vi.fn(), replace: vi.fn() }));

vi.mock("next/navigation", () => ({
  usePathname: () => "/settings",
  useRouter: () => routerMock,
}));
vi.mock("next/link", () => ({
  default: ({ href, children, ...props }: { href: string; children: React.ReactNode }) => (
    <a href={href} {...props}>
      {children}
    </a>
  ),
}));

import SettingsWorkbench from "@/components/settings-workbench";

function jsonResponse(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

function llmSettings(overrides: Record<string, unknown> = {}) {
  return {
    provider: "own_key",
    model: "deepseek/deepseek-v4.1-flash-1017",
    local_base_url: null,
    num_ctx: 4096,
    reasoning: "off",
    api_key_configured: true,
    updated_at: "2026-12-01T00:00:00Z",
    ...overrides,
  };
}

function userSettings(overrides: Record<string, unknown> = {}) {
  return {
    sources: { greenhouse: false, lever: false, ashby: false, remoteok: false },
    dedup_threshold: 0.97,
    followed_companies: [],
    followed_keywords: [],
    blocked_companies: [],
    auto_pipeline: false,
    onboarding: {
      initialized: true,
      completed_steps: ["profile", "sources", "ai"],
      skipped_steps: [],
      llm_provider: "own_key",
      llm_model: "deepseek/deepseek-v4.1-flash-1017",
    },
    ...overrides,
  };
}

function sourceList(overrides: Record<string, boolean> = {}) {
  const enabled = { greenhouse: false, lever: false, ashby: false, remoteok: false, ...overrides };
  return [
    { id: "greenhouse", label: "Greenhouse", available: true, enabled: enabled.greenhouse },
    { id: "lever", label: "Lever", available: true, enabled: enabled.lever },
    { id: "ashby", label: "Ashby", available: true, enabled: enabled.ashby },
    { id: "remoteok", label: "RemoteOK", available: true, enabled: enabled.remoteok },
  ];
}

function onboardingStatus() {
  return {
    initialized: true,
    ready: true,
    needs_onboarding: false,
    sample_data: false,
    sample_profile: null,
    draft: null,
    recovery: [],
    profile: { full_name: "Ada Lovelace", headline: "Staff Engineer" },
    profile_version: 3,
    settings: null,
  };
}

type Overrides = {
  llm?: () => Response | Promise<Response>;
  settings?: () => Response | Promise<Response>;
  sources?: () => Response | Promise<Response>;
  onboarding?: () => Response | Promise<Response>;
  test?: () => Response | Promise<Response>;
  airtableCsv?: () => Response | Promise<Response>;
};

function installFetch(overrides: Overrides = {}) {
  let settingsBody = userSettings();
  const putBodies: { url: string; body: Record<string, unknown> }[] = [];
  const ingestBodies: { url: string; body: unknown }[] = [];

  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? "GET";
    if (url.endsWith("/api/llm/settings")) {
      if (method === "PUT") {
        const patch = JSON.parse(String(init?.body ?? "{}")) as Record<string, unknown>;
        putBodies.push({ url: "/api/llm/settings", body: patch });
        const view = llmSettings({
          provider: patch.provider ?? "own_key",
          model: patch.model ?? "deepseek/deepseek-v4.1-flash-1017",
          reasoning: patch.reasoning ?? "off",
          api_key_configured: Boolean(patch.api_key) || true,
        });
        return jsonResponse(view);
      }
      return overrides.llm ? overrides.llm() : jsonResponse(llmSettings());
    }
    if (url.endsWith("/api/llm/test")) {
      return overrides.test
        ? overrides.test()
        : jsonResponse({
            ok: true,
            provider: "own_key",
            model: "deepseek/deepseek-v4.1-flash-1017",
            latency_ms: 412,
            usage: { prompt_tokens: 5, completion_tokens: 1, total_tokens: 6 },
          });
    }
    if (url.endsWith("/api/settings")) {
      if (method === "PUT") {
        const patch = JSON.parse(String(init?.body ?? "{}")) as Record<string, unknown>;
        putBodies.push({ url: "/api/settings", body: patch });
        settingsBody = userSettings({
          ...settingsBody,
          ...patch,
          sources: (patch.sources as Record<string, boolean> | undefined) ?? settingsBody.sources,
        });
        return jsonResponse(settingsBody);
      }
      return overrides.settings ? overrides.settings() : jsonResponse(settingsBody);
    }
    if (url.endsWith("/api/sources")) {
      return overrides.sources ? overrides.sources() : jsonResponse(sourceList());
    }
    if (url.endsWith("/api/ingest/airtable-csv")) {
      ingestBodies.push({ url, body: JSON.parse(String(init?.body ?? "{}")) });
      return overrides.airtableCsv
        ? overrides.airtableCsv()
        : jsonResponse({
            accepted: 1,
            exact_duplicates: 0,
            linked: 0,
            invalid: 0,
            requests_made: 0,
            by_source: { airtable: 1 },
            failures: [],
          });
    }
    if (url.endsWith("/api/onboarding/draft")) {
      return overrides.onboarding
        ? overrides.onboarding()
        : jsonResponse(onboardingStatus());
    }
    return new Promise<Response>(() => undefined);
  });

  vi.stubGlobal("fetch", fetchMock);
  return { fetchMock, putBodies, ingestBodies };
}

beforeEach(() => {
  localStorage.clear();
  routerMock.push.mockClear();
  routerMock.replace.mockClear();
  document.documentElement.className = "";
  document.documentElement.lang = "en";
  document.documentElement.setAttribute("dir", "ltr");
  window.history.replaceState(null, "", "/settings");
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("settings workbench", () => {
  it("test_all_endpoints_load_and_the_stored_key_is_never_echoed", async () => {
    const { fetchMock } = installFetch();
    render(<SettingsWorkbench locale="en" />);

    expect(screen.getByRole("heading", { level: 1, name: "Settings" })).toBeInTheDocument();
    await waitFor(() =>
      expect(screen.getByRole("tab", { name: "AI & Models" })).toHaveAttribute(
        "aria-selected",
        "true",
      ),
    );

    const key = screen.getByLabelText("API key");
    expect(key).toHaveAttribute("type", "password");
    expect(key).toHaveValue("");
    expect(screen.getByLabelText("Model")).toHaveValue("deepseek/deepseek-v4.1-flash-1017");
    expect(key).toHaveAttribute("placeholder", expect.stringMatching(/A key is configured/));
    expect(document.body.textContent).not.toContain("sk-");

    const urls = fetchMock.mock.calls.map(([input]) => String(input));
    expect(urls.some((url) => url.endsWith("/api/llm/settings"))).toBe(true);
    expect(urls.some((url) => url.endsWith("/api/settings"))).toBe(true);
    expect(urls.some((url) => url.endsWith("/api/sources"))).toBe(true);
    expect(urls.filter((url) => url.endsWith("/api/sources"))).toHaveLength(1);
  });

  it("test_ai_save_sends_the_key_writes_then_clears_it", async () => {
    const user = userEvent.setup();
    const { putBodies } = installFetch();
    render(<SettingsWorkbench locale="en" />);

    const key = await screen.findByLabelText("API key");
    await user.type(key, "sk-live-secret-value");
    const save = screen.getByRole("button", { name: "Save" });
    expect(save).toBeEnabled();
    await user.click(save);

    await waitFor(() => expect(screen.getByText("Saved")).toBeInTheDocument());
    expect(putBodies).toHaveLength(1);
    expect(putBodies[0]).toMatchObject({
      url: "/api/llm/settings",
      body: {
        provider: "own_key",
        reasoning: "off",
        model: "deepseek/deepseek-v4.1-flash-1017",
        api_key: "sk-live-secret-value",
      },
    });
    expect(screen.getByLabelText("API key")).toHaveValue("");
    expect(document.body.textContent).not.toContain("sk-live-secret-value");
  });

  it("test_model_test_reports_success_and_provider_failure_honestly", async () => {
    const user = userEvent.setup();
    let failing = true;
    installFetch({
      test: () =>
        failing
          ? Promise.resolve(jsonResponse({ detail: "provider down" }, 503))
          : Promise.resolve(
              jsonResponse({
                ok: true,
                provider: "own_key",
                model: "deepseek/deepseek-v4.1-flash-1017",
                latency_ms: 380,
                usage: { prompt_tokens: 5, completion_tokens: 1, total_tokens: 6 },
              }),
            ),
    });
    render(<SettingsWorkbench locale="en" />);

    await screen.findByLabelText("API key");
    await user.click(screen.getByRole("button", { name: "Test model" }));
    await waitFor(() =>
      expect(screen.getByRole("alert")).toHaveTextContent("provider down"),
    );

    failing = false;
    await user.click(screen.getByRole("button", { name: "Test model" }));
    await waitFor(() =>
      expect(screen.getByText("The model answered in 380 ms")).toBeInTheDocument(),
    );
  });

  it("test_sources_are_off_by_default_and_the_toggle_autosaves", async () => {
    const user = userEvent.setup();
    const { putBodies } = installFetch();
    render(<SettingsWorkbench locale="en" />);

    await user.click(await screen.findByRole("tab", { name: "Sources" }));
    const greenhouse = await screen.findByRole("checkbox", { name: /Greenhouse/ });
    expect(greenhouse).not.toBeChecked();

    await user.click(greenhouse);
    // No revert: the toggle autosaves and the server value is authoritative.
    await waitFor(() => expect(screen.getByText("Saved")).toBeInTheDocument());
    expect(putBodies).toHaveLength(1);
    expect(putBodies[0].body).toEqual({
      sources: { greenhouse: true, lever: false, ashby: false, remoteok: false },
    });
    expect(putBodies[0].body).not.toHaveProperty("source_boards");
    expect(screen.getByRole("checkbox", { name: /Greenhouse/ })).toBeChecked();
  });

  it("test_registry_sources_render_dynamically_and_unavailable_ones_explain", async () => {
    const user = userEvent.setup();
    const { putBodies } = installFetch({
      sources: () =>
        jsonResponse([
          ...sourceList(),
          {
            id: "workable",
            label: "Workable",
            description: "Public boards hosted by Workable.",
            available: true,
            enabled: false,
            reason: null,
            enabled_by_default: false,
            slug_pattern: "[A-Za-z0-9][A-Za-z0-9_-]{0,63}",
          },
          {
            id: "indeed",
            label: "Indeed",
            description: "Indeed partner feed.",
            available: false,
            enabled: false,
            reason: "no API credentials configured",
            enabled_by_default: false,
            slug_pattern: null,
          },
        ]),
    });
    render(<SettingsWorkbench locale="en" />);

    await user.click(await screen.findByRole("tab", { name: "Sources" }));
    const workable = await screen.findByRole("checkbox", { name: /Workable/ });
    expect(workable).not.toBeChecked();
    expect(screen.getByText("Public boards hosted by Workable.")).toBeInTheDocument();
    expect(screen.getByTestId("source-reason-indeed")).toHaveTextContent(
      "no API credentials configured",
    );
    expect(screen.getByRole("checkbox", { name: /Indeed/ })).toBeDisabled();

    await user.click(workable);
    await waitFor(() => expect(screen.getByText("Saved")).toBeInTheDocument());
    expect(putBodies).toHaveLength(1);
    expect((putBodies[0].body.sources as Record<string, boolean>).workable).toBe(true);
    // The payload is the full form, so untouched sources are preserved.
    expect((putBodies[0].body.sources as Record<string, boolean>).indeed).toBe(false);
  });

  it("test_preferences_validate_the_threshold_before_any_write", async () => {
    const user = userEvent.setup();
    const { putBodies } = installFetch();
    render(<SettingsWorkbench locale="en" />);

    await user.click(await screen.findByRole("tab", { name: "Preferences" }));
    const threshold = await screen.findByLabelText("Duplicate threshold");
    await user.clear(threshold);
    await user.type(threshold, "0.5");
    await user.tab();

    await waitFor(() =>
      expect(screen.getByRole("alert")).toHaveTextContent(
        "Check the values: a field is out of range or has too many entries.",
      ),
    );
    expect(putBodies).toHaveLength(0);

    await user.click(threshold);
    await user.clear(threshold);
    await user.type(threshold, "0.99");
    await user.tab();
    await waitFor(() => expect(screen.getByText("Saved")).toBeInTheDocument());
    expect(putBodies).toHaveLength(1);
    expect(putBodies[0].body).toMatchObject({
      dedup_threshold: 0.99,
      followed_companies: [],
    });
    expect(putBodies[0].body).not.toHaveProperty("auto_pipeline");
  });

  it("test_localized_settings_render_russian_and_hebrew_tabs", async () => {
    installFetch();
    const { unmount } = render(<SettingsWorkbench locale="ru" />);

    expect(screen.getByRole("heading", { level: 1, name: "Настройки" })).toBeInTheDocument();
    expect(await screen.findByRole("tab", { name: "ИИ и модели" })).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "Предпочтения" })).toBeInTheDocument();
    expect(screen.getByLabelText("Ключ API")).toHaveAttribute("type", "password");
    unmount();

    render(<SettingsWorkbench locale="he" />);
    expect(await screen.findByRole("tab", { name: "מקורות" })).toBeInTheDocument();
    expect(screen.getByRole("heading", { level: 1, name: "הגדרות" })).toBeInTheDocument();
    await waitFor(() => expect(document.documentElement.dir).toBe("rtl"));
  });

  it("test_profile_tab_is_a_read_only_summary_linking_to_onboarding", async () => {
    const user = userEvent.setup();
    installFetch();
    render(<SettingsWorkbench locale="en" />);

    await user.click(await screen.findByRole("tab", { name: "Profile & data" }));
    expect(await screen.findByText("Ada Lovelace")).toBeInTheDocument();
    expect(screen.getByText("Staff Engineer")).toBeInTheDocument();
    expect(screen.getByText("3")).toBeInTheDocument();
    expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Open profile setup" })).toHaveAttribute(
      "href",
      "/onboarding",
    );
  });

  it("test_missing_source_catalog_and_failed_settings_render_honest_states", async () => {
    const user = userEvent.setup();
    const { fetchMock } = installFetch({
      settings: () => Promise.resolve(jsonResponse({ detail: "boom" }, 500)),
    });
    render(<SettingsWorkbench locale="en" />);

    expect(await screen.findByTestId("settings-error")).toBeInTheDocument();
    expect(screen.getByTestId("settings-error")).toHaveTextContent("Settings could not load");
    expect(screen.queryByRole("tab", { name: "Sources" })).not.toBeInTheDocument();

    vi.mocked(fetchMock).mockImplementation(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/api/llm/settings")) return jsonResponse(llmSettings());
      if (url.endsWith("/api/settings")) return jsonResponse(userSettings());
      if (url.endsWith("/api/sources")) return jsonResponse([]);
      if (url.endsWith("/api/onboarding/draft")) return jsonResponse(onboardingStatus());
      return jsonResponse({}, 404);
    });

    await user.click(screen.getByRole("button", { name: "Retry" }));
    await user.click(await screen.findByRole("tab", { name: "Sources" }));
    expect(await screen.findByTestId("sources-empty")).toHaveTextContent(
      "The server returned no sources.",
    );
  });
});

describe("settings workbench search, deep links, validation and reset", () => {
  it("test_search_filters_real_controls_and_navigates_to_the_section", async () => {
    const user = userEvent.setup();
    installFetch();
    render(<SettingsWorkbench locale="en" />);

    await screen.findByLabelText("API key");
    const search = screen.getByRole("searchbox", { name: "Search settings" });
    await user.type(search, "threshold");

    const results = screen.getByTestId("settings-search-results");
    expect(results).toHaveTextContent("Matching settings");
    expect(screen.queryByLabelText("Model")).not.toBeInTheDocument();
    expect(results.textContent).not.toMatch(/Model/);

    await user.click(screen.getByRole("button", { name: /Duplicate threshold/ }));
    await waitFor(() =>
      expect(screen.getByRole("tab", { name: "Preferences" })).toHaveAttribute(
        "aria-selected",
        "true",
      ),
    );
    expect(await screen.findByLabelText("Duplicate threshold")).toBeInTheDocument();
    expect(screen.queryByTestId("settings-search-results")).not.toBeInTheDocument();
    expect(search).toHaveValue("");

    await user.type(search, "nothing-like-this");
    expect(screen.getByTestId("settings-search-results")).toHaveTextContent(
      "No setting matches",
    );
  });

  it("test_deep_link_tab_query_and_tab_switch_rewrite_the_url", async () => {
    const user = userEvent.setup();
    window.history.replaceState(null, "", "/settings?tab=sources");
    installFetch();
    render(<SettingsWorkbench locale="en" />);

    await waitFor(() =>
      expect(screen.getByRole("tab", { name: "Sources" })).toHaveAttribute(
        "aria-selected",
        "true",
      ),
    );
    expect(await screen.findByRole("checkbox", { name: /Greenhouse/ })).toBeInTheDocument();

    await user.click(screen.getByRole("tab", { name: "Preferences" }));
    await waitFor(() =>
      expect(routerMock.replace).toHaveBeenCalledWith("/settings?tab=preferences"),
    );
  });

  it("test_board_tokens_are_validated_before_any_write", async () => {
    const user = userEvent.setup();
    const { putBodies } = installFetch();
    render(<SettingsWorkbench locale="en" />);

    await user.click(await screen.findByRole("tab", { name: "Sources" }));
    await user.click(await screen.findByRole("checkbox", { name: /Greenhouse/ }));
    // The toggle autosaves one PUT; board edits stay on explicit Save.
    await waitFor(() => expect(putBodies).toHaveLength(1));

    const boards = screen.getByLabelText("Company page link");
    await user.type(boards, "bad token!");
    expect(screen.getByText(/company page link can use letters/i)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();

    await user.clear(boards);
    await user.type(boards, "acme, acme");
    expect(screen.getByText(/Remove duplicate company page links/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(putBodies).toHaveLength(1);

    await user.clear(boards);
    await user.type(boards, "acme, acme_2");
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(screen.getByText("Saved")).toBeInTheDocument());
    expect(putBodies).toHaveLength(2);
    expect(putBodies[1].body).toMatchObject({
      source_boards: { greenhouse: ["acme", "acme_2"], lever: [], ashby: [] },
    });
  });

  it("test_airtable_csv_import_posts_the_paste_without_a_key", async () => {
    const user = userEvent.setup();
    const { ingestBodies } = installFetch({
      sources: () =>
        Promise.resolve(
          jsonResponse([
            ...sourceList(),
            { id: "airtable", label: "Airtable", available: true, enabled: true },
          ]),
        ),
      airtableCsv: () =>
        Promise.resolve(
          jsonResponse({
            accepted: 2,
            exact_duplicates: 1,
            linked: 0,
            invalid: 0,
            requests_made: 0,
            by_source: { airtable: 2 },
            failures: [],
          }),
        ),
    });
    render(<SettingsWorkbench locale="en" />);

    await user.click(await screen.findByRole("tab", { name: "Sources" }));
    const paste = await screen.findByLabelText(
      "Paste CSV from Airtable shared view (no key needed)",
    );
    await user.type(
      paste,
      "8/12/2026,Engineering,Designer,Acme,design,https://acme.example/1",
    );
    await user.click(screen.getByRole("button", { name: "Import CSV" }));

    await waitFor(() =>
      expect(screen.getByTestId("airtable-csv-result")).toHaveTextContent(
        "Collected: 2",
      ),
    );
    expect(ingestBodies).toHaveLength(1);
    expect(ingestBodies[0].url).toMatch(/\/api\/ingest\/airtable-csv$/);
    expect(ingestBodies[0].body).toEqual({
      csv: "8/12/2026,Engineering,Designer,Acme,design,https://acme.example/1",
    });
  });

  it("test_reset_to_defaults_cancels_or_persists_defaults", async () => {
    const user = userEvent.setup();
    const { putBodies } = installFetch({
      settings: () =>
        Promise.resolve(
          jsonResponse(
            userSettings({
              dedup_threshold: 0.99,
              followed_companies: ["Acme"],
              auto_pipeline: true,
              sources: { greenhouse: true, lever: true, ashby: false, remoteok: false },
            }),
          ),
        ),
    });
    render(<SettingsWorkbench locale="en" />);

    await user.click(await screen.findByRole("tab", { name: "Preferences" }));
    await user.click(screen.getByRole("button", { name: "Reset to defaults" }));
    const dialog = await screen.findByRole("dialog", { name: "Reset settings to defaults?" });
    expect(dialog).toHaveTextContent("Your profile is not changed");
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(putBodies).toHaveLength(0);
    expect(screen.getByLabelText("Followed companies")).toHaveValue("Acme");

    await user.click(screen.getByRole("button", { name: "Reset to defaults" }));
    await screen.findByRole("dialog", { name: "Reset settings to defaults?" });
    await user.click(screen.getByRole("button", { name: "Reset settings" }));

    await waitFor(() => expect(putBodies).toHaveLength(1));
    expect(putBodies[0].body).toEqual({
      sources: { greenhouse: false, lever: false, ashby: false, remoteok: false },
      source_boards: { greenhouse: [], lever: [], ashby: [] },
      dedup_threshold: 0.97,
      followed_companies: [],
      followed_keywords: [],
      blocked_companies: [],
      auto_pipeline: false,
    });
    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(screen.getByLabelText("Followed companies")).toHaveValue("");
    expect(screen.getByLabelText("Duplicate threshold")).toHaveValue("0.97");

    await user.click(screen.getByRole("tab", { name: "Automation" }));
    expect(await screen.findByRole("switch", { name: /Automatic pipeline/ })).not.toBeChecked();
  });

  it("test_automation_tab_saves_auto_pipeline_independently", async () => {
    const user = userEvent.setup();
    const { putBodies } = installFetch();
    render(<SettingsWorkbench locale="en" />);

    await user.click(await screen.findByRole("tab", { name: "Automation" }));
    const toggle = await screen.findByRole("switch", { name: /Automatic pipeline/ });
    expect(toggle).not.toBeChecked();
    await user.click(toggle);

    await waitFor(() => expect(screen.getByText("Saved")).toBeInTheDocument());
    expect(putBodies).toHaveLength(1);
    expect(putBodies[0].body).toEqual({ auto_pipeline: true });
    expect(toggle).toBeChecked();
  });
});

describe("settings autosave (low-risk fields only)", () => {
  function installAutosaveFetch(extra: { failNextSettingsPut?: () => Response; putDelayMs?: number } = {}) {
    let failFirstPut = Boolean(extra.failNextSettingsPut);
    let settingsBody = userSettings();
    const putBodies: { url: string; body: Record<string, unknown> }[] = [];
    const putAborted: string[] = [];
    let putInFlight = 0;
    let maxPutInFlight = 0;

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? "GET";
      if (url.endsWith("/api/llm/settings")) return jsonResponse(llmSettings());
      if (url.endsWith("/api/llm/test")) {
        return jsonResponse({
          ok: true, provider: "own_key", model: "deepseek/deepseek-v4.1-flash-1017",
          latency_ms: 300, usage: { prompt_tokens: 1, completion_tokens: 1, total_tokens: 2 },
        });
      }
      if (url.endsWith("/api/settings")) {
        if (method === "PUT") {
          const patch = JSON.parse(String(init?.body ?? "{}")) as Record<string, unknown>;
          putBodies.push({ url: "/api/settings", body: patch });
          putInFlight += 1;
          maxPutInFlight = Math.max(maxPutInFlight, putInFlight);
          try {
            if (extra.putDelayMs) {
              await new Promise<void>((resolve, reject) => {
                const timer = setTimeout(resolve, extra.putDelayMs);
                init?.signal?.addEventListener("abort", () => {
                  clearTimeout(timer);
                  putAborted.push(JSON.stringify(patch));
                  const error = new Error("aborted");
                  error.name = "AbortError";
                  reject(error);
                }, { once: true });
              });
            }
            if (failFirstPut) {
              failFirstPut = false;
              return Promise.resolve(jsonResponse({ detail: "boom" }, 500));
            }
            settingsBody = userSettings({ ...settingsBody, ...patch });
            settingsBody = {
              ...settingsBody,
              sources: {
                ...settingsBody.sources,
                ...((patch.sources as Record<string, boolean> | undefined) ?? {}),
              },
            };
            return jsonResponse(settingsBody);
          } finally {
            putInFlight -= 1;
          }
        }
        return jsonResponse(settingsBody);
      }
      if (url.endsWith("/api/sources")) return jsonResponse(sourceList());
      if (url.endsWith("/api/onboarding/draft")) return jsonResponse(onboardingStatus());
      return new Promise<Response>(() => undefined);
    });
    vi.stubGlobal("fetch", fetchMock);
    return { fetchMock, putBodies, putAborted, maxInFlight: () => maxPutInFlight, getSettings: () => settingsBody };
  }

  it("test_source_toggle_autosaves_on_change_without_save_button", async () => {
    const user = userEvent.setup();
    const { putBodies } = installAutosaveFetch();
    render(<SettingsWorkbench locale="en" />);

    await user.click(await screen.findByRole("tab", { name: "Sources" }));
    const greenhouse = await screen.findByRole("checkbox", { name: /Greenhouse/ });
    await user.click(greenhouse);

    await waitFor(() => expect(screen.getByText("Saved")).toBeInTheDocument());
    expect(putBodies).toHaveLength(1);
    expect(putBodies[0].body).toEqual({
      sources: { greenhouse: true, lever: false, ashby: false, remoteok: false },
    });

    await user.click(greenhouse);
    await waitFor(() => expect(putBodies).toHaveLength(2));
    expect(putBodies[1].body).toEqual({
      sources: { greenhouse: false, lever: false, ashby: false, remoteok: false },
    });
  });

  it("test_automation_switch_autosaves_and_preferences_never_echo_auto_pipeline", async () => {
    const user = userEvent.setup();
    const { putBodies } = installAutosaveFetch();
    render(<SettingsWorkbench locale="en" />);

    await user.click(await screen.findByRole("tab", { name: "Automation" }));
    const toggle = await screen.findByRole("switch", { name: /Automatic pipeline/ });
    await user.click(toggle);

    await waitFor(() => expect(screen.getByText("Saved")).toBeInTheDocument());
    expect(putBodies).toHaveLength(1);
    expect(putBodies[0].body).toEqual({ auto_pipeline: true });

    await user.click(screen.getByRole("tab", { name: "Preferences" }));
    const threshold = await screen.findByLabelText("Duplicate threshold");
    await user.clear(threshold);
    await user.type(threshold, "0.99");
    await user.tab();
    await waitFor(() => expect(putBodies).toHaveLength(2));
    expect(putBodies[1].body).toMatchObject({
      dedup_threshold: 0.99, followed_companies: [], followed_keywords: [], blocked_companies: [],
    });
    expect(putBodies[1].body).not.toHaveProperty("auto_pipeline");
    expect(putBodies[1].body).not.toHaveProperty("sources");
  });

  it("test_preferences_blur_autosaves_and_invalid_value_writes_nothing", async () => {
    const user = userEvent.setup();
    const { putBodies } = installAutosaveFetch();
    render(<SettingsWorkbench locale="en" />);

    await user.click(await screen.findByRole("tab", { name: "Preferences" }));
    const threshold = await screen.findByLabelText("Duplicate threshold");
    await user.clear(threshold);
    await user.type(threshold, "0.5");
    await user.tab();
    await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("Check the values"));
    expect(putBodies).toHaveLength(0);

    await user.click(threshold);
    await user.clear(threshold);
    await user.type(threshold, "0.99");
    await user.tab();
    await waitFor(() => expect(putBodies).toHaveLength(1));
    expect(putBodies[0].body).toMatchObject({ dedup_threshold: 0.99 });
  });

  it("test_daily_ai_dirty_then_tab_still_no_put", async () => {
    const user = userEvent.setup();
    const { putBodies } = installAutosaveFetch();
    render(<SettingsWorkbench locale="en" />);

    const model = await screen.findByLabelText("Model");
    await user.clear(model);
    await user.type(model, "deepseek/deepseek-v4.1-flash-9999");
    await user.tab();
    const key = screen.getByLabelText("API key");
    await user.type(key, "sk-live-secret-value");
    await user.tab();

    expect(putBodies).toHaveLength(0);
    expect(screen.getByText("Save")).toBeInTheDocument();
  });

  it("test_autosave_failure_rolls_back_and_retry_saves", async () => {
    const user = userEvent.setup();
    const { putBodies } = installAutosaveFetch({ failNextSettingsPut: () => jsonResponse({}, 500) });
    render(<SettingsWorkbench locale="en" />);

    await user.click(await screen.findByRole("tab", { name: "Sources" }));
    const greenhouse = await screen.findByRole("checkbox", { name: /Greenhouse/ });
    await user.click(greenhouse);

    await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("Could not save"));
    expect(greenhouse).not.toBeChecked();
    expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(screen.getByText("Saved")).toBeInTheDocument());
    expect(putBodies).toHaveLength(2);
    expect(greenhouse).toBeChecked();
  });

  it("test_rapid_toggles_never_overlap_puts_and_stale_is_cancelled", async () => {
    const user = userEvent.setup();
    const { putBodies, putAborted, maxInFlight } = installAutosaveFetch({ putDelayMs: 120 });
    render(<SettingsWorkbench locale="en" />);

    await user.click(await screen.findByRole("tab", { name: "Sources" }));
    const greenhouse = await screen.findByRole("checkbox", { name: /Greenhouse/ });
    const lever = await screen.findByRole("checkbox", { name: /Lever/ });

    await user.click(greenhouse);
    await user.click(lever);
    await user.click(greenhouse);

    await waitFor(() => expect(screen.getByText("Saved")).toBeInTheDocument());
    expect(maxInFlight()).toBe(1);
    expect(putAborted.length).toBeGreaterThan(0);
    expect(putBodies.at(-1)?.body).toMatchObject({ sources: { greenhouse: false, lever: true } });
  });

  it("test_board_tokens_stay_explicit_save_and_never_autosave", async () => {
    const user = userEvent.setup();
    const { putBodies } = installAutosaveFetch();
    render(<SettingsWorkbench locale="en" />);

    await user.click(await screen.findByRole("tab", { name: "Sources" }));
    await user.click(await screen.findByRole("checkbox", { name: /Greenhouse/ }));
    await waitFor(() => expect(putBodies).toHaveLength(1));

    const boards = screen.getByLabelText("Company page link");
    await user.type(boards, "acme");
    await user.tab();
    expect(putBodies).toHaveLength(1);

    expect(screen.getByRole("button", { name: "Save" })).toBeEnabled();
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(putBodies).toHaveLength(2));
    expect(putBodies[1].body).toMatchObject({
      source_boards: { greenhouse: ["acme"], lever: [], ashby: [] },
    });
  });
});
