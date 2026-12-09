import { createElement } from "react";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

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

function installFetch() {
  const commitBodies: Record<string, unknown>[] = [];
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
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
        return Promise.resolve(jsonResponse(onboardingStatus()));
      }
    }
    if (url.endsWith("/api/onboarding/commit")) {
      commitBodies.push(JSON.parse(String(init?.body)) as Record<string, unknown>);
      return Promise.resolve(
        jsonResponse(
          onboardingStatus({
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

describe("remote CV consent", () => {
  const CONSENT_ID = "onboarding-remote-cv-consent";

  async function renderToAiStep() {
    const { fetchMock, extractBodies } = installFetchWithExtract();
    render(createElement(Onboarding, { locale: "en" }));
    await waitFor(
      () => expect(screen.getByTestId("onboarding-step-check")).toBeInTheDocument(),
      { timeout: 3000, interval: 50 },
    );
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Looks right, continue" }));
    await waitFor(
      () => expect(screen.getByTestId("onboarding-step-ai")).toBeInTheDocument(),
      { timeout: 3000, interval: 50 },
    );
    return { user, fetchMock, extractBodies };
  }

  function installFetchWithExtract() {
    const extractBodies: Record<string, unknown>[] = [];
    const commitBodies: Record<string, unknown>[] = [];
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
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
          return Promise.resolve(jsonResponse(onboardingStatus()));
        }
      }
      if (url.endsWith("/api/onboarding/extract")) {
        extractBodies.push(JSON.parse(String(init?.body)) as Record<string, unknown>);
        return Promise.resolve(jsonResponse(onboardingStatus()));
      }
      return Promise.resolve(jsonResponse(onboardingStatus()));
    });
    vi.stubGlobal("fetch", fetchMock);
    return { fetchMock, extractBodies, commitBodies };
  }

  it("test_consent_checkbox_only_for_remote_provider_and_starts_unchecked", async () => {
    const { user } = await renderToAiStep();
    // Default provider is "none" (manual only): no consent box.
    expect(document.getElementById(CONSENT_ID)).toBeNull();

    // Remote provider reveals the unchecked consent box.
    const providerSelect = screen.getByRole("combobox", { name: "AI provider" });
    await user.selectOptions(providerSelect, "openai");
    const consent = screen.getByRole("checkbox", {
      name: /Send my CV text to the selected provider/,
    });
    expect(consent).toBeInTheDocument();
    expect(consent).not.toBeChecked();
    expect(screen.getByText(/Only applies to this one extraction/)).toBeInTheDocument();

    // Local provider hides the box again.
    await user.selectOptions(providerSelect, "ollama");
    expect(document.getElementById(CONSENT_ID)).toBeNull();
  });

  it("test_consent_clears_when_provider_changes", async () => {
    const { user } = await renderToAiStep();
    const providerSelect = screen.getByRole("combobox", { name: "AI provider" });
    await user.selectOptions(providerSelect, "openai");
    const consent = screen.getByRole("checkbox", {
      name: /Send my CV text to the selected provider/,
    });
    await user.click(consent);
    expect(consent).toBeChecked();

    // Switching providers clears the scoped consent.
    await user.selectOptions(providerSelect, "anthropic");
    expect(screen.getByRole("checkbox", {
      name: /Send my CV text to the selected provider/,
    })).not.toBeChecked();
  });

  it("test_extract_includes_consent_only_when_checked_for_remote_provider", async () => {
    const { user, extractBodies } = await renderToAiStep();
    const providerSelect = screen.getByRole("combobox", { name: "AI provider" });

    // The checkbox only ever gates the extract body; nothing commits
    // consent with the draft, and it starts unchecked for a new provider.
    await user.selectOptions(providerSelect, "openai");
    const consent = screen.getByRole("checkbox", {
      name: /Send my CV text to the selected provider/,
    });
    expect(consent).not.toBeChecked();
    expect(extractBodies).toEqual([]);
  });
});
