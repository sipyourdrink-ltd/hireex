import { createElement } from "react";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import startCopy from "@/messages/lanes/onboarding-path.json";
import wave3Copy from "@/messages/lanes/wave3.json";

const routerMock = vi.hoisted(() => ({ push: vi.fn(), replace: vi.fn() }));

vi.mock("next/navigation", () => ({
  usePathname: () => "/",
  useRouter: () => routerMock,
}));
vi.mock("next/link", () => ({
  default: ({
    href,
    children,
    ...props
  }: {
    href: string;
    children: React.ReactNode;
  }) => createElement("a", { href, ...props }, children),
}));
vi.mock("@/lib/use-experience", () => ({
  useExperience: () => ({
    mode: "standard",
    status: "ready",
    isLoading: false,
    isError: false,
    error: false,
    setExperienceMode: async () => true,
    retry: async () => undefined,
  }),
}));

vi.mock("@/components/app-shell", () => ({
  AppShell: ({ children }: { children: React.ReactNode }) => createElement("main", null, children),
}));
vi.mock("@/lib/account", () => ({
  useAccount: () => ({ user: null, status: "ready" }),
}));

import Onboarding from "@/components/onboarding";

function jsonResponse(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json" },
  });
}

function profile(overrides: Record<string, unknown> = {}) {
  return {
    full_name: "Ada Lovelace",
    headline: "Platform Engineer",
    seniority: null,
    role_titles: ["Platform Engineer"],
    locations: ["Tel Aviv"],
    work_modes: ["remote"],
    skills: ["TypeScript"],
    summary: "Builds reliable platforms.",
    salary: { minimum: 100, maximum: 120, currency: "USD", period: "month" },
    equity: null,
    dealbreakers: [],
    ...overrides,
  };
}

function onboardingStatus(overrides: Record<string, unknown> = {}) {
  return {
    initialized: false,
    ready: false,
    needs_onboarding: true,
    sample_data: false,
    sample_profile: null,
    draft: {
      current_step: "profile",
      files: [],
      extracted: profile(),
      profile_version: 1,
      paste_text: "",
      completed_steps: [],
      skipped_steps: [],
      llm_provider: null,
      llm_model: null,
      provider_selected: false,
      sources: {},
      extraction_status: "ok",
      recovery: [],
      errors: [],
    },
    recovery: [],
    profile: profile(),
    profile_version: 1,
    settings: {
      auto_pipeline: false,
      sources: { greenhouse: false, lever: false, ashby: false, remoteok: false },
      onboarding: {
        initialized: false,
        completed_steps: [],
        skipped_steps: [],
        llm_provider: null,
        llm_model: null,
      },
    },
    ...overrides,
  };
}

function installFetch(
  initial = onboardingStatus(),
  onCommit?: (body: Record<string, unknown>) => Response | undefined,
) {
  const commitBodies: Record<string, unknown>[] = [];
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (url.endsWith("/api/demo/status")) return Promise.resolve(jsonResponse({}, 404));
    const method = init?.method ?? "GET";
    if (url.endsWith("/api/account")) {
      return Promise.resolve(jsonResponse({ role: "owner", id: "u1" }));
    }
    if (url.endsWith("/api/healthz")) {
      return Promise.resolve(jsonResponse({ ok: true }));
    }
    if (url.endsWith("/api/settings")) {
      return Promise.resolve(jsonResponse({ experience_mode: "standard" }));
    }
    if (url.endsWith("/api/onboarding/draft")) {
      if (method === "GET" || method === undefined) {
        return Promise.resolve(jsonResponse(initial));
      }
    }
    if (url.endsWith("/api/onboarding/commit")) {
      const body = JSON.parse(String(init?.body)) as Record<string, unknown>;
      commitBodies.push(body);
      const response = onCommit?.(body);
      if (response) return response;
      return Promise.resolve(
        jsonResponse(
          onboardingStatus({
            ...initial,
            draft: {
              current_step: "profile",
              files: [],
              extracted: profile(),
              profile_version: 2,
              paste_text: "",
              completed_steps: [],
              skipped_steps: [],
              llm_provider: null,
              llm_model: null,
              provider_selected: false,
              sources: {},
              extraction_status: "ok",
              recovery: [],
              errors: [],
            },
            profile_version: 2,
          }),
        ),
      );
    }
    return Promise.resolve(jsonResponse({ ok: true }));
  });
  vi.stubGlobal("fetch", fetchMock);
  return { fetchMock, commitBodies };
}

beforeEach(() => {
  localStorage.clear();
  vi.clearAllMocks();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("onboarding review direct editing", () => {
  it("finishes a first search setup in manual mode with one source and no model", async () => {
    const initial = onboardingStatus({ draft: null, profile: null, profile_version: null });
    const { commitBodies } = installFetch(initial);
    const user = userEvent.setup();
    render(createElement(Onboarding, { locale: "en" }));
    await user.click(await screen.findByRole("button", { name: "Enter details by hand instead" }));
    await user.type(screen.getByRole("textbox", { name: /Target roles Separate/ }), "Engineer");
    await user.click(screen.getByRole("button", { name: "Looks right, continue" }));
    await user.click(await screen.findByRole("checkbox", { name: "Remote OK" }));
    expect(screen.getByRole("combobox", { name: "Search mode" })).toHaveValue("manual");
    await user.selectOptions(screen.getByRole("combobox", { name: "AI provider" }), "none");
    await user.click(screen.getByRole("button", { name: "Finish" }));

    expect(commitBodies.at(-1)).toMatchObject({
      complete: true, sources: { remoteok: true }, provider: "none", search_mode: "manual",
    });
    for (const draft of commitBodies.filter((body) => !body.complete)) {
      expect(draft).not.toHaveProperty("search_mode");
    }
  });

  it.each([
    ["en", "Search mode", "Search manually", "Auto (scheduled search)"],
    ["ru", "Режим поиска", "Ручной поиск", "Авто (по расписанию)"],
    ["he", "אופן החיפוש", "חיפוש ידני", "חיפוש אוטומטי לפי לוח זמנים"],
  ] as const)("offers scheduled search only with a selected source in %s", async (locale, label, manual, auto) => {
    installFetch();
    const user = userEvent.setup();
    render(createElement(Onboarding, { locale }));
    await user.click(await screen.findByRole("button", { name: wave3Copy[locale]["wave3.looksRight"] }));
    const picker = await screen.findByRole("combobox", { name: label });
    expect(picker).toHaveDisplayValue(manual);
    const option = screen.getByRole("option", { name: auto });
    expect(option).toBeDisabled();
    const source = screen.getByRole("checkbox", { name: "Remote OK" });
    await user.click(source);
    expect(option).toBeEnabled();
    await user.selectOptions(picker, "auto");
    await user.click(source);
    expect(picker).toHaveValue("manual");
    await user.click(source);
    expect(picker).toHaveValue("manual");
  });

  it("retries an explicit Auto choice with the version saved before a schedule failure", async () => {
    let failed = false;
    const { commitBodies } = installFetch(onboardingStatus(), (body) => {
      if (!body.complete || failed) return;
      failed = true;
      return jsonResponse({ detail: { error: "onboarding_schedule_pending", profile_version: 3 } }, 503);
    });
    const user = userEvent.setup();
    render(createElement(Onboarding, { locale: "en" }));
    await user.click(await screen.findByRole("button", { name: "Looks right, continue" }));
    await user.click(await screen.findByRole("checkbox", { name: "Remote OK" }));
    const picker = screen.getByRole("combobox", { name: "Search mode" });
    expect(picker).toHaveAccessibleDescription(/as soon as you finish.*daily by default/i);
    await user.selectOptions(picker, "auto");
    await user.selectOptions(screen.getByRole("combobox", { name: "AI provider" }), "none");
    await user.click(screen.getByRole("button", { name: "Finish" }));
    expect(await screen.findByTestId("onboarding-pending")).toHaveTextContent(/search schedule/i);
    expect(routerMock.replace).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Retry save" }));
    const finishes = commitBodies.filter((body) => body.complete);
    expect(finishes).toHaveLength(2);
    expect(finishes[0].search_mode).toBe("auto");
    expect(finishes[1]).toEqual({ ...finishes[0], expected_profile_version: 3 });
    expect(routerMock.replace).toHaveBeenCalledWith("/");
  });

  it.each([false, true])("keeps the search settings on profile edits when Auto is %s", async (enabled) => {
    const initial = onboardingStatus({ initialized: true, needs_onboarding: false, draft: null });
    initial.settings.auto_pipeline = enabled;
    initial.settings.sources.remoteok = true;
    initial.settings.onboarding.initialized = true;
    const { commitBodies } = installFetch(initial);
    const user = userEvent.setup();
    render(createElement(Onboarding, { locale: "en" }));
    await user.click(await screen.findByRole("button", { name: "Edit profile and sources" }));
    await user.type(screen.getByRole("textbox", { name: /Target roles Separate/ }), ", Engineer");
    await user.click(screen.getByRole("button", { name: "Looks right, continue" }));
    expect(await screen.findByRole("combobox", { name: "Search mode" })).toHaveValue("keep");
    await user.click(screen.getByRole("button", { name: "Finish" }));
    expect(commitBodies.at(-1)).toMatchObject({ complete: true, search_mode: "keep" });
  });

  it.each(["auto", "manual", "keep"] as const)("honors %s after editing a skipped setup", async (mode) => {
    const defaults = onboardingStatus();
    const skipped = ["profile", "sources", "ai"];
    const initial = onboardingStatus({
      initialized: true, needs_onboarding: false, sample_data: true, sample_profile: profile(),
      draft: null, profile: null, profile_version: null,
      settings: {
        ...defaults.settings,
        auto_pipeline: mode === "manual",
        onboarding: { ...defaults.settings.onboarding, initialized: true, skipped_steps: skipped },
      },
    });
    const { commitBodies } = installFetch(initial, (body) => {
      if (!body.complete) {
        return jsonResponse({ ...initial, draft: { ...defaults.draft, skipped_steps: skipped } });
      }
    });
    const user = userEvent.setup();
    render(createElement(Onboarding, { locale: "en" }));
    await user.click(await screen.findByRole("button", { name: "Edit profile and sources" }));
    await user.type(screen.getByRole("textbox", { name: /Target roles Separate/ }), ", Engineer");
    await user.click(screen.getByRole("button", { name: "Looks right, continue" }));
    const picker = await screen.findByRole("combobox", { name: "Search mode" });
    expect(picker).toHaveValue("keep");
    if (mode === "auto") {
      const before = commitBodies.length;
      await user.click(screen.getByRole("checkbox", { name: "Remote OK" }));
      expect(screen.getByRole("option", { name: "Auto (scheduled search)" })).toBeEnabled();
      await waitFor(() => expect(commitBodies.length).toBeGreaterThan(before), { timeout: 2000 });
      expect(commitBodies.at(-1)).toMatchObject({ complete: false, sources: { remoteok: true } });
      expect(commitBodies.at(-1)?.skipped_steps).not.toContain("sources");
      expect(screen.getByRole("option", { name: "Auto (scheduled search)" })).toBeEnabled();
    }
    if (mode !== "keep") await user.selectOptions(picker, mode);
    await user.click(screen.getByRole("button", { name: "Finish" }));
    const finish = commitBodies.at(-1);
    expect(finish).toMatchObject({ complete: true, search_mode: mode });
    if (mode === "auto") {
      expect(finish).toMatchObject({ sources: { remoteok: true } });
      expect(finish?.skipped_steps).not.toContain("sources");
    } else {
      expect(finish).not.toHaveProperty("sources");
      expect(finish?.skipped_steps).toContain("sources");
    }
  });

  it.each(["keep", "auto", "skipped"] as const)("resumes a source draft after Skip All and reload (%s)", async (choice) => {
    const defaults = onboardingStatus();
    const initial = onboardingStatus({
      initialized: true, needs_onboarding: false, sample_data: true, sample_profile: profile(),
      profile: null, profile_version: null, draft: null,
      settings: {
        ...defaults.settings,
        onboarding: {
          ...defaults.settings.onboarding,
          initialized: true, skipped_steps: ["profile", "sources", "ai"],
        },
      },
    });
    const user = userEvent.setup();
    const connect = async () => {
      await user.click(await screen.findByRole("button", { name: "Edit profile and sources" }));
      await user.click(screen.getByRole("button", { name: "Looks right, continue" }));
      return screen.findByRole("combobox", { name: "Search mode" });
    };
    const { commitBodies } = installFetch(initial);
    const first = render(createElement(Onboarding, { locale: "en" }));
    await connect();
    await user.click(screen.getByRole("checkbox", { name: "Remote OK" }));
    await waitFor(() => expect(commitBodies.at(-1)).toMatchObject({
      complete: false, sources: { remoteok: true },
    }), { timeout: 2000 });
    first.unmount();

    const skipped = choice === "skipped";
    const resumed = installFetch(onboardingStatus({
      ...initial,
      draft: {
        ...defaults.draft,
        sources: commitBodies.at(-1)?.sources,
        completed_steps: skipped ? ["profile"] : ["profile", "sources"],
        skipped_steps: skipped ? ["sources", "ai"] : ["ai"],
      },
    }));
    render(createElement(Onboarding, { locale: "en" }));
    const picker = await connect();
    expect(picker).toHaveValue("keep");
    const remote = screen.getByRole("checkbox", { name: "Remote OK" });
    const auto = screen.getByRole("option", { name: "Auto (scheduled search)" });
    if (skipped) {
      expect(remote).not.toBeChecked();
      expect(auto).toBeDisabled();
    } else {
      expect(remote).toBeChecked();
      expect(auto).toBeEnabled();
    }
    if (choice === "auto") await user.selectOptions(picker, "auto");
    await user.click(screen.getByRole("button", { name: "Finish" }));
    const finish = resumed.commitBodies.at(-1);
    expect(finish).toMatchObject({ complete: true, search_mode: choice === "auto" ? "auto" : "keep" });
    if (skipped) {
      expect(finish).not.toHaveProperty("sources");
      expect(finish?.skipped_steps).toContain("sources");
    } else {
      expect(finish).toMatchObject({ sources: { remoteok: true } });
      expect(finish?.skipped_steps).not.toContain("sources");
    }
  });

  it("test_review_fields_are_directly_editable_without_an_edit_toggle_and_persist_via_draft", async () => {
    const { commitBodies } = installFetch();

    render(createElement(Onboarding, { locale: "en" }));
    await waitFor(
      () => expect(screen.getByTestId("onboarding-step-check")).toBeInTheDocument(),
      { timeout: 3000, interval: 50 },
    );
    await waitFor(
      () =>
        expect(
          screen.getByRole("textbox", { name: /Target roles Separate/ }),
        ).toHaveValue("Platform Engineer"),
      { timeout: 3000, interval: 50 },
    );
    expect(screen.queryByRole("button", { name: "Edit" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Done" })).not.toBeInTheDocument();

    const rolesInput = screen.getByRole("textbox", { name: /Target roles Separate/ });
    const locationsInput = screen.getByRole("textbox", { name: /Locations Separate/ });
    const minimumInput = screen.getByRole("textbox", { name: "Minimum salary" });
    const remoteInput = screen.getByRole("checkbox", { name: "Remote" });

    expect(rolesInput).toHaveAttribute("data-slot", "input");
    expect(minimumInput).toHaveAttribute("data-slot", "input");
    expect(screen.getByRole("button", { name: "Back" })).toHaveAttribute("data-slot", "button");
    // Native checkbox semantics remain intact for draft and consent controls.
    expect(remoteInput).toHaveAttribute("type", "checkbox");

    const user = userEvent.setup();

    await user.clear(rolesInput);
    await user.type(rolesInput, "Senior Review Architect");
    expect(rolesInput).toHaveValue("Senior Review Architect");

    await user.clear(locationsInput);
    await user.type(locationsInput, "Haifa");
    expect(locationsInput).toHaveValue("Haifa");

    await user.clear(minimumInput);
    await user.type(minimumInput, "110");
    expect(minimumInput).toHaveValue("110");

    await user.click(remoteInput);
    expect(remoteInput).not.toBeChecked();
    await user.click(remoteInput);
    expect(remoteInput).toBeChecked();

    await waitFor(() => expect(commitBodies.length).toBeGreaterThan(0), { timeout: 3000 });
    const lastCommit = commitBodies[commitBodies.length - 1];
    const savedProfile = lastCommit.profile as
      | { role_titles?: string[]; locations?: string[]; salary?: { minimum?: number } }
      | undefined;
    expect(lastCommit.complete).toBe(false);
    expect(savedProfile?.role_titles).toEqual(["Senior Review Architect"]);
    expect(savedProfile?.locations).toEqual(["Haifa"]);
    expect(savedProfile?.salary?.minimum).toBe(110);
    expect(screen.getByTestId("draft-status")).toHaveTextContent("Saved");
  });
});

describe("stored-model CV consent", () => {
  const FAKE_CV = "Test Person, Backend Engineer, Python, 5 years";
  const CONSENT_NAME = /Send my CV text to the selected provider/;
  const STORED_CONSENT_ID = "onboarding-stored-cv-consent";
  const savedTarget = {
    provider: "own_key", model: "synthetic-model-1", updated_at: "2026-12-08T08:00:00.123456Z",
  };
  const confirmed = { text: FAKE_CV, confirm_remote_cv: true, remote_cv_consent_for: savedTarget };

  function llmView(overrides: Record<string, unknown> = {}) {
    return {
      provider: "none",
      model: null,
      local_base_url: null,
      num_ctx: 4096,
      reasoning: "off",
      api_key_configured: false,
      updated_at: savedTarget.updated_at,
      ...overrides,
    };
  }

  const ownKeyView = () => llmView({
    ...savedTarget, api_key_configured: true,
  });

  type Options = {
    llm: () => Response | Promise<Response>;
    recommend?: () => Response;
    onLlmWrite?: (body: Record<string, unknown>) => void;
    extract?: (body: Record<string, unknown>) => Response | Promise<Response>;
    reviewStage?: boolean;
    uploadDraft?: Record<string, unknown>;
  };

  function install(options: Options) {
    const extractBodies: Record<string, unknown>[] = [];
    const commitBodies: Record<string, unknown>[] = [];
    const skipBodies: Record<string, unknown>[] = [];
    const llmWrites: Record<string, unknown>[] = [];
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/api/demo/status")) return Promise.resolve(jsonResponse({}, 404));
      const method = init?.method ?? "GET";
      if (url.endsWith("/api/account")) return jsonResponse({ role: "owner", id: "u1" });
      if (url.endsWith("/api/healthz")) return jsonResponse({ ok: true });
      if (url.endsWith("/api/settings")) return jsonResponse({ experience_mode: "standard" });
      if (url.endsWith("/api/llm/recommend")) {
        return options.recommend?.() ?? jsonResponse({}, 503);
      }
      if (url.endsWith("/api/llm/settings")) {
        if (method !== "GET") {
          const body = JSON.parse(String(init?.body)) as Record<string, unknown>;
          llmWrites.push(body);
          options.onLlmWrite?.(body);
        }
        return options.llm();
      }
      if (url.endsWith("/api/onboarding/draft") && method === "GET") {
        if (options.reviewStage) return jsonResponse(onboardingStatus());
        const draft = options.uploadDraft
          ? {
              ...onboardingStatus().draft,
              extracted: null,
              extraction_status: "idle",
              profile_version: 0,
              ...options.uploadDraft,
            }
          : null;
        return jsonResponse(onboardingStatus({ draft, profile: null, profile_version: 0 }));
      }
      if (url.endsWith("/api/onboarding/extract")) {
        const body = JSON.parse(String(init?.body)) as Record<string, unknown>;
        extractBodies.push(body);
        return options.extract?.(body) ?? jsonResponse(onboardingStatus());
      }
      if (url.endsWith("/api/onboarding/commit")) {
        commitBodies.push(JSON.parse(String(init?.body)) as Record<string, unknown>);
      }
      if (url.endsWith("/api/onboarding/skip")) {
        skipBodies.push(JSON.parse(String(init?.body)) as Record<string, unknown>);
      }
      return jsonResponse(onboardingStatus());
    });
    vi.stubGlobal("fetch", fetchMock);
    return { fetchMock, extractBodies, commitBodies, skipBodies, llmWrites };
  }

  async function renderUpload() {
    render(createElement(Onboarding, { locale: "en" }));
    await screen.findByTestId("onboarding-step-profile");
    return userEvent.setup();
  }

  async function pasteCv(user: ReturnType<typeof userEvent.setup>) {
    await user.type(screen.getByRole("textbox", { name: "Paste CV text" }), FAKE_CV);
  }

  async function waitPastAutoRead() {
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 1100)); });
  }

  async function returnToUpload(user: ReturnType<typeof userEvent.setup>) {
    if (screen.queryByTestId("onboarding-step-ai")) {
      await user.click(screen.getByRole("button", { name: "Back" }));
      await screen.findByTestId("onboarding-step-check");
    }
    await user.click(screen.getByRole("button", { name: "Back" }));
    await screen.findByTestId("onboarding-step-profile");
  }

  it("links the privacy notice at the CV step without leaving the page", async () => {
    install({ llm: () => jsonResponse(ownKeyView()) });
    await renderUpload();
    const link = screen.getByRole("link", { name: "How your data is handled" });
    expect(link).toHaveAttribute("href", "/legal/privacy");
    expect(link).toHaveAttribute("target", "_blank");
  });

  it("preserves a named saved remote model and sends consent only on explicit Read my CV", async () => {
    const { extractBodies, commitBodies, llmWrites } = install({ llm: () => jsonResponse(ownKeyView()) });
    const user = await renderUpload();
    const target = await screen.findByTestId("onboarding-stored-model-target");
    expect(target).toHaveTextContent("OpenRouter (your own key) · synthetic-model-1");
    expect(screen.getByTestId("onboarding-stored-model")).not.toHaveTextContent(/key-|sk-/);
    const consent = screen.getByRole("checkbox", { name: CONSENT_NAME });
    expect(consent).toHaveAttribute("id", STORED_CONSENT_ID);
    expect(consent).toHaveAttribute("type", "checkbox");
    expect(screen.getByRole("button", { name: "Read my CV" })).toHaveAttribute("data-slot", "button");
    expect(consent).not.toBeChecked();
    expect(consent).toHaveAccessibleDescription(/Applies to this one reading only/);

    await pasteCv(user);
    await waitPastAutoRead();
    expect(extractBodies).toEqual([]);
    await user.click(screen.getByRole("button", { name: "Read my CV" }));
    expect(await screen.findByText(/Tick the consent box beside the model/)).toBeInTheDocument();
    expect(extractBodies).toEqual([]);

    await user.click(consent);
    await waitPastAutoRead();
    expect(extractBodies).toEqual([]);
    await user.click(screen.getByRole("button", { name: "Read my CV" }));
    await screen.findByTestId("onboarding-step-check");
    expect(extractBodies).toEqual([confirmed]);
    expect(llmWrites).toEqual([]);
    for (const body of commitBodies) {
      expect(body).not.toHaveProperty("provider");
      expect(body).not.toHaveProperty("model");
      expect(body).not.toHaveProperty("confirm_remote_cv");
      expect(body).not.toHaveProperty("remote_cv_consent_for");
    }
  });

  it("a rehydrated none label does not override the saved model or write a reset", async () => {
    const { extractBodies, commitBodies, llmWrites } = install({
      llm: () => jsonResponse(ownKeyView()),
      uploadDraft: { provider_selected: true, llm_provider: "none", llm_model: null },
    });
    const user = await renderUpload();
    await pasteCv(user);
    await user.click(await screen.findByRole("checkbox", { name: CONSENT_NAME }));
    await user.click(screen.getByRole("button", { name: "Read my CV" }));
    await screen.findByTestId("onboarding-step-check");
    expect(extractBodies).toEqual([confirmed]);
    await user.click(screen.getByRole("button", { name: "Looks right, continue" }));
    await screen.findByTestId("onboarding-step-ai");
    expect(screen.getByRole("combobox", { name: "AI provider" })).toHaveValue("stored");
    await returnToUpload(user);
    expect(await screen.findByRole("checkbox", { name: CONSENT_NAME })).not.toBeChecked();
    expect(llmWrites).toEqual([]);
    expect(commitBodies.length).toBeGreaterThan(0);
    for (const body of commitBodies) {
      expect(body).not.toHaveProperty("provider");
      expect(body).not.toHaveProperty("model");
      expect(body).not.toHaveProperty("confirm_remote_cv");
      expect(body).not.toHaveProperty("remote_cv_consent_for");
    }
  });

  it.each(["continue", "skip"] as const)(
    "clears consent on manual entry and never extracts while saving or pressing %s",
    async (action) => {
      const { extractBodies, commitBodies, skipBodies, llmWrites } = install({
        llm: () => jsonResponse(ownKeyView()),
      });
      const user = await renderUpload();
      await pasteCv(user);
      await user.click(await screen.findByRole("checkbox", { name: CONSENT_NAME }));
      await user.click(screen.getByRole("button", { name: "Enter details by hand instead" }));
      await screen.findByTestId("onboarding-step-check");
      await user.click(screen.getByRole("button", {
        name: action === "continue" ? "Looks right, continue" : "Skip this step",
      }));
      await screen.findByTestId("onboarding-step-ai");
      if (action === "skip") expect(skipBodies).toEqual([{ steps: ["profile"] }]);
      await returnToUpload(user);
      expect(await screen.findByRole("checkbox", { name: CONSENT_NAME })).not.toBeChecked();
      await user.click(screen.getByRole("button", { name: "Read my CV" }));
      await waitPastAutoRead();
      expect(extractBodies).toEqual([]);
      expect(llmWrites).toEqual([]);
      for (const body of commitBodies) expect(body).not.toHaveProperty("confirm_remote_cv");
    },
  );

  it("Skip from the upload step cannot spend checked consent", async () => {
    const { extractBodies, skipBodies, llmWrites } = install({ llm: () => jsonResponse(ownKeyView()) });
    const user = await renderUpload();
    await pasteCv(user);
    await user.click(await screen.findByRole("checkbox", { name: CONSENT_NAME }));
    await user.click(screen.getByRole("button", { name: "Skip this step" }));
    await screen.findByTestId("onboarding-step-ai");
    expect(skipBodies).toEqual([{ steps: ["profile"] }]);
    await returnToUpload(user);
    expect(await screen.findByRole("checkbox", { name: CONSENT_NAME })).not.toBeChecked();
    await waitPastAutoRead();
    expect(extractBodies).toEqual([]);
    expect(llmWrites).toEqual([]);
  });

  it("refreshes a changed endpoint, clears consent and waits for a fresh choice", async () => {
    const original = {
      ...savedTarget, provider: "openai_compatible", custom_base_url: "https://a.example.test/v1",
    };
    const changed = {
      ...original, custom_base_url: "https://b.example.test/v1", updated_at: "2026-12-08T08:00:00.123457Z",
    };
    let current = original;
    const { extractBodies } = install({
      llm: () => jsonResponse(llmView({ ...current, api_key_configured: true })),
      extract: () => extractBodies.length === 1
        ? jsonResponse({ detail: { error: "remote_cv_destination_changed" } }, 409)
        : jsonResponse(onboardingStatus()),
    });
    const user = await renderUpload();
    await pasteCv(user);
    expect(await screen.findByTestId("onboarding-stored-model-target"))
      .toHaveTextContent(original.custom_base_url);
    await user.click(screen.getByRole("checkbox", { name: CONSENT_NAME }));
    current = changed;
    await user.click(screen.getByRole("button", { name: "Read my CV" }));
    expect(await screen.findByText(/The saved model settings changed/)).toBeInTheDocument();
    await waitFor(() => expect(screen.getByTestId("onboarding-stored-model-target"))
      .toHaveTextContent(changed.custom_base_url));
    const consent = screen.getByRole("checkbox", { name: CONSENT_NAME });
    expect(consent).not.toBeChecked();
    await waitPastAutoRead();
    await user.click(screen.getByRole("button", { name: "Read my CV" }));
    expect(extractBodies).toEqual([{ ...confirmed, remote_cv_consent_for: original }]);
    await user.click(consent);
    await user.click(screen.getByRole("button", { name: "Read my CV" }));
    await screen.findByTestId("onboarding-step-check");
    expect(extractBodies[1]).toEqual({ ...confirmed, remote_cv_consent_for: changed });
  });

  it("consumes consent before a failed request and requires a fresh explicit read", async () => {
    let complete: (response: Response) => void = () => undefined;
    const pending = new Promise<Response>((resolve) => { complete = resolve; });
    let attempt = 0;
    const { extractBodies } = install({
      llm: () => jsonResponse(ownKeyView()),
      extract: () => ++attempt === 1 ? pending : jsonResponse(onboardingStatus()),
    });
    const user = await renderUpload();
    await pasteCv(user);
    await user.click(await screen.findByRole("checkbox", { name: CONSENT_NAME }));
    await user.click(screen.getByRole("button", { name: "Read my CV" }));
    await waitFor(() => expect(extractBodies).toHaveLength(1));
    expect(screen.getByRole("checkbox", { name: CONSENT_NAME })).not.toBeChecked();
    await act(async () => { complete(jsonResponse({ detail: "synthetic provider unavailable" }, 503)); });
    await screen.findByRole("button", { name: "Read my CV" });
    await waitPastAutoRead();
    expect(extractBodies).toHaveLength(1);
    await user.click(screen.getByRole("button", { name: "Read my CV" }));
    expect(extractBodies).toHaveLength(1);
    await user.click(screen.getByRole("checkbox", { name: CONSENT_NAME }));
    await user.click(screen.getByRole("button", { name: "Read my CV" }));
    await screen.findByTestId("onboarding-step-check");
    expect(extractBodies).toEqual([
      confirmed,
      confirmed,
    ]);
  });

  it.each([
    { label: "failed settings", view: { detail: "unavailable" }, status: 500 },
    { label: "malformed settings", view: { ok: true }, status: 200 },
    { label: "unknown provider", view: { ...ownKeyView(), provider: "future_cloud" }, status: 200 },
    { label: "noncanonical on_device alias", view: { ...ownKeyView(), provider: "on_device" }, status: 200 },
  ])("blocks extraction for $label, including button and navigation", async ({ view, status }) => {
    const { extractBodies, llmWrites } = install({ llm: () => jsonResponse(view, status) });
    const user = await renderUpload();
    await pasteCv(user);
    await waitPastAutoRead();
    expect(screen.queryByRole("checkbox", { name: CONSENT_NAME })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Read my CV" }));
    expect(extractBodies).toEqual([]);
    await user.click(screen.getByRole("button", { name: "Enter details by hand instead" }));
    await screen.findByTestId("onboarding-step-check");
    await user.click(screen.getByRole("button", { name: "Looks right, continue" }));
    await screen.findByTestId("onboarding-step-ai");
    expect(extractBodies).toEqual([]);
    expect(llmWrites).toEqual([]);
  });

  it("a pending settings read cannot send and does not auto-send when a remote target resolves", async () => {
    let complete: (response: Response) => void = () => undefined;
    const pending = new Promise<Response>((resolve) => { complete = resolve; });
    const { extractBodies } = install({ llm: () => pending });
    const user = await renderUpload();
    await pasteCv(user);
    await waitPastAutoRead();
    await user.click(screen.getByRole("button", { name: "Read my CV" }));
    expect(extractBodies).toEqual([]);
    await act(async () => { complete(jsonResponse(ownKeyView())); });
    expect(await screen.findByRole("checkbox", { name: CONSENT_NAME })).not.toBeChecked();
    await waitPastAutoRead();
    expect(extractBodies).toEqual([]);
  });

  it.each([
    "openai_compatible", "anthropic_compatible", "huggingface", "cloudflare_workers_ai",
  ])("uses explicit consent for the saved %s destination", async (provider) => {
    const { extractBodies } = install({
      llm: () => jsonResponse(llmView({
        provider, model: "synthetic-model-1", api_key_configured: true,
        custom_base_url: "https://synthetic-provider.example/v1",
        cloudflare_account_id: "a".repeat(32),
      })),
    });
    const user = await renderUpload();
    await pasteCv(user);
    const consent = await screen.findByRole("checkbox", { name: CONSENT_NAME });
    expect(consent).not.toBeChecked();
    await user.click(screen.getByRole("button", { name: "Read my CV" }));
    expect(extractBodies).toEqual([]);
    await user.click(consent);
    const target = {
      ...savedTarget,
      provider,
      ...(provider === "cloudflare_workers_ai" ? { cloudflare_account_id: "a".repeat(32) } : {}),
      ...(["openai_compatible", "anthropic_compatible"].includes(provider)
        ? { custom_base_url: "https://synthetic-provider.example/v1" }
        : {}),
    };
    const label = screen.getByTestId("onboarding-stored-model-target");
    if (target.custom_base_url) expect(label).toHaveTextContent(target.custom_base_url);
    if (target.cloudflare_account_id) expect(label).toHaveTextContent(target.cloudflare_account_id);
    await user.click(screen.getByRole("button", { name: "Read my CV" }));
    await screen.findByTestId("onboarding-step-check");
    expect(extractBodies).toEqual([{ ...confirmed, remote_cv_consent_for: target }]);
  });

  it.each(["local", "apple_local"])("uses the known local %s model without remote consent", async (provider) => {
    const { extractBodies, llmWrites } = install({
      llm: () => jsonResponse(llmView({
        provider, model: "synthetic-local", local_base_url: "http://localhost:11434",
      })),
    });
    const user = await renderUpload();
    await pasteCv(user);
    await waitFor(() => expect(extractBodies).toHaveLength(1), { timeout: 2500 });
    expect(extractBodies).toEqual([{ text: FAKE_CV }]);
    expect(screen.queryByRole("checkbox", { name: CONSENT_NAME })).not.toBeInTheDocument();
    expect(llmWrites).toEqual([]);
  });

  it("known unconfigured settings offer Settings and manual entry without an extraction request", async () => {
    const { extractBodies, llmWrites } = install({ llm: () => jsonResponse(llmView()) });
    const user = await renderUpload();
    await pasteCv(user);
    await user.click(screen.getByRole("button", { name: "Read my CV" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/No model is set up yet/);
    expect(screen.getByRole("link", { name: "Open Settings" })).toHaveAttribute("href", expect.stringContaining("/settings"));
    expect(screen.getByRole("button", { name: "Enter details by hand instead" })).toBeEnabled();
    await waitPastAutoRead();
    expect(extractBodies).toEqual([]);
    expect(llmWrites).toEqual([]);
  });

  it("explicit No model makes zero calls, and Use saved model restores a fresh consent prompt", async () => {
    const { extractBodies, llmWrites } = install({
      llm: () => jsonResponse(ownKeyView()), reviewStage: true,
    });
    render(createElement(Onboarding, { locale: "en" }));
    await screen.findByTestId("onboarding-step-check");
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Looks right, continue" }));
    await screen.findByTestId("onboarding-step-ai");
    const select = screen.getByRole("combobox", { name: "AI provider" });
    expect(select).toHaveValue("stored");
    await user.selectOptions(select, "none");
    await returnToUpload(user);
    await pasteCv(user);
    expect(screen.queryByRole("checkbox", { name: CONSENT_NAME })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Read my CV" }));
    await waitPastAutoRead();
    expect(extractBodies).toEqual([]);

    await user.click(screen.getByRole("button", { name: "Enter details by hand instead" }));
    await user.click(screen.getByRole("button", { name: "Looks right, continue" }));
    await screen.findByTestId("onboarding-step-ai");
    await user.selectOptions(screen.getByRole("combobox", { name: "AI provider" }), "stored");
    await returnToUpload(user);
    expect(await screen.findByRole("checkbox", { name: CONSENT_NAME })).not.toBeChecked();
    await user.click(screen.getByRole("button", { name: "Read my CV" }));
    expect(extractBodies).toEqual([]);
    expect(llmWrites).toEqual([]);
  });

  it("a legacy local selector never hides the actual stored remote destination", async () => {
    const { extractBodies } = install({ llm: () => jsonResponse(ownKeyView()), reviewStage: true });
    render(createElement(Onboarding, { locale: "en" }));
    await screen.findByTestId("onboarding-step-check");
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Looks right, continue" }));
    await screen.findByTestId("onboarding-step-ai");
    await user.selectOptions(screen.getByRole("combobox", { name: "AI provider" }), "ollama");
    await returnToUpload(user);
    expect(await screen.findByTestId("onboarding-stored-model-target")).toHaveTextContent("OpenRouter");
    const consent = screen.getByRole("checkbox", { name: CONSENT_NAME });
    expect(consent).not.toBeChecked();
    await pasteCv(user);
    await user.click(screen.getByRole("button", { name: "Read my CV" }));
    expect(extractBodies).toEqual([]);
    await user.click(consent);
    await user.click(screen.getByRole("button", { name: "Read my CV" }));
    await screen.findByTestId("onboarding-step-check");
    expect(extractBodies).toHaveLength(1);
    expect(extractBodies[0]).toMatchObject({ ...confirmed, provider: "ollama" });
  });

  it.each(["en", "ru", "he"] as const)("keeps the prior model when the catalog fails in %s", async (locale) => {
    const { llmWrites, fetchMock } = install({ llm: () => jsonResponse(ownKeyView()), reviewStage: true });
    const user = userEvent.setup();
    render(createElement(Onboarding, { locale }));
    await screen.findByTestId("onboarding-step-check");
    await user.click(screen.getByRole("button", { name: wave3Copy[locale]["wave3.looksRight"] }));
    await screen.findByTestId("onboarding-step-ai");
    const copy = startCopy[locale];
    await user.type(screen.getByPlaceholderText(copy["onboardingPath.keyPlaceholder"]), "synthetic-key");
    await user.click(screen.getByRole("button", { name: copy["onboardingPath.check"] }));
    expect(await screen.findByText(copy["onboardingPath.catalogUnavailable"])).toBeInTheDocument();
    expect(llmWrites).toEqual([]);
    expect(fetchMock.mock.calls.filter(([url]) => String(url).endsWith("/llm/recommend"))).toHaveLength(1);
  });

  it("saving an own key clears a legacy opt-out without persisting a provider reset", async () => {
    let configured = false;
    const model = "synthetic/model:free";
    const { commitBodies, extractBodies, llmWrites } = install({
      llm: () => jsonResponse(configured ? { ...ownKeyView(), model } : llmView()),
      recommend: () => jsonResponse({
        models: [{ id: model, tools: true, context_length: 4096 }],
        recommended_model: model,
        key: { configured: true, checked: true, status: "ok", requests_today: 50, requests_per_minute: 20 },
      }),
      onLlmWrite: () => { configured = true; },
      reviewStage: true,
    });
    render(createElement(Onboarding, { locale: "en" }));
    await screen.findByTestId("onboarding-step-check");
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Looks right, continue" }));
    await screen.findByTestId("onboarding-step-ai");
    await user.selectOptions(screen.getByRole("combobox", { name: "AI provider" }), "none");
    await waitPastAutoRead();
    const beforeKeySave = commitBodies.length;

    const keyInput = screen.getByLabelText(/OpenRouter key/);
    await user.type(keyInput, "synthetic-onboarding-key");
    await user.click(screen.getByRole("button", { name: "Check key" }));
    await waitFor(() => expect(screen.getByRole("combobox", { name: "AI provider" })).toHaveValue("stored"));
    expect(keyInput).toHaveValue("");
    await returnToUpload(user);
    expect(await screen.findByTestId("onboarding-stored-model-target")).toHaveTextContent("OpenRouter");
    expect(screen.getByRole("checkbox", { name: CONSENT_NAME })).not.toBeChecked();
    expect(llmWrites).toHaveLength(1);
    expect(llmWrites[0]).toEqual({
      provider: "own_key", api_key: "synthetic-onboarding-key", model, reasoning: "off",
    });
    expect(extractBodies).toEqual([]);
    expect(commitBodies.length).toBeGreaterThan(beforeKeySave);
    for (const body of commitBodies.slice(beforeKeySave)) {
      expect(body).not.toHaveProperty("provider");
      expect(body).not.toHaveProperty("model");
      expect(body).not.toHaveProperty("confirm_remote_cv");
      expect(body).not.toHaveProperty("remote_cv_consent_for");
      expect(body).not.toHaveProperty("api_key");
    }
    expect(JSON.stringify(commitBodies)).not.toContain("synthetic-onboarding-key");
  });
});

describe("company list opt-in", () => {
  it.each([false, true])("only routes to Sources when checked (%s)", async (optIn) => {
    const { commitBodies, fetchMock } = installFetch();
    const user = userEvent.setup();
    render(createElement(Onboarding, { locale: "en" }));
    await user.click(await screen.findByRole("button", { name: "Looks right, continue" }));
    const choice = await screen.findByRole("checkbox", { name: "Open Sources after setup" });
    expect(choice).not.toBeChecked();
    if (optIn) await user.click(choice);
    await user.selectOptions(screen.getByLabelText("AI provider"), "none");
    await user.click(screen.getByRole("button", { name: "Finish" }));
    await waitFor(() => expect(routerMock.replace).toHaveBeenCalledWith(optIn ? "/settings?tab=sources" : "/"));
    expect(commitBodies.at(-1)?.sources).toEqual({
      greenhouse: false, lever: false, ashby: false, remoteok: false,
    });
    expect(fetchMock.mock.calls.some(([u]) => String(u).includes("company-pack"))).toBe(false);
  });
});
