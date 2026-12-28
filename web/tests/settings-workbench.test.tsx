import { render, screen, waitFor, within } from "@testing-library/react";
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
import packCopy from "@/messages/lanes/company-pack.json";
import registryCopy from "@/messages/lanes/local-registry.json";
import startCopy from "@/messages/lanes/onboarding-path.json";

async function chooseProvider(user: ReturnType<typeof userEvent.setup>, name: string) {
  await user.click(screen.getByRole("combobox", { name: "Provider" }));
  await user.click(await screen.findByRole("option", { name }));
}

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
    custom_base_url: null,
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
    source_boards: { greenhouse: [], lever: [], ashby: [] },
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
    { id: "greenhouse", label: "Greenhouse", available: true, enabled: enabled.greenhouse, board_kind: "slug", slug_pattern: "[A-Za-z0-9][A-Za-z0-9_.-]{0,99}" },
    { id: "lever", label: "Lever", available: true, enabled: enabled.lever, board_kind: "slug", slug_pattern: "[A-Za-z0-9][A-Za-z0-9_.-]{0,99}" },
    { id: "ashby", label: "Ashby", available: true, enabled: enabled.ashby, board_kind: "slug", slug_pattern: "[A-Za-z0-9][A-Za-z0-9_.-]{0,99}" },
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
  recommend?: () => Response;
  saveLlm?: (patch: Record<string, unknown>) => Response | Promise<Response>;
  settings?: () => Response | Promise<Response>;
  saveSettings?: (patch: Record<string, unknown>) => Response | Promise<Response>;
  packSubscription?: (method: string) => Response | Promise<Response>;
  sources?: () => Response | Promise<Response>;
  onboarding?: () => Response | Promise<Response>;
  test?: () => Response | Promise<Response>;
  airtableCsv?: () => Response | Promise<Response>;
  models?: () => Response | Promise<Response>;
  localOptions?: () => Response | Promise<Response>;
  pull?: () => Response | Promise<Response>;
  scoringStatus?: () => Response | Promise<Response>;
};

function localOptions(overrides: Record<string, unknown> = {}) {
  return {
    models: [
      { id: "qwen2.5:1.5b-instruct", label: "Small", download_bytes: 986_000_000, installed: false },
      { id: "qwen3:4b-instruct", label: "Balanced", download_bytes: 2_500_000_000, installed: false },
      { id: "qwen2.5:7b-instruct", label: "7B", download_bytes: 4_700_000_000, installed: false },
      { id: "qwen2.5:14b-instruct", label: "14B", download_bytes: 9_000_000_000, installed: false },
      { id: "team-model:v2", label: "team-model:v2", download_bytes: null, installed: true },
    ],
    recommended_model: "qwen2.5:1.5b-instruct",
    server_memory_gb: 7.7,
    reachable: true,
    error: null,
    ...overrides,
  };
}

function installFetch(overrides: Overrides = {}) {
  let settingsBody = userSettings();
  const putBodies: { url: string; body: Record<string, unknown> }[] = [];
  const ingestBodies: { url: string; body: unknown }[] = [];
  const pullBodies: Record<string, unknown>[] = [];

  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? "GET";
    if (url.endsWith("/api/llm/recommend")) {
      return overrides.recommend?.() ?? jsonResponse({}, 503);
    }
    if (url.endsWith("/api/llm/settings")) {
      if (method === "PUT") {
        const patch = JSON.parse(String(init?.body ?? "{}")) as Record<string, unknown>;
        putBodies.push({ url: "/api/llm/settings", body: patch });
        if (overrides.saveLlm) return overrides.saveLlm(patch);
        const view = llmSettings({
          provider: patch.provider ?? "own_key",
          model: patch.model ?? "deepseek/deepseek-v4.1-flash-1017",
          local_base_url: patch.local_base_url ?? null,
          custom_base_url: patch.custom_base_url ?? null,
          cloudflare_account_id: patch.cloudflare_account_id ?? null,
          reasoning: patch.reasoning ?? "off",
          api_key_configured: Boolean(patch.api_key) || true,
        });
        return jsonResponse(view);
      }
      return overrides.llm ? overrides.llm() : jsonResponse(llmSettings());
    }
    if (url.includes("/api/llm/local/options?")) {
      return overrides.localOptions ? overrides.localOptions() : jsonResponse(localOptions());
    }
    if (url.endsWith("/api/llm/local/pull")) {
      const body = JSON.parse(String(init?.body ?? "{}")) as Record<string, unknown>;
      pullBodies.push(body);
      return overrides.pull ? overrides.pull() : jsonResponse({ ok: true, model: body.model });
    }
    if (url.endsWith("/api/llm/models")) {
      return overrides.models ? overrides.models() : jsonResponse({ providers: [{ id: "apple_local", available: false, unavailable_reason: "intelligence_disabled" }] });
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
        if (overrides.saveSettings) return overrides.saveSettings(patch);
        settingsBody = userSettings({
          ...settingsBody,
          ...patch,
          sources: { ...settingsBody.sources, ...(patch.sources as Record<string, boolean> | undefined) },
        });
        return jsonResponse(settingsBody);
      }
      return overrides.settings ? overrides.settings() : jsonResponse(settingsBody);
    }
    if (url.endsWith("/api/sources")) {
      return overrides.sources ? overrides.sources() : jsonResponse(sourceList());
    }
    if (url.endsWith("/api/demo/status")) {
      return jsonResponse({}, 404);
    }
    if (url === "/api/settings/pack-subscription" || url === "/api/settings/pack-subscription/refresh") {
      return overrides.packSubscription ? overrides.packSubscription(method) : jsonResponse(null);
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
    if (url.endsWith("/api/jobs/scoring/status")) {
      return overrides.scoringStatus
        ? overrides.scoringStatus()
        : jsonResponse({
            auto_pipeline: false,
            score_limit: 20,
            unscored_backlog: 7,
            last_match: null,
            skipped_reasons: { no_profile: 2, provider_unpaid: 1 },
          });
    }
    return new Promise<Response>(() => undefined);
  });

  vi.stubGlobal("fetch", fetchMock);
  return { fetchMock, putBodies, ingestBodies, pullBodies };
}

describe("OpenRouter setup", () => {
  const freeModel = "example/eligible:free";
  const catalog = {
    models: [{ id: freeModel, tools: true, context_length: 4096 }],
    recommended_model: freeModel,
    key: { configured: true, checked: true, status: "ok", requests_today: 50, requests_per_minute: 20 },
  };

  it.each(["en", "ru", "he"] as const)("saves only the validated free model in %s", async (locale) => {
    const { putBodies, fetchMock } = installFetch({ recommend: () => jsonResponse(catalog) });
    const user = userEvent.setup();
    const copy = startCopy[locale];
    render(<SettingsWorkbench locale={locale} />);
    const start = await screen.findByTestId("openrouter-start");
    await user.type(within(start).getByLabelText(copy["onboardingPath.keyLabel"]), "synthetic-key");
    await user.click(within(start).getByRole("button", { name: copy["onboardingPath.check"] }));
    expect(await within(start).findByText(copy["onboardingPath.applied"].replace("{model}", freeModel)))
      .toBeInTheDocument();
    expect(start).not.toHaveTextContent("$10");
    expect(putBodies).toEqual([{
      url: "/api/llm/settings",
      body: { provider: "own_key", model: freeModel, api_key: "synthetic-key", reasoning: "off" },
    }]);
    const check = fetchMock.mock.calls.find(([url]) => String(url).endsWith("/llm/recommend"));
    expect(check?.[1]?.method).toBe("POST");
    expect(JSON.parse(String(check?.[1]?.body))).toEqual({ api_key: "synthetic-key" });
  });

  it.each([
    { name: "503", reply: () => jsonResponse({}, 503) },
    { name: "empty", reply: () => jsonResponse({ ...catalog, models: [] }) },
    { name: "paid", reply: () => jsonResponse({ ...catalog, recommended_model: "example/paid" }) },
    { name: "mixed catalog", reply: () => jsonResponse({
      ...catalog, models: [...catalog.models, { id: "example/paid", tools: true, context_length: 4096 }],
      recommended_model: "example/paid",
    }) },
    { name: "unchecked", reply: () => jsonResponse({ ...catalog, key: { ...catalog.key, checked: false } }) },
    { name: "unreachable", reply: () => jsonResponse({ ...catalog, key: { status: "unreachable" } }) },
    { name: "invalid JSON", reply: () => new Response("invalid JSON") },
    { name: "missing", reply: () => jsonResponse({ ...catalog, recommended_model: "other/model:free" }) },
    { name: "unauthorized", reply: () => jsonResponse({ ...catalog, key: { status: "unauthorized" } }) },
  ])("keeps existing settings on a failed $name check", async ({ reply }) => {
    const { putBodies } = installFetch({ recommend: reply });
    const user = userEvent.setup();
    render(<SettingsWorkbench locale="en" />);
    const start = await screen.findByTestId("openrouter-start");
    await user.type(within(start).getByLabelText("OpenRouter key"), "synthetic-key");
    await user.click(within(start).getByRole("button", { name: "Check key" }));
    expect(await within(start).findByRole("alert")).toBeInTheDocument();
    expect(putBodies).toEqual([]);
    expect(screen.getByLabelText("Model")).toHaveValue(llmSettings().model);
    expect(start).not.toHaveTextContent("Key checked");
  });

  it("requires a separate choice for paid models and clears that choice when the ID changes", async () => {
    const { putBodies } = installFetch({
      llm: () => jsonResponse(llmSettings({ provider: "none", model: null, api_key_configured: false })),
    });
    const user = userEvent.setup();
    render(<SettingsWorkbench locale="en" />);
    await screen.findByTestId("openrouter-start");
    await chooseProvider(user, "Own key (OpenRouter)");
    const model = screen.getByLabelText("Model");
    expect(model).toHaveValue("");
    await user.type(screen.getByLabelText("API key"), "synthetic-key");
    const save = screen.getByRole("button", { name: "Save" });
    expect(save).toBeDisabled();
    await user.type(model, "example/paid");
    expect(save).toBeDisabled();
    await user.click(screen.getByRole("checkbox", { name: /I choose example\/paid/ }));
    expect(save).toBeEnabled();
    await user.type(model, "-other");
    expect(save).toBeDisabled();
    await user.click(screen.getByRole("checkbox", { name: /I choose example\/paid-other/ }));
    await user.click(save);
    await waitFor(() => expect(putBodies).toHaveLength(1));
    expect(putBodies[0].body.model).toBe("example/paid-other");
  });

  it("does not claim success after a failed settings write", async () => {
    const { putBodies } = installFetch({
      recommend: () => jsonResponse(catalog),
      saveLlm: () => jsonResponse({}, 503),
    });
    const user = userEvent.setup();
    render(<SettingsWorkbench locale="en" />);
    const start = await screen.findByTestId("openrouter-start");
    await user.type(within(start).getByLabelText("OpenRouter key"), "synthetic-key");
    await user.click(within(start).getByRole("button", { name: "Check key" }));
    expect(await within(start).findByText(startCopy.en["onboardingPath.saveFailed"])).toBeInTheDocument();
    expect(putBodies).toHaveLength(1);
    expect(putBodies[0].body.model).toBe(freeModel);
    expect(screen.getByLabelText("Model")).toHaveValue(llmSettings().model);
    expect(start).not.toHaveTextContent("Key checked");
  });
});

describe("local AI provider settings", () => {
  it("keeps separate provider drafts and cancel discards all unsaved changes", async () => {
    const user = userEvent.setup();
    const { putBodies } = installFetch();
    render(<SettingsWorkbench locale="en" />);
    const cloudModel = await screen.findByLabelText("Model");
    await user.clear(cloudModel);
    await user.paste("custom/cloud-model");
    await user.click(screen.getByLabelText("API key"));
    await user.paste("private-draft-key");

    await chooseProvider(user, "Local (Ollama)");
    await screen.findByRole("option", { name: /Balanced · qwen3:4b-instruct/ });
    expect(screen.getByLabelText("Model")).toHaveValue("qwen2.5:1.5b-instruct");
    expect(screen.queryByLabelText("API key")).not.toBeInTheDocument();
    expect(screen.queryByTestId("openrouter-start")).not.toBeInTheDocument();
    await user.selectOptions(screen.getByLabelText("Model"), "qwen3:4b-instruct");
    const address = screen.getByLabelText("Local model address");
    await user.clear(address);
    await user.paste("http://192.168.1.44:11434");

    await chooseProvider(user, "On-device (Apple)");
    expect(await screen.findByText(/Turn on Apple Intelligence in the Mac’s System Settings/)).toBeInTheDocument();
    expect(screen.getByText("apple-foundation-model")).toBeInTheDocument();
    expect(screen.queryByLabelText("Model")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Reasoning effort")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Test model" })).toBeDisabled();

    await chooseProvider(user, "Local (Ollama)");
    await screen.findByRole("option", { name: /Balanced · qwen3:4b-instruct/ });
    expect(screen.getByLabelText("Model")).toHaveValue("qwen3:4b-instruct");
    expect(screen.getByLabelText("Local model address")).toHaveValue("http://192.168.1.44:11434");
    await chooseProvider(user, "Own key (OpenRouter)");
    expect(screen.getByLabelText("Model")).toHaveValue("custom/cloud-model");
    expect(screen.getByLabelText("API key")).toHaveValue("private-draft-key");
    await user.click(screen.getByRole("button", { name: "Revert changes" }));
    expect(screen.getByLabelText("Model")).toHaveValue("deepseek/deepseek-v4.1-flash-1017");
    expect(screen.getByLabelText("API key")).toHaveValue("");
    await chooseProvider(user, "Local (Ollama)");
    await screen.findByRole("option", { name: /Minimum memory/ });
    expect(screen.getByLabelText("Model")).toHaveValue("qwen2.5:1.5b-instruct");
    expect(screen.getByLabelText("Local model address")).toHaveValue("http://localhost:11434");
    expect(putBodies).toHaveLength(0);
  });

  it("downloads the selected model at the unsaved endpoint without saving settings", async () => {
    const user = userEvent.setup();
    const { putBodies, pullBodies, fetchMock } = installFetch({
      llm: () => jsonResponse(llmSettings({ provider: "local", model: "qwen2.5:1.5b-instruct", local_base_url: "http://localhost:11434" })),
    });
    render(<SettingsWorkbench locale="en" />);
    await screen.findByRole("option", { name: /Larger · 14B/ });
    expect(screen.getByRole("option", { name: /team-model:v2.*Installed/ })).toBeInTheDocument();
    expect(screen.getByText(/Hireex server memory: 7.7 GB/)).toBeInTheDocument();
    await user.selectOptions(screen.getByLabelText("Model"), "qwen3:4b-instruct");
    const address = screen.getByLabelText("Local model address");
    await user.clear(address);
    await user.type(address, "http://192.168.1.55:11434");
    const download = screen.getByRole("button", { name: "Download selected model" });
    await waitFor(() => expect(download).toBeEnabled());
    await user.click(download);
    await screen.findByText(/Downloaded qwen3:4b-instruct to http:\/\/192.168.1.55:11434/);
    expect(pullBodies).toEqual([{ model: "qwen3:4b-instruct", base_url: "http://192.168.1.55:11434", consent: true }]);
    expect(putBodies).toHaveLength(0);
    expect(fetchMock.mock.calls.some(([input]) => String(input).includes("base_url=http%3A%2F%2F192.168.1.55%3A11434"))).toBe(true);
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(putBodies).toHaveLength(1));
    expect(putBodies[0].body).toEqual({ provider: "local", model: "qwen3:4b-instruct", local_base_url: "http://192.168.1.55:11434", reasoning: "off" });
  });

  it("preserves a saved custom model and permits explicit custom IDs", async () => {
    const user = userEvent.setup();
    const { putBodies } = installFetch({
      llm: () => jsonResponse(llmSettings({ provider: "local", model: "my-private-model:v4", local_base_url: "http://localhost:11434" })),
    });
    render(<SettingsWorkbench locale="en" />);
    await screen.findByRole("option", { name: /Minimum memory/ });
    expect(screen.getByLabelText("Ollama model ID")).toHaveValue("my-private-model:v4");
    await user.clear(screen.getByLabelText("Ollama model ID"));
    await user.type(screen.getByLabelText("Ollama model ID"), "another-model:latest");
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(putBodies).toHaveLength(1));
    expect(putBodies[0].body.model).toBe("another-model:latest");
  });

  it("shows Ollama errors while keeping advisory choices and suppressing a download", async () => {
    const { pullBodies } = installFetch({
      llm: () => jsonResponse(llmSettings({ provider: "local", model: "qwen2.5:1.5b-instruct", local_base_url: "http://localhost:11434" })),
      localOptions: () => jsonResponse(localOptions({ reachable: false, error: "Ollama is offline" })),
    });
    render(<SettingsWorkbench locale="en" />);
    expect(await screen.findByText("Ollama is offline")).toBeInTheDocument();
    expect(screen.getByRole("option", { name: /Larger · 14B/ })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Download selected model" })).toBeDisabled();
    expect(pullBodies).toHaveLength(0);
  });

  it("reports a failed pull instead of claiming installation", async () => {
    const user = userEvent.setup();
    installFetch({
      llm: () => jsonResponse(llmSettings({ provider: "local", model: "qwen2.5:1.5b-instruct", local_base_url: "http://localhost:11434" })),
      pull: () => jsonResponse({ detail: "Ollama disk is full" }, 503),
    });
    render(<SettingsWorkbench locale="en" />);
    const download = await screen.findByRole("button", { name: "Download selected model" });
    await waitFor(() => expect(download).toBeEnabled());
    await user.click(download);
    expect(await screen.findByText("Ollama disk is full")).toBeInTheDocument();
    expect(screen.queryByText(/Downloaded .* to/)).not.toBeInTheDocument();
  });

  it("loads a saved Apple provider and saves only its fixed model", async () => {
    const user = userEvent.setup();
    const { putBodies } = installFetch({
      llm: () => jsonResponse(llmSettings({ provider: "apple_local", model: "deepseek/deepseek-v4.1-flash-1017" })),
      models: () => jsonResponse({ providers: [{ id: "apple_local", available: true }] }),
    });
    render(<SettingsWorkbench locale="en" />);
    expect(await screen.findByText("Apple Foundation Models is ready on the configured Mac.")).toBeInTheDocument();
    expect(screen.queryByText(/deepseek/)).not.toBeInTheDocument();
    expect(screen.queryByLabelText("API key")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(putBodies).toHaveLength(1));
    expect(putBodies[0].body).toEqual({ provider: "apple_local", model: "apple-foundation-model", reasoning: "off" });
  });
});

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
    await user.click(screen.getByRole("checkbox", { name: /I choose deepseek/ }));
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
      sources: { greenhouse: true },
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
    // The API merges the edited flag without changing untouched sources.
    expect(putBodies[0].body.sources).toEqual({ workable: true });
  });

  it("lets an enabled unavailable source be turned off and saved", async () => {
    const user = userEvent.setup();
    const { putBodies } = installFetch({
      settings: () => jsonResponse(userSettings({ sources: { pausedfeed: true } })),
      sources: () => jsonResponse([{
        id: "pausedfeed", label: "Paused feed", available: false, enabled: true,
        reason: "Source is temporarily unavailable.", board_kind: "none",
      }]),
    });
    render(<SettingsWorkbench locale="en" />);
    await user.click(await screen.findByRole("tab", { name: "Sources" }));
    const toggle = screen.getByRole("checkbox", { name: /Paused feed/ });
    expect(toggle).toBeChecked();
    expect(toggle).toBeEnabled();
    await user.click(toggle);
    await waitFor(() => expect(screen.getByText("Saved")).toBeInTheDocument());
    expect(putBodies).toHaveLength(1);
    expect(putBodies[0].body).toEqual({ sources: { pausedfeed: false } });
    expect(toggle).not.toBeChecked();
    expect(toggle).toBeDisabled();
  });

  it("shows until when a refused source is resting", async () => {
    const user = userEvent.setup();
    installFetch({
      sources: () => jsonResponse([{
        id: "greenhouse", label: "Greenhouse", available: true, enabled: true,
        board_kind: "slug", resting_until: "2027-01-01T00:00:00Z",
      }]),
    });
    render(<SettingsWorkbench locale="en" />);
    await user.click(await screen.findByRole("tab", { name: "Sources" }));
    expect(await screen.findByTestId("source-resting-greenhouse")).toHaveTextContent(/2027/);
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
    await user.keyboard("{ArrowDown}");
    expect(results).toContainElement(document.activeElement as HTMLElement);
    await user.keyboard("{ArrowUp}");
    expect(search).toHaveFocus();
    await user.keyboard("{ArrowDown}{Escape}");
    expect(search).toHaveFocus();
    expect(search).toHaveValue("");
    await user.type(search, "threshold");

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

  it("keeps the provider unchanged when a search result needs another provider", async () => {
    const user = userEvent.setup();
    const { putBodies } = installFetch();
    render(<SettingsWorkbench locale="en" />);
    const search = await screen.findByRole("searchbox", { name: "Search settings" });
    await user.type(search, "custom compatible{Enter}");
    expect(screen.getByRole("combobox", { name: "Provider" })).toHaveFocus();
    expect(screen.getByText("Select a compatible provider to access this setting.")).toBeVisible();
    expect(putBodies).toEqual([]);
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
    expect(screen.getByRole("button", { name: "Preview signed pack" })).toBeDisabled();

    await user.click(screen.getByRole("tab", { name: "Preferences" }));
    await waitFor(() =>
      expect(window.location.pathname + window.location.search).toBe("/settings?tab=preferences"),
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

    const boards = screen.getByLabelText("Job board IDs");
    await user.type(boards, "https://fictional.invalid/jobs");
    expect(screen.getByText(/invalid board ID/i)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();

    await user.clear(boards);
    await user.type(boards, "acme, acme");
    expect(screen.getByText(/Remove duplicate entries/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(putBodies).toHaveLength(1);

    await user.clear(boards);
    await user.type(boards, "acme, acme_2");
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(screen.getByText("Saved")).toBeInTheDocument());
    expect(putBodies).toHaveLength(2);
    expect(putBodies[1].body).toMatchObject({
      source_boards: { greenhouse: ["acme", "acme_2"] },
    });
  });

  it("rebases only edited board fields after refreshing a pack subscription", async () => {
    const user = userEvent.setup();
    let refreshed = false;
    const subscription = {
      config: {
        index_url: "https://publisher.example.invalid/index.json",
        regions: ["eu"], role_families: ["engineering"], interval_hours: null,
      },
      pinned_publisher_key: "1".repeat(64),
      pending_publisher_key: null,
      pending_preview_id: null,
      paused: false,
    };
    const { fetchMock, putBodies } = installFetch({
      settings: () => jsonResponse(userSettings({
        sources: { greenhouse: true, lever: refreshed, ashby: false, remoteok: false },
        source_boards: {
          greenhouse: refreshed ? ["existing", "retire", "pack-new"] : ["existing", "retire"],
          lever: refreshed ? ["pack-lever"] : [], ashby: [],
        },
      })),
      sources: () => jsonResponse(sourceList({ greenhouse: true })),
      packSubscription: (method) => {
        if (method === "POST") refreshed = true;
        return jsonResponse({
          ...subscription,
          last_success_at: refreshed ? "2026-12-12T01:00:00Z" : "2026-12-12T00:00:00Z",
        });
      },
    });
    render(<SettingsWorkbench locale="en" />);
    await user.click(await screen.findByRole("tab", { name: "Sources" }));
    const board = await screen.findByDisplayValue("existing, retire");
    await user.clear(board);
    await user.type(board, "existing, manual-draft");
    await user.click(await screen.findByRole("button", { name: "Update now" }));

    await waitFor(() => expect(board).toHaveValue("existing, pack-new, manual-draft"));
    expect(screen.getByRole("checkbox", { name: /Lever/ })).toBeChecked();
    expect(screen.getByDisplayValue("pack-lever")).toBeInTheDocument();
    expect(fetchMock.mock.calls.map(([url]) => String(url))).not.toContain("/api/api/settings");

    await user.click(screen.getByRole("button", { name: /^Save$/ }));
    await waitFor(() => expect(putBodies[0]?.body).toEqual({
      source_boards: { greenhouse: ["existing", "pack-new", "manual-draft"] },
      source_board_baseline: { greenhouse: ["existing", "retire", "pack-new"] },
    }));
  });

  it("keeps a scheduled import when a source toggle saves during a board draft", async () => {
    const user = userEvent.setup();
    const { putBodies } = installFetch({
      settings: () => jsonResponse(userSettings({
        sources: { greenhouse: true, lever: false, ashby: false, remoteok: false },
        source_boards: { greenhouse: ["existing"], lever: [], ashby: [] },
      })),
      sources: () => jsonResponse(sourceList({ greenhouse: true })),
      saveSettings: (patch) => jsonResponse(userSettings({
        sources: { greenhouse: true, lever: true, ashby: false, remoteok: false },
        source_boards: patch.source_boards ?? { greenhouse: ["existing", "pack-new"], lever: [], ashby: [] },
      })),
    });
    render(<SettingsWorkbench locale="en" />);
    await user.click(await screen.findByRole("tab", { name: "Sources" }));
    const board = await screen.findByDisplayValue("existing");
    await user.type(board, ", manual-draft");
    await user.click(screen.getByRole("checkbox", { name: /Lever/ }));
    await waitFor(() => expect(board).toHaveValue("existing, pack-new, manual-draft"));

    await user.click(screen.getByRole("button", { name: /^Save$/ }));
    await waitFor(() => expect(putBodies[1]?.body).toEqual({
      source_boards: { greenhouse: ["existing", "pack-new", "manual-draft"] },
      source_board_baseline: { greenhouse: ["existing", "pack-new"] },
    }));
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
      "Paste Airtable CSV (no key needed). Shared links are unavailable.",
    );
    expect(paste).toHaveValue("");
    await user.type(
      paste,
      "8/12/2026,Engineering,Designer,Acme,design,https://acme.example/1",
    );
    await user.click(screen.getByRole("button", { name: "Import from Airtable" }));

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

  it("test_score_limit_shows_default_20_and_saves_exact_integer_on_blur", async () => {
    const user = userEvent.setup();
    const { putBodies } = installFetch();
    render(<SettingsWorkbench locale="en" />);

    await user.click(await screen.findByRole("tab", { name: "Automation" }));
    const limit = await screen.findByLabelText("Jobs scored per run");
    expect(limit).toHaveValue(20);
    expect(limit).toHaveAttribute("min", "0");
    expect(limit).toHaveAttribute("max", "1000");
    expect(screen.getByText(/0 = all eligible jobs/)).toBeInTheDocument();
    expect(screen.getByText(/never calls a paid model/i)).toBeInTheDocument();
    expect(screen.getByText(/does not turn automatic scoring on or off/i)).toBeInTheDocument();
    expect(putBodies).toHaveLength(0);

    await user.clear(limit);
    await user.type(limit, "50");
    expect(putBodies).toHaveLength(0);
    await user.tab();
    await waitFor(() => expect(screen.getByText("Saved")).toBeInTheDocument());
    expect(putBodies).toHaveLength(1);
    expect(putBodies[0].body).toEqual({ score_limit: 50 });
    expect(putBodies[0].body).not.toHaveProperty("auto_pipeline");
  });

  it("test_score_limit_zero_means_all_eligible_and_invalid_never_writes", async () => {
    const user = userEvent.setup();
    const { putBodies } = installFetch();
    render(<SettingsWorkbench locale="en" />);

    await user.click(await screen.findByRole("tab", { name: "Automation" }));
    const limit = await screen.findByLabelText("Jobs scored per run");

    await user.clear(limit);
    await user.type(limit, "1001");
    await user.tab();
    await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent(/0 to 1000/i));
    expect(putBodies).toHaveLength(0);

    await user.clear(limit);
    await user.type(limit, "0");
    await user.tab();
    await waitFor(() => expect(screen.getByText("Saved")).toBeInTheDocument());
    expect(putBodies).toHaveLength(1);
    expect(putBodies[0].body).toEqual({ score_limit: 0 });
    expect(limit).toHaveValue(0);
  });

  it("test_scoring_status_shows_live_unscored_count_and_skipped_reasons", async () => {
    const user = userEvent.setup();
    installFetch();
    render(<SettingsWorkbench locale="en" />);

    await user.click(await screen.findByRole("tab", { name: "Automation" }));
    const status = await screen.findByTestId("scoring-status");
    expect(status).toHaveTextContent("7");
    expect(status).toHaveTextContent("Unscored jobs waiting");
    expect(status).toHaveTextContent("no_profile: 2");
    expect(status).toHaveTextContent("provider_unpaid: 1");
    // No fabricated progress: nothing claims a sweep is running.
    expect(status.textContent).not.toMatch(/scoring now|in progress|running|% complete/i);
  });

  it("test_scoring_status_error_offers_retry_and_never_fabricates", async () => {
    const user = userEvent.setup();
    let failing = true;
    installFetch({
      scoringStatus: () =>
        failing
          ? Promise.resolve(jsonResponse({ detail: "down" }, 500))
          : Promise.resolve(
              jsonResponse({
                auto_pipeline: true,
                score_limit: 20,
                unscored_backlog: 3,
                last_match: null,
                skipped_reasons: {},
              }),
            ),
    });
    render(<SettingsWorkbench locale="en" />);

    await user.click(await screen.findByRole("tab", { name: "Automation" }));
    const error = await screen.findByTestId("scoring-status-error");
    expect(error).toHaveTextContent("Could not load the scoring status");
    expect(error.textContent).not.toMatch(/unscored jobs waiting/i);

    failing = false;
    await user.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(screen.getByTestId("scoring-status")).toHaveTextContent("3"));
  });

  it("test_score_limit_localizes_ru_and_he_guided_copy", async () => {
    installFetch();
    const { unmount } = render(<SettingsWorkbench locale="ru" />);
    expect(await screen.findByRole("tab", { name: "Автоматизация" })).toBeInTheDocument();
    // Clicking the Automation tab navigates within the same rendered tree.
    const user = userEvent.setup();
    await user.click(screen.getByRole("tab", { name: "Автоматизация" }));
    expect(await screen.findByLabelText("Вакансий с оценкой за запуск")).toBeInTheDocument();
    expect(screen.getByText(/0 = все подходящие вакансии/)).toBeInTheDocument();
    unmount();

    render(<SettingsWorkbench locale="he" />);
    const heUser = userEvent.setup();
    await heUser.click(await screen.findByRole("tab", { name: "אוטומציה" }));
    expect(await screen.findByLabelText("משרות עם ציון בכל הרצה")).toBeInTheDocument();
    expect(screen.getByText(/0 = כל המשרות המתאימות/)).toBeInTheDocument();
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
            settingsBody = userSettings({
              ...settingsBody,
              ...patch,
              sources: {
                ...settingsBody.sources,
                ...((patch.sources as Record<string, boolean> | undefined) ?? {}),
              },
            });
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
      sources: { greenhouse: true },
    });

    await user.click(greenhouse);
    await waitFor(() => expect(putBodies).toHaveLength(2));
    expect(putBodies[1].body).toEqual({
      sources: { greenhouse: false },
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
    const { putBodies, putAborted, maxInFlight, getSettings } = installAutosaveFetch({ putDelayMs: 120 });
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
    expect(putBodies.at(-1)?.body).toEqual({ sources: { greenhouse: false } });
    expect(getSettings().sources).toMatchObject({ greenhouse: false, lever: true });
  });

  it("test_board_tokens_stay_explicit_save_and_never_autosave", async () => {
    const user = userEvent.setup();
    const { putBodies } = installAutosaveFetch();
    render(<SettingsWorkbench locale="en" />);

    await user.click(await screen.findByRole("tab", { name: "Sources" }));
    await user.click(await screen.findByRole("checkbox", { name: /Greenhouse/ }));
    await waitFor(() => expect(putBodies).toHaveLength(1));

    const boards = screen.getByLabelText("Job board IDs");
    await user.type(boards, "acme");
    await user.tab();
    expect(putBodies).toHaveLength(1);

    expect(screen.getByRole("button", { name: "Save" })).toBeEnabled();
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(putBodies).toHaveLength(2));
    expect(putBodies[1].body).toMatchObject({
      source_boards: { greenhouse: ["acme"] },
    });
  });
});

describe("settings workbench local ollama + custom providers", () => {
  async function selectProvider(user: ReturnType<typeof userEvent.setup>, label: string) {
    const trigger = screen.getByLabelText("Provider");
    await user.click(trigger);
    await user.click(await screen.findByRole("option", { name: label }));
  }

  it("test_custom_providers_show_custom_base_url_model_and_key_only", async () => {
    const user = userEvent.setup();
    const { putBodies } = installFetch();
    render(<SettingsWorkbench locale="en" />);
    await screen.findByLabelText("API key");
    expect(screen.queryByLabelText("Custom base URL")).not.toBeInTheDocument();

    await selectProvider(user, "OpenAI compatible (custom)");
    const customUrl = await screen.findByLabelText("Custom base URL");
    await user.type(customUrl, "https://api.example.com/v1");
    const model = screen.getByLabelText("Model");
    await user.clear(model);
    await user.type(model, "custom-model-1");
    const key = screen.getByLabelText("API key");
    await user.type(key, "custom-secret-value");
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(screen.getByText("Saved")).toBeInTheDocument());
    expect(putBodies).toHaveLength(1);
    expect(putBodies[0].body).toMatchObject({
      provider: "openai_compatible",
      custom_base_url: "https://api.example.com/v1",
      model: "custom-model-1",
      api_key: "custom-secret-value",
    });
    expect(document.body.textContent).not.toContain("custom-secret-value");

    await selectProvider(user, "Anthropic compatible (custom)");
    expect(await screen.findByLabelText("Custom base URL")).toBeInTheDocument();
    expect(screen.getByLabelText("API key")).toBeInTheDocument();
  });

  it("test_own_key_and_custom_key_fields_hide_for_local_and_none_and_apple", async () => {
    const user = userEvent.setup();
    installFetch();
    render(<SettingsWorkbench locale="en" />);
    await screen.findByLabelText("API key");

    await selectProvider(user, "Local (Ollama)");
    expect(screen.queryByLabelText("API key")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Custom base URL")).not.toBeInTheDocument();

    await selectProvider(user, "On-device (Apple)");
    expect(screen.queryByLabelText("API key")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Custom base URL")).not.toBeInTheDocument();

    await selectProvider(user, "No model");
    expect(screen.queryByLabelText("API key")).not.toBeInTheDocument();
  });

  it("test_local_pull_uses_the_selected_endpoint_without_saving", async () => {
    const user = userEvent.setup();
    const { putBodies, pullBodies } = installFetch();
    render(<SettingsWorkbench locale="en" />);
    await screen.findByLabelText("API key");
    await selectProvider(user, "Local (Ollama)");
    expect(await screen.findByText(/7.7/)).toBeInTheDocument();
    expect(putBodies).toHaveLength(0);
    expect(pullBodies).toHaveLength(0);
    // Download/consent details are exercised by the shared Local AI suite.
    expect(screen.getByDisplayValue("http://localhost:11434")).toHaveValue("http://localhost:11434");
  });

  it("test_named_cloud_providers_save_exact_configuration_and_isolate_draft_keys", async () => {
    const user = userEvent.setup();
    const { putBodies } = installFetch();
    render(<SettingsWorkbench locale="en" />);
    await screen.findByLabelText("API key");
    await selectProvider(user, "Hugging Face");
    expect(screen.queryByLabelText("Custom base URL")).not.toBeInTheDocument();
    expect(screen.getByLabelText("Model")).toHaveValue("");
    await user.type(screen.getByLabelText("Model"), "team/CaseSensitive:novita");
    await user.type(screen.getByLabelText("API key"), "hf-synthetic-token");
    expect(putBodies).toHaveLength(0);
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(putBodies).toHaveLength(1));
    expect(putBodies[0].body).toEqual({ provider: "huggingface", model: "team/CaseSensitive:novita", reasoning: "off", api_key: "hf-synthetic-token" });
    await selectProvider(user, "Cloudflare Workers AI");
    expect(screen.getByLabelText("API key")).toHaveValue("");
    expect(screen.queryByLabelText("Custom base URL")).not.toBeInTheDocument();
    await user.type(screen.getByLabelText("Cloudflare account ID"), "a".repeat(32));
    await user.type(screen.getByLabelText("Model"), "@cf/meta/llama-3.1-8b-instruct");
    await user.type(screen.getByLabelText("API key"), "cloudflare-synthetic-token");
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(putBodies).toHaveLength(2));
    expect(putBodies[1].body).toEqual({ provider: "cloudflare_workers_ai", model: "@cf/meta/llama-3.1-8b-instruct", cloudflare_account_id: "a".repeat(32), reasoning: "off", api_key: "cloudflare-synthetic-token" });
    expect(document.body.textContent).not.toContain("hf-synthetic-token");
    expect(document.body.textContent).not.toContain("cloudflare-synthetic-token");
  });

  it("test_custom_destination_changes_clear_an_unsaved_key", async () => {
    const user = userEvent.setup();
    installFetch();
    render(<SettingsWorkbench locale="en" />);
    await screen.findByLabelText("API key");
    await selectProvider(user, "OpenAI compatible (custom)");
    await user.type(screen.getByLabelText("Custom base URL"), "https://first.example.test/v1");
    await user.type(screen.getByLabelText("API key"), "first-endpoint-secret");
    await user.clear(screen.getByLabelText("Custom base URL"));
    await user.type(screen.getByLabelText("Custom base URL"), "https://second.example.test/v1");
    expect(screen.getByLabelText("API key")).toHaveValue("");
  });

  it("submits a cleared custom URL explicitly and preserves its validation error", async () => {
    const user = userEvent.setup();
    const { putBodies } = installFetch({
      llm: () => jsonResponse(llmSettings({
        provider: "openai_compatible", model: "custom-model",
        custom_base_url: "https://first.example.test/v1", api_key_configured: true,
      })),
      saveLlm: () => jsonResponse({ detail: "Provide a custom base URL." }, 422),
    });
    render(<SettingsWorkbench locale="en" />);
    const endpoint = await screen.findByLabelText("Custom base URL");
    await user.clear(endpoint);
    await user.click(screen.getByRole("button", { name: "Save" }));
    await screen.findByText("Provide a custom base URL.");
    expect(putBodies).toHaveLength(1);
    expect(putBodies[0].body).toMatchObject({
      provider: "openai_compatible", custom_base_url: "", model: "custom-model",
    });
    expect(putBodies[0].body).not.toHaveProperty("api_key");
    expect(endpoint).toHaveValue("");
    expect(screen.getByLabelText("API key")).toHaveValue("");
  });
});


describe("registry board metadata", () => {
  it.each([
    [503, 200], [409, 200], [200, 503], [200, 409],
  ])("rebases pending source toggles and keeps the draft across %i then %i", async (first, second) => {
    const user = userEvent.setup();
    const replies: ((response: Response) => void)[] = [];
    const boards = { greenhouse: ["saved"], lever: ["retained"] };
    const { putBodies } = installFetch({
      sources: () => jsonResponse(sourceList({ greenhouse: true })),
      settings: () => jsonResponse(userSettings({ sources: { greenhouse: true, lever: false }, source_boards: boards })),
      saveSettings: () => new Promise<Response>((resolve) => replies.push(resolve)),
    });
    render(<SettingsWorkbench locale="en" />);
    await user.click(await screen.findByRole("tab", { name: "Sources" }));
    const fetch = screen.getByRole("button", { name: "Fetch now" });
    const greenhouse = screen.getByRole("checkbox", { name: /Greenhouse/ });
    const lever = screen.getByRole("checkbox", { name: /Lever/ });
    const editor = screen.getByLabelText("Job board IDs");
    await user.type(editor, ", draft");
    await user.click(greenhouse);
    await user.click(lever);
    await waitFor(() => expect(replies).toHaveLength(1));
    expect(fetch).toBeDisabled();
    replies[0](first === 200
      ? jsonResponse(userSettings({ sources: { greenhouse: false, lever: false }, source_boards: boards }))
      : jsonResponse({}, first));
    await waitFor(() => expect(replies).toHaveLength(2));
    expect(lever).toBeChecked();
    expect(fetch).toBeDisabled();
    replies[1](second === 200
      ? jsonResponse(userSettings({ sources: { greenhouse: true, lever: true }, source_boards: boards }))
      : jsonResponse({}, second));
    await waitFor(() => expect(screen.getByRole("button", { name: "Revert changes" })).toBeEnabled());
    expect(putBodies.map((call) => call.body)).toEqual([{ sources: { greenhouse: false } }, { sources: { lever: true } }]);
    expect(editor).toHaveValue("saved, draft");
    expect(fetch).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "Revert changes" }));
    if (second === 200) {
      expect(greenhouse).toBeChecked();
      expect(lever).toBeChecked();
      expect(fetch).toBeEnabled();
    } else {
      expect(greenhouse).not.toBeChecked();
      expect(lever).not.toBeChecked();
      expect(fetch).toBeDisabled();
    }
  });

  it("blocks Fetch during editing, an outstanding PUT, and an unconfirmed write", async () => {
    const user = userEvent.setup();
    let finish!: (response: Response) => void;
    const writing = new Promise<Response>((resolve) => { finish = resolve; });
    const { fetchMock, putBodies } = installFetch({
      sources: () => jsonResponse(sourceList({ greenhouse: true })),
      settings: () => jsonResponse(userSettings({ sources: { greenhouse: true }, source_boards: { greenhouse: ["saved"] } })),
      saveSettings: () => writing,
    });
    render(<SettingsWorkbench locale="en" />);
    await user.click(await screen.findByRole("tab", { name: "Sources" }));
    const fetch = screen.getByRole("button", { name: "Fetch now" });
    const boards = screen.getByLabelText("Job board IDs");
    expect(fetch).toBeEnabled();
    await user.type(boards, ", draft");
    expect(fetch).toBeDisabled();
    await user.click(fetch);
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(putBodies).toHaveLength(1));
    await user.clear(boards);
    await user.type(boards, "saved");
    expect(fetch).toBeDisabled();
    finish(jsonResponse({}, 503));
    await screen.findByText(/Reload to confirm saved sources/);
    expect(fetch).toBeDisabled();
    expect(fetchMock.mock.calls.some(([url]) => String(url).includes("/ingest/"))).toBe(false);
  });

  it.each([
    { label: "empty", retained: [] },
    { label: "with retained boards", retained: ["fictional-retained"] },
  ])("shows saved boards after reopening an off provider that started $label", async ({ retained }) => {
    const user = userEvent.setup();
    let persisted = retained;
    const { fetchMock, putBodies } = installFetch({
      settings: () => jsonResponse(userSettings({
        sources: { greenhouse: false },
        source_boards: { greenhouse: persisted },
      })),
      saveSettings: (patch) => {
        persisted = (patch.source_boards as { greenhouse: string[] }).greenhouse;
        return jsonResponse(userSettings({
          sources: { greenhouse: false },
          source_boards: { greenhouse: persisted },
        }));
      },
    });
    const view = render(<SettingsWorkbench locale="en" />);
    await user.click(await screen.findByRole("tab", { name: "Sources" }));
    const file = new File([JSON.stringify({ format: "hireex.local-registry.v1", entries: [{
      name: "Fictional New Board", provider: "greenhouse", region: "us", board: "fictional-new", kind: "candidate",
    }] })], "fictional.json", { type: "application/json" });
    await user.upload(await screen.findByLabelText("Open local catalog (.json)"), file);
    await user.click(await screen.findByRole("checkbox", { name: /Fictional New Board/ }));
    await user.click(screen.getByRole("button", { name: "Add to settings draft (1)" }));
    expect(screen.getByLabelText("Job board IDs")).toHaveValue([...retained, "fictional-new"].join(", "));
    expect(putBodies).toHaveLength(0);
    await user.click(screen.getByRole("button", { name: /^Save$/ }));
    const expected = [...retained, "fictional-new"];
    await waitFor(() => expect(putBodies).toEqual([{ url: "/api/settings", body: {
      source_boards: { greenhouse: expected },
      source_board_baseline: { greenhouse: retained },
    } }]));
    await waitFor(() => expect(screen.queryByRole("button", { name: /^Save$/ })).not.toBeInTheDocument());
    expect(screen.queryByText(registryCopy.en.staged)).not.toBeInTheDocument();

    view.unmount();
    render(<SettingsWorkbench locale="en" />);
    await user.click(await screen.findByRole("tab", { name: "Sources" }));
    expect(await screen.findByRole("checkbox", { name: /Greenhouse/ })).not.toBeChecked();
    const saved = await screen.findByRole("list", { name: "Saved boards" });
    expect(within(saved).getAllByRole("listitem").map((item) => item.querySelector("bdi")?.textContent)).toEqual(expected);
    expect(screen.queryByLabelText("Job board IDs")).not.toBeInTheDocument();
    expect(putBodies).toHaveLength(1);
    expect(fetchMock.mock.calls.some(([url, init]) => /\/ingest\//.test(String(url)) || init?.method === "POST")).toBe(false);
  });

  it("reviews a catalog draft while its provider stays off and commits only through ordinary Save", async () => {
    const user = userEvent.setup();
    const { fetchMock, putBodies } = installFetch({
      sources: () => jsonResponse(sourceList({ lever: true })),
      settings: () => jsonResponse(userSettings({
        sources: { greenhouse: false, lever: true, ashby: false, remoteok: false },
        source_boards: { greenhouse: ["saved-greenhouse"], lever: ["saved-lever"], ashby: [] },
      })),
    });
    render(<SettingsWorkbench locale="en" />);
    await user.click(await screen.findByRole("tab", { name: "Sources" }));
    const sourceToggle = screen.getByRole("checkbox", { name: /Greenhouse/ });
    const manualLever = screen.getByLabelText("Job board IDs");
    await user.type(manualLever, ", manual-lever");
    const fixture = new File([JSON.stringify({ format: "hireex.local-registry.v1", entries: [
      { name: "Fictional Juniper", provider: "greenhouse", region: "us", board: "fictional-juniper", kind: "candidate" },
      { name: "Fictional Maple", provider: "greenhouse", region: "us", board: "fictional-maple", kind: "candidate" },
    ] })], "local.json", { type: "application/json" });
    await user.upload(await screen.findByLabelText("Open local catalog (.json)"), fixture);
    const stage = async (name: RegExp) => {
      await user.click(await screen.findByRole("checkbox", { name }));
      await user.click(screen.getByRole("button", { name: "Add to settings draft (1)" }));
    };
    await stage(/Fictional Juniper/);
    expect(screen.getByText(registryCopy.en.staged)).toBeVisible();
    expect(sourceToggle).not.toBeChecked();
    expect(putBodies).toHaveLength(0);
    const greenhouseDraft = screen.getAllByLabelText("Job board IDs").find((el) => el.id === "boards-greenhouse")!;
    expect(greenhouseDraft).toHaveValue("saved-greenhouse, fictional-juniper");
    await waitFor(() => expect(greenhouseDraft).toHaveFocus());
    expect(manualLever).toHaveValue("saved-lever, manual-lever");
    await user.type(greenhouseDraft, ", manual-greenhouse");
    await stage(/Fictional Maple/);
    expect(greenhouseDraft).toHaveValue("saved-greenhouse, fictional-juniper, manual-greenhouse, fictional-maple");
    expect(putBodies).toHaveLength(0);
    await user.click(screen.getByRole("button", { name: "Revert changes" }));
    expect(putBodies).toHaveLength(0);
    expect(screen.queryByRole("button", { name: /^Save$/ })).not.toBeInTheDocument();
    expect(screen.queryByText(registryCopy.en.staged)).not.toBeInTheDocument();
    expect(screen.getByLabelText("Job board IDs")).toHaveValue("saved-lever");
    await stage(/Fictional Juniper/);
    await user.click(screen.getByRole("button", { name: /^Save$/ }));
    await waitFor(() => expect(putBodies).toEqual([{ url: "/api/settings", body: {
      source_boards: { greenhouse: ["saved-greenhouse", "fictional-juniper"] },
      source_board_baseline: { greenhouse: ["saved-greenhouse"] },
    } }]));
    expect(sourceToggle).not.toBeChecked();
    expect(fetchMock.mock.calls.some(([url, init]) => /company-pack|\/ingest\//.test(String(url)) || init?.method === "POST")).toBe(false);
  });

  it.each([
    { token: "fictional-saved", leverEdited: false, pending: false },
    { token: "fictional-saved", leverEdited: true, pending: false },
    { token: "Fictional-Saved", leverEdited: false, pending: true },
    { token: "Fictional-Saved", leverEdited: true, pending: true },
  ])("tracks catalog restoration of $token when Lever edit is $leverEdited", async ({ token, leverEdited, pending }) => {
    const user = userEvent.setup();
    const sources = { greenhouse: true, lever: true };
    const { putBodies } = installFetch({
      sources: () => jsonResponse(sourceList(sources)),
      settings: () => jsonResponse(userSettings({
        sources,
        source_boards: { greenhouse: ["fictional-saved"], lever: ["fictional-lever"] },
      })),
    });
    render(<SettingsWorkbench locale="en" />);
    await user.click(await screen.findByRole("tab", { name: "Sources" }));
    const editors = screen.getAllByLabelText("Job board IDs");
    const greenhouse = editors.find((el) => el.id === "boards-greenhouse")!;
    const lever = editors.find((el) => el.id === "boards-lever")!;
    const save = () => screen.queryByRole("button", { name: /^Save$/ });
    const revert = () => screen.queryByRole("button", { name: "Revert changes" });
    const hint = () => screen.queryByText(registryCopy.en.staged);
    expect(greenhouse).toHaveValue("fictional-saved");
    expect(save()).not.toBeInTheDocument();
    if (leverEdited) await user.type(lever, ", fictional-manual");
    await user.clear(greenhouse);
    expect(save()).toBeVisible();

    const file = new File([JSON.stringify({ format: "hireex.local-registry.v1", entries: [{
      name: "Fictional Restore", provider: "greenhouse", region: "us", board: token, kind: "candidate",
    }] })], "fictional.json", { type: "application/json" });
    await user.upload(await screen.findByLabelText(registryCopy.en.file), file);
    await user.click(await screen.findByRole("checkbox", { name: /Fictional Restore/ }));
    await user.click(screen.getByRole("button", { name: "Add to settings draft (1)" }));

    expect(greenhouse).toHaveValue(token);
    expect(lever).toHaveValue(leverEdited ? "fictional-lever, fictional-manual" : "fictional-lever");
    expect(screen.getByRole("checkbox", { name: /Greenhouse/ })).toBeChecked();
    expect(screen.getByRole("searchbox", { name: registryCopy.en.search })).toBeVisible();
    expect(putBodies).toHaveLength(0);
    expect(Boolean(save())).toBe(pending || leverEdited);
    expect(Boolean(revert())).toBe(pending || leverEdited);

    const mountedHint = hint();
    if (leverEdited && !pending) {
      await user.click(save()!);
      await waitFor(() => expect(putBodies).toEqual([{ url: "/api/settings", body: {
        source_boards: { lever: ["fictional-lever", "fictional-manual"] },
        source_board_baseline: { lever: ["fictional-lever"] },
      } }]));
    }
    if (pending) expect(mountedHint).toBeVisible();
    else expect(mountedHint).toBeNull();
  });

  it("keeps the catalog hint after failed Save and clears it when the staged token is removed", async () => {
    const user = userEvent.setup();
    const { putBodies } = installFetch({
      sources: () => jsonResponse(sourceList({ greenhouse: true, lever: true })),
      settings: () => jsonResponse(userSettings({
        sources: { greenhouse: true, lever: true },
        source_boards: { greenhouse: ["fictional-saved"], lever: ["fictional-lever"] },
      })),
      saveSettings: () => jsonResponse({ detail: "Fictional failed save" }, 503),
    });
    render(<SettingsWorkbench locale="en" />);
    await user.click(await screen.findByRole("tab", { name: "Sources" }));
    const file = new File([JSON.stringify({ format: "hireex.local-registry.v1", entries: [{
      name: "Fictional Pending", provider: "greenhouse", region: "us", board: "fictional-pending", kind: "candidate",
    }] })], "fictional.json", { type: "application/json" });
    await user.upload(await screen.findByLabelText(registryCopy.en.file), file);
    await user.click(await screen.findByRole("checkbox", { name: /Fictional Pending/ }));
    await user.click(screen.getByRole("button", { name: "Add to settings draft (1)" }));
    const editors = screen.getAllByLabelText("Job board IDs");
    const greenhouse = editors.find((el) => el.id === "boards-greenhouse")!;
    const lever = editors.find((el) => el.id === "boards-lever")!;
    await user.type(lever, ", fictional-manual");
    await user.click(screen.getByRole("button", { name: /^Save$/ }));
    await screen.findByText("Could not save. Check the connection and retry.");
    expect(screen.getByText(registryCopy.en.staged)).toBeVisible();
    expect(putBodies).toHaveLength(1);

    await user.clear(greenhouse);
    await user.type(greenhouse, "fictional-saved");
    expect(lever).toHaveValue("fictional-lever, fictional-manual");
    expect(screen.getByRole("button", { name: /^Save$/ })).toBeEnabled();
    expect(screen.queryByText(registryCopy.en.staged)).not.toBeInTheDocument();
    await user.type(greenhouse, ", fictional-pending");
    expect(screen.queryByText(registryCopy.en.staged)).not.toBeInTheDocument();
    expect(putBodies).toHaveLength(1);
  });

  it("rebases a distinct case variant alongside manual, feed and concurrent boards", async () => {
    const user = userEvent.setup();
    const savedFeed = "https://fixture.invalid/Original";
    const manualFeed = "https://fixture.invalid/Manual";
    const concurrentFeed = "https://fixture.invalid/manual";
    const flags = { greenhouse: false, fixturefeed: true };
    let conflict = false;
    const latestBoards = {
      greenhouse: ["saved", "fictional-juniper", "concurrent-board"],
      fixturefeed: [savedFeed, concurrentFeed],
    };
    const { putBodies } = installFetch({
      sources: () => jsonResponse([...sourceList(), {
        id: "fixturefeed", label: "Fictional Feed", available: true, enabled: true, board_kind: "feed",
      }]),
      settings: () => jsonResponse(userSettings({ sources: flags, source_boards: conflict ? latestBoards : {
        greenhouse: ["saved"], fixturefeed: [savedFeed],
      } })),
      saveSettings: (patch) => {
        if (conflict) return jsonResponse(userSettings({ sources: flags, source_boards: patch.source_boards }));
        conflict = true;
        return jsonResponse({ detail: "Fictional settings conflict" }, 409);
      },
    });
    render(<SettingsWorkbench locale="en" />);
    await user.click(await screen.findByRole("tab", { name: "Sources" }));
    const file = new File([JSON.stringify({ format: "hireex.local-registry.v1", entries: [{
      name: "Fictional Juniper", provider: "greenhouse", region: "us", board: "Fictional-Juniper", kind: "candidate",
    }] })], "fictional.json", { type: "application/json" });
    await user.upload(await screen.findByLabelText("Open local catalog (.json)"), file);
    await user.click(await screen.findByRole("checkbox", { name: /Fictional Juniper/ }));
    await user.click(screen.getByRole("button", { name: "Add to settings draft (1)" }));
    const greenhouse = screen.getAllByLabelText("Job board IDs").find((el) => el.id === "boards-greenhouse")!;
    const feed = screen.getByLabelText("HTTPS feed URLs");
    await user.type(greenhouse, ", manual-local");
    await user.type(feed, `{Enter}${manualFeed}`);
    expect(putBodies).toHaveLength(0);
    await user.click(screen.getByRole("button", { name: /^Save$/ }));
    await screen.findByText("Fictional settings conflict");
    expect(greenhouse).toHaveValue("saved, fictional-juniper, concurrent-board, Fictional-Juniper, manual-local");
    expect(screen.getByText(registryCopy.en.staged)).toBeVisible();
    expect(feed).toHaveValue([savedFeed, concurrentFeed, manualFeed].join("\n"));
    expect(screen.getByRole("checkbox", { name: /Greenhouse/ })).not.toBeChecked();
    expect(putBodies).toHaveLength(1);
    await user.click(screen.getByRole("button", { name: /^Save$/ }));
    await waitFor(() => expect(putBodies[1]?.body).toEqual({
      source_boards: {
        greenhouse: [...latestBoards.greenhouse, "Fictional-Juniper", "manual-local"],
        fixturefeed: [...latestBoards.fixturefeed, manualFeed],
      },
      source_board_baseline: latestBoards,
    }));
    await waitFor(() => expect(screen.queryByText(registryCopy.en.staged)).not.toBeInTheDocument());
  });

  it("preserves comma-bearing feed URLs across unrelated slug saves and feed edits", async () => {
    const user = userEvent.setup();
    const feeds = [
      "https://feed.example.test/jobs.json?tags=python,platform",
      "https://second.example.test/jobs.json",
    ];
    let persistedBoards: Record<string, string[]> = { newats: ["oldteam"], teamfeed: feeds };
    const settings = () => userSettings({
      sources: { newats: true, teamfeed: true }, source_boards: persistedBoards,
    });
    const { putBodies } = installFetch({
      settings: () => jsonResponse(settings()),
      saveSettings: (patch) => {
        persistedBoards = {
          ...persistedBoards, ...(patch.source_boards as Record<string, string[]>),
        };
        return jsonResponse(settings());
      },
      sources: () => jsonResponse([
        { id: "newats", label: "New ATS", available: true, enabled: true, board_kind: "slug", slug_pattern: "[a-z]+" },
        { id: "teamfeed", label: "Team feed", available: true, enabled: true, board_kind: "feed", slug_pattern: null },
      ]),
    });
    render(<SettingsWorkbench locale="en" />);
    await user.click(await screen.findByRole("tab", { name: "Sources" }));
    const feed = document.getElementById("boards-teamfeed")!;
    expect(feed.tagName).toBe("TEXTAREA");
    expect(feed).toHaveValue(feeds.join("\n"));
    const slug = screen.getByDisplayValue("oldteam");
    await user.clear(slug);
    await user.type(slug, "newteam,otherteam");
    expect(screen.queryByTestId("boards-error-teamfeed")).not.toBeInTheDocument();
    const save = screen.getByRole("button", { name: "Save" });
    expect(save).toBeEnabled();
    await user.click(save);
    await waitFor(() => expect(putBodies).toHaveLength(1));
    expect(putBodies[0].body.source_boards).toEqual({ newats: ["newteam", "otherteam"] });
    expect(persistedBoards.teamfeed).toEqual(feeds);
    await waitFor(() => expect(feed).toHaveValue(feeds.join("\n")));

    const changedFeeds = [...feeds, "https://third.example.test/jobs.json?tags=ai,data"];
    await user.clear(feed);
    await user.type(feed, changedFeeds.join("\n"));
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(putBodies).toHaveLength(2));
    expect(putBodies[1].body.source_boards).toEqual({ teamfeed: changedFeeds });
    expect(persistedBoards.teamfeed).toEqual(changedFeeds);
    await waitFor(() => expect(feed).toHaveValue(changedFeeds.join("\n")));
  });

  it("edits registered slug and feed boards without erasing omitted boards", async () => {
    const user = userEvent.setup();
    const settings = userSettings({
      sources: { greenhouse: false, newats: true, teamfeed: true },
      source_boards: { greenhouse: ["preserve-me"], newats: ["oldteam"], teamfeed: ["https://feed.example.test/jobs.json"] },
    });
    const { putBodies } = installFetch({
      settings: () => jsonResponse(settings),
      sources: () => jsonResponse([
        { id: "greenhouse", label: "Greenhouse", available: true, enabled: false, board_kind: "slug", slug_pattern: "[a-z-]+" },
        { id: "newats", label: "New ATS", available: true, enabled: true, board_kind: "slug", slug_pattern: "[a-z]+" },
        { id: "teamfeed", label: "Team feed", available: true, enabled: true, board_kind: "feed", slug_pattern: null },
      ]),
    });
    render(<SettingsWorkbench locale="en" />);
    await user.click(await screen.findByRole("tab", { name: "Sources" }));
    const board = screen.getByDisplayValue("oldteam");
    const feed = screen.getByDisplayValue("https://feed.example.test/jobs.json");
    await user.clear(board);
    await user.type(board, "newteam");
    await user.clear(feed);
    await user.type(feed, "https://feed.example.test/new.json");
    expect(putBodies).toHaveLength(0);
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(putBodies).toHaveLength(1));
    expect(putBodies[0].body.source_boards).toEqual({ newats: ["newteam"], teamfeed: ["https://feed.example.test/new.json"] });
    expect(putBodies[0].body.source_boards).not.toHaveProperty("greenhouse");
  });
});

describe("off-source board removal", () => {
  it.each([
    ["en", "Sources", "Remove", "Job board IDs", "HTTPS feed URLs", "Save", "Revert changes"],
    ["ru", "Источники", "Удалить", "Идентификаторы досок вакансий", "HTTPS-адреса лент", "Сохранить", "Отменить изменения"],
    ["he", "מקורות", "הסרה", "מזהי לוחות משרות", "כתובות HTTPS של פידים", "שמור", "בטל שינויים"],
  ] as const)("stages removal, reverts and saves without enabling in %s", async (locale, tab, remove, ids, feeds, save, revert) => {
    const user = userEvent.setup();
    const boards = ["Fixture", "fixture"];
    const feed = "https://fixture.invalid/a,b";
    const { fetchMock, putBodies } = installFetch({
      sources: () => jsonResponse([...sourceList(), {
        id: "fixturefeed", label: "Fixture Feed", available: true, enabled: false, board_kind: "feed",
      }]),
      settings: () => jsonResponse(userSettings({
        sources: { greenhouse: false, fixturefeed: false },
        source_boards: { greenhouse: boards, fixturefeed: [feed] },
      })),
    });
    render(<SettingsWorkbench locale={locale} />);
    await user.click(await screen.findByRole("tab", { name: tab }));
    const local = registryCopy[locale];
    const pack = packCopy[locale];
    expect(await screen.findByText(local.hint)).toBeVisible();
    expect(screen.getByText(pack.hint)).toBeVisible();
    expect(screen.getByLabelText(local.file)).toHaveAccessibleDescription(local.hint);
    expect(screen.getByLabelText(pack.file)).toHaveAccessibleDescription(pack.hint);
    expect(screen.getByRole("button", { name: pack.review })).toHaveAccessibleDescription(pack.hint);
    const removeBoard = () => screen.findByRole("button", { name: remove + " Fixture" });
    const toggle = () => screen.getByRole("checkbox", { name: /Greenhouse/ });
    await user.click(await removeBoard());
    expect(screen.getByLabelText(ids)).toHaveValue("fixture");
    expect(screen.getByLabelText(pack.file)).toBeDisabled();
    expect(toggle()).not.toBeChecked();
    await user.click(screen.getByRole("button", { name: revert }));
    expect(document.activeElement).toHaveAttribute("role", "heading");
    await user.tab();
    expect(toggle()).toHaveFocus();
    await user.click(await removeBoard());
    await user.click(screen.getByRole("button", { name: remove + " " + feed }));
    expect(screen.getByLabelText(feeds)).toHaveValue("");
    expect(putBodies).toHaveLength(0);
    await user.click(screen.getByRole("button", { name: save }));
    await waitFor(() => expect(putBodies).toEqual([{ url: "/api/settings", body: {
      source_boards: { greenhouse: ["fixture"], fixturefeed: [] },
      source_board_baseline: { greenhouse: boards, fixturefeed: [feed] },
    } }]));
    expect(await screen.findByRole("button", { name: remove + " fixture" })).toBeVisible();
    expect(toggle()).not.toBeChecked();
    expect(fetchMock.mock.calls.filter(([, init]) => (init?.method ?? "GET") !== "GET")).toHaveLength(1);
  });
});
