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
};

function installFetch(overrides: Overrides = {}) {
  let settingsBody = userSettings();
  const putBodies: { url: string; body: Record<string, unknown> }[] = [];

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
    if (url.endsWith("/api/onboarding/draft")) {
      return overrides.onboarding
        ? overrides.onboarding()
        : jsonResponse(onboardingStatus());
    }
    return new Promise<Response>(() => undefined);
  });

  vi.stubGlobal("fetch", fetchMock);
  return { fetchMock, putBodies };
}

beforeEach(() => {
  localStorage.clear();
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
      expect(screen.getByRole("alert")).toHaveTextContent(
        "The provider is unreachable. Check the network and address.",
      ),
    );

    failing = false;
    await user.click(screen.getByRole("button", { name: "Test model" }));
    await waitFor(() =>
      expect(screen.getByText("The model answered in 380 ms")).toBeInTheDocument(),
    );
  });

  it("test_sources_are_off_by_default_and_save_or_revert_the_toggle", async () => {
    const user = userEvent.setup();
    const { putBodies } = installFetch();
    render(<SettingsWorkbench locale="en" />);

    await user.click(await screen.findByRole("tab", { name: "Sources" }));
    const greenhouse = await screen.findByRole("checkbox", { name: /Greenhouse/ });
    expect(greenhouse).not.toBeChecked();

    await user.click(greenhouse);
    expect(greenhouse).toBeChecked();
    await user.click(screen.getByRole("button", { name: "Revert changes" }));
    expect(greenhouse).not.toBeChecked();
    expect(putBodies).toHaveLength(0);

    await user.click(greenhouse);
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(screen.getByText("Saved")).toBeInTheDocument());
    expect(putBodies).toHaveLength(1);
    expect(putBodies[0].body).toEqual({
      sources: { greenhouse: true, lever: false, ashby: false, remoteok: false },
      source_boards: { greenhouse: [], lever: [], ashby: [] },
    });
    expect(screen.getByRole("checkbox", { name: /Greenhouse/ })).toBeChecked();
  });

  it("test_preferences_validate_the_threshold_before_any_write", async () => {
    const user = userEvent.setup();
    const { putBodies } = installFetch();
    render(<SettingsWorkbench locale="en" />);

    await user.click(await screen.findByRole("tab", { name: "Preferences" }));
    const threshold = await screen.findByLabelText("Duplicate threshold");
    await user.clear(threshold);
    await user.type(threshold, "0.5");
    await user.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() =>
      expect(screen.getByRole("alert")).toHaveTextContent(
        "Check the values: a field is out of range or has too many entries.",
      ),
    );
    expect(putBodies).toHaveLength(0);

    await user.clear(threshold);
    await user.type(threshold, "0.99");
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(screen.getByText("Saved")).toBeInTheDocument());
    expect(putBodies).toHaveLength(1);
    expect(putBodies[0].body).toMatchObject({
      dedup_threshold: 0.99,
      auto_pipeline: false,
      followed_companies: [],
    });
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
