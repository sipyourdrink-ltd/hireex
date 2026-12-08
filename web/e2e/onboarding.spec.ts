import { join } from "node:path";

import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page, type Route } from "@playwright/test";

const WCAG_TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"];

type WorkMode = "remote" | "hybrid" | "onsite";
type SalaryPeriod = "year" | "month" | "hour";

type CandidateProfile = {
  full_name: string | null;
  headline: string | null;
  seniority: null;
  role_titles: string[];
  locations: string[];
  work_modes: WorkMode[];
  skills: string[];
  summary: string | null;
  salary: {
    minimum: number;
    maximum: number | null;
    currency: string;
    period: SalaryPeriod;
  } | null;
  equity: null;
  dealbreakers: string[];
};

type OnboardingError = { code: string; message: string; file?: string | null };

type Draft = {
  current_step: "profile" | "sources" | "ai";
  files: { name: string; media_type: string; size: number }[];
  extracted: CandidateProfile | null;
  profile_version: number | null;
  paste_text: string | null;
  completed_steps: string[];
  skipped_steps: string[];
  llm_provider: string | null;
  llm_model: string | null;
  provider_selected: boolean;
  sources: Record<string, boolean>;
  extraction_status: "none" | "ok" | "recovery";
  recovery: string[];
  errors: OnboardingError[];
  updated_at: string;
  expires_at: string;
};

const EMPTY_PROFILE: CandidateProfile = {
  full_name: null,
  headline: null,
  seniority: null,
  role_titles: [],
  locations: [],
  work_modes: [],
  skills: [],
  summary: null,
  salary: null,
  equity: null,
  dealbreakers: [],
};

const SAMPLE_PROFILE: CandidateProfile = {
  ...EMPTY_PROFILE,
  full_name: "Sample Candidate",
  headline: "Sample data — replace with your own details",
  role_titles: ["Sample Role"],
  locations: ["Sample City"],
  work_modes: ["remote"],
  skills: ["Sample Skill"],
  summary: "Clearly marked synthetic sample data.",
};

function emptyDraft(version: number): Draft {
  return {
    current_step: "profile",
    files: [],
    extracted: null,
    profile_version: version,
    paste_text: null,
    completed_steps: [],
    skipped_steps: [],
    llm_provider: null,
    llm_model: null,
    provider_selected: false,
    sources: {},
    extraction_status: "none",
    recovery: [],
    errors: [],
    updated_at: "2026-12-08T08:00:00Z",
    expires_at: "2026-12-09T08:00:00Z",
  };
}

type MockOptions = {
  initialized?: boolean;
  sample?: boolean;
  profileVersion?: number;
  conflictVersion?: number;
  settingsPendingOnce?: boolean;
  failDraftOnce?: boolean;
};

type CommitBody = {
  profile?: CandidateProfile;
  sources?: Record<string, boolean>;
  provider?: string;
  model?: string | null;
  completed_steps?: string[];
  skipped_steps?: string[];
  expected_profile_version?: number;
  complete?: boolean;
};

type ExtractBody = {
  files?: { name: string; content_base64: string }[];
  text?: string;
  provider?: string;
  model?: string | null;
};

async function installOnboardingApi(page: Page, options: MockOptions = {}) {
  const state = {
    initialized: options.initialized ?? false,
    sample: options.sample ?? false,
    profileVersion: options.profileVersion ?? 0,
    conflictVersion: options.conflictVersion ?? null as number | null,
    settingsPending: options.settingsPendingOnce ?? false,
    failDraft: options.failDraftOnce ?? false,
    draft: options.initialized ? null : (emptyDraft(options.profileVersion ?? 0) as Draft | null),
    profile: null as CandidateProfile | null,
    sources: { greenhouse: false, lever: false, ashby: false, remoteok: false },
    provider: null as string | null,
    model: null as string | null,
    providerSelected: false,
    composedSteps: [] as string[],
    skippedSteps: [] as string[],
  };
  const log = {
    drafts: 0,
    commits: [] as CommitBody[],
    extracts: [] as ExtractBody[],
    skips: [] as { steps: string[] }[],
    resets: 0,
  };

  const status = () => ({
    initialized: state.initialized,
    ready: state.initialized,
    needs_onboarding: !state.initialized,
    sample_data: state.sample && state.initialized,
    sample_profile: state.sample && state.initialized ? SAMPLE_PROFILE : null,
    draft: state.draft,
    recovery: state.draft?.recovery ?? [],
    profile: state.profile,
    profile_version: state.profile ? state.profileVersion : null,
    settings: {
      sources: state.sources,
      dedup_threshold: 0.97,
      followed_companies: [],
      followed_keywords: [],
      auto_pipeline: false,
      onboarding: {
        initialized: state.initialized,
        completed_steps: state.composedSteps,
        skipped_steps: state.skippedSteps,
        llm_provider: state.providerSelected ? state.provider : null,
        llm_model: state.providerSelected ? state.model : null,
      },
    },
  });

  const json = (route: Route, body: unknown, statusCode = 200) =>
    route.fulfill({
      status: statusCode,
      contentType: "application/json",
      body: JSON.stringify(body),
    });

  await page.route("**/api/onboarding/draft", (route) => {
    log.drafts += 1;
    if (state.failDraft) {
      state.failDraft = false;
      return json(route, { detail: "unavailable" }, 503);
    }
    return json(route, status());
  });

  await page.route("**/api/onboarding/extract", async (route) => {
    const body = route.request().postDataJSON() as ExtractBody;
    log.extracts.push(body);
    const draft = (state.draft ??= emptyDraft(state.profileVersion));
    const errors: OnboardingError[] = [];
    const pdfFiles = (body.files ?? []).filter((file) =>
      /\.(pdf|docx|rtf)$/i.test(file.name),
    );
    const text = (body.text ?? "").trim();
    let extracted: CandidateProfile | null = null;
    let pasteText: string | null = null;

    for (const file of pdfFiles) {
      errors.push({
        code: "extraction_unavailable",
        message: "This document needs the document parser that is not wired yet.",
        file: file.name,
      });
    }
    if (text && (body.provider ?? "none") === "none") {
      errors.push({
        code: "model_disabled",
        message: "No model is selected.",
      });
    }
    if (!text && pdfFiles.length > 0) {
      draft.recovery = ["paste", "manual"];
      draft.extraction_status = "recovery";
    } else if (text) {
      pasteText = text;
      if ((body.provider ?? "none") !== "none") {
        extracted = {
          ...EMPTY_PROFILE,
          full_name: "Ada Lovelace",
          headline: "Backend engineer",
          role_titles: ["Backend Engineer"],
          locations: ["Tel Aviv"],
          work_modes: ["remote"],
          skills: ["Python"],
        };
      }
      draft.recovery = extracted ? [] : ["paste", "manual"];
      draft.extraction_status = extracted ? "ok" : "recovery";
    } else {
      draft.recovery = ["paste", "manual"];
      draft.extraction_status = "recovery";
      errors.push({
        code: "empty_input",
        message: "Upload a document or paste your CV text.",
      });
    }
    draft.files = (body.files ?? []).map((file) => ({
      name: file.name,
      media_type: "application/octet-stream",
      size: Math.ceil(file.content_base64.length * 0.75),
    }));
    draft.extracted = extracted;
    draft.paste_text = pasteText;
    draft.errors = errors;
    return json(route, status());
  });

  await page.route("**/api/onboarding/commit", async (route) => {
    const body = route.request().postDataJSON() as CommitBody;
    log.commits.push(body);
    const draft = (state.draft ??= emptyDraft(state.profileVersion));

    if (
      body.complete === true &&
      body.expected_profile_version !== undefined &&
      state.conflictVersion !== null &&
      body.expected_profile_version !== state.conflictVersion
    ) {
      return json(
        route,
        {
          detail: {
            error: "profile_version_conflict",
            expected_version: body.expected_profile_version,
            current_version: state.conflictVersion,
          },
        },
        409,
      );
    }

    if (body.profile) {
      draft.extracted = body.profile;
    }
    if (body.sources) {
      state.sources = { ...state.sources, ...body.sources };
      draft.sources = { ...draft.sources, ...body.sources };
    }
    if (body.provider !== undefined) {
      state.provider = body.provider;
      state.model = body.provider === "none" ? null : (body.model ?? null);
      state.providerSelected = true;
    }
    state.composedSteps = Array.from(
      new Set([...state.composedSteps, ...(body.completed_steps ?? [])]),
    );
    state.skippedSteps = Array.from(
      new Set([
        ...state.skippedSteps,
        ...(body.skipped_steps ?? []),
      ]),
    );

    if (!body.complete) {
      draft.profile_version = body.expected_profile_version ?? draft.profile_version;
      return json(route, status());
    }
    if (state.settingsPending) {
      state.settingsPending = false;
      return json(
        route,
        {
          detail: {
            error: "onboarding_settings_pending",
            detail: "Retry the same commit.",
          },
        },
        503,
      );
    }
    state.initialized = true;
    state.sample = false;
    state.profile = body.profile ?? draft.extracted;
    if (state.profile) {
      state.profileVersion =
        body.expected_profile_version !== undefined
          ? (state.conflictVersion ?? body.expected_profile_version)
          : state.profileVersion;
    }
    if (!state.composedSteps.includes("profile") && state.profile) {
      state.composedSteps.push("profile");
    }
    state.draft = null;
    return json(route, status());
  });

  await page.route("**/api/onboarding/skip", async (route) => {
    const body = route.request().postDataJSON() as { steps: string[] };
    log.skips.push(body);
    if (body.steps.length === 3) {
      state.initialized = true;
      state.sample = true;
      state.skippedSteps = body.steps;
      state.draft = null;
    } else {
      state.skippedSteps = Array.from(new Set([...state.skippedSteps, ...body.steps]));
      const draft = (state.draft ??= emptyDraft(state.profileVersion));
      draft.skipped_steps = state.skippedSteps;
    }
    return json(route, status());
  });

  await page.route("**/api/onboarding/reset", (route) => {
    log.resets += 1;
    state.draft = null;
    return json(route, status());
  });

  return { state, log };
}

async function mockShell(page: Page) {
  await page.route("**/api/account", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        id: "00000000-0000-4000-8000-000000000001",
        role: "owner",
        auth_mode: "local",
        created_at: "2026-12-07T00:00:00Z",
      }),
    }),
  );
  await page.route("**/api/healthz", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        status: "ready",
        ready: true,
        checks: { migrations: true, database: true, static: true, static_required: true },
      }),
    }),
  );
}

async function openOnboarding(page: Page, path = "/onboarding", options: MockOptions = {}) {
  await mockShell(page);
  const api = await installOnboardingApi(page, options);
  await page.goto(path);
  return api;
}

async function axeViolations(page: Page) {
  const result = await new AxeBuilder({ page }).withTags(WCAG_TAGS).analyze();
  return result.violations.map((violation) => ({
    id: violation.id,
    impact: violation.impact,
    nodes: violation.nodes.map((node) => node.target.join(" ")),
  }));
}

async function hasHorizontalOverflow(page: Page) {
  return page.evaluate(
    () => document.documentElement.scrollWidth > document.documentElement.clientWidth,
  );
}

test("test_all_skip_and_initialized_landing: all-skip shows marked sample queue and does not force initialized users back", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1400, height: 900 });
  const api = await openOnboarding(page);

  await expect(page.getByRole("heading", { level: 1, name: "Set up your search" })).toBeVisible();
  const progress = page.getByTestId("onboarding-progress");
  await expect(progress.getByRole("listitem")).toHaveCount(3);

  await page.getByRole("button", { name: "Skip all steps" }).click();

  await expect(page).toHaveURL(/\/$/);
  expect(api.log.skips.at(-1)).toEqual({ steps: ["profile", "sources", "ai"] });
  const queue = page.getByTestId("today-queue");
  await expect(queue).toBeVisible();
  const sample = page.getByTestId("sample-job");
  await expect(sample).toContainText("Sample data");
  await expect(sample).toContainText(/synthetic/i);
  await expect(page.getByTestId("next-action")).toBeVisible();

  await page.reload();
  await expect(page).toHaveURL(/\/$/);
  await expect(page.getByTestId("today-queue")).toBeVisible();
  await expect(page.getByTestId("sample-job")).toBeVisible();
});

test("test_first_run_root_redirects_to_localized_onboarding", async ({ page }) => {
  await mockShell(page);
  await installOnboardingApi(page);

  await page.goto("/");
  await expect(page).toHaveURL(/\/onboarding$/);
  await expect(page.getByRole("heading", { level: 1, name: "Set up your search" })).toBeVisible();

  await page.goto("/he");
  await expect(page).toHaveURL(/\/he\/onboarding$/);
  await expect(page.getByRole("heading", { level: 1, name: "הגדרת החיפוש" })).toBeVisible();
  await expect(page.locator("html")).toHaveAttribute("dir", "rtl");
});

test("test_cv_failure_recovery_and_persisted_editable_draft: per-file error, paste/manual recovery, autosave and reload", async ({
  page,
}) => {
  const api = await openOnboarding(page);

  await page.getByLabel("Upload CV files").setInputFiles({
    name: "cv.pdf",
    mimeType: "application/pdf",
    buffer: Buffer.from("%PDF-1.4 sample"),
  });
  await page.getByRole("button", { name: "Extract from CV" }).click();

  const recovery = page.getByTestId("onboarding-recovery");
  await expect(recovery).toBeVisible();
  await expect(recovery).toContainText("cv.pdf");
  await expect(recovery).toContainText(/document parser/i);
  await expect(recovery).toContainText(/paste/i);
  await expect(recovery).toContainText(/manual/i);

  await page.getByLabel("Target roles").fill("Backend Engineer, Platform Engineer");
  await page.getByLabel("Locations").fill("Tel Aviv");
  await page.getByRole("checkbox", { name: "Remote" }).check();
  await expect(page.getByTestId("draft-status")).toHaveText(/Saved/, { timeout: 5000 });

  const autosave = api.log.commits.at(-1);
  expect(autosave?.complete).toBe(false);
  expect(autosave?.profile?.role_titles).toEqual([
    "Backend Engineer",
    "Platform Engineer",
  ]);

  await page.reload();
  await expect(page.getByLabel("Target roles")).toHaveValue(
    "Backend Engineer, Platform Engineer",
  );
  await expect(page.getByLabel("Locations")).toHaveValue("Tel Aviv");
  await expect(page.getByRole("checkbox", { name: "Remote" })).toBeChecked();
});

test("test_manual_completion_and_honest_empty_today: explicit all-off sources, no model, finish and initialized return", async ({
  page,
}) => {
  const api = await openOnboarding(page);

  await page.getByLabel("Full name").fill("Dana Levi");
  await page.getByLabel("Target roles").fill("Product Manager");
  await page.getByLabel("Locations").fill("Haifa");
  await page.getByRole("button", { name: "Continue" }).click();

  await expect(page.getByRole("heading", { name: "Job sources" })).toBeVisible();
  await page.getByRole("button", { name: "Continue" }).click();

  await expect(page.getByRole("heading", { name: "AI model" })).toBeVisible();
  await page.getByLabel("AI provider").selectOption("none");
  await page.getByRole("button", { name: "Finish setup" }).click();

  await expect(page).toHaveURL(/\/$/);
  const commit = api.log.commits.at(-1);
  expect(commit?.complete).toBe(true);
  expect(commit?.sources).toEqual({
    greenhouse: false,
    lever: false,
    ashby: false,
    remoteok: false,
  });
  expect(commit?.provider).toBe("none");

  await expect(page.getByTestId("today-queue")).toBeVisible();
  await expect(page.getByTestId("sample-job")).toHaveCount(0);
  await expect(page.getByTestId("today-empty")).toContainText(/No jobs yet/i);
  await expect(page.getByTestId("next-action")).toBeVisible();

  await page.goto("/onboarding");
  await expect(
    page.getByRole("heading", { level: 1, name: "Onboarding complete" }),
  ).toBeVisible();
  await expect(page.getByRole("link", { name: "Go to Today" })).toBeVisible();
});

test("test_skipping_sources_is_not_an_explicit_all_off_choice", async ({ page }) => {
  const api = await openOnboarding(page);

  await page.getByRole("button", { name: "Continue" }).click();
  await page.getByRole("button", { name: "Skip this step" }).click();
  await page.getByRole("button", { name: "Finish setup" }).click();

  await expect(page).toHaveURL(/\/$/);
  expect(api.log.skips.at(-1)).toEqual({ steps: ["sources"] });
  const commit = api.log.commits.at(-1);
  expect(commit?.complete).toBe(true);
  expect(commit?.skipped_steps).toContain("sources");
  expect(commit?.sources).toBeUndefined();
});

test("test_profile_version_conflict_rebase_keeps_edits", async ({ page }) => {
  const api = await openOnboarding(page, "/onboarding", {
    profileVersion: 2,
    conflictVersion: 3,
  });

  await page.getByLabel("Target roles").fill("Staff Engineer");
  await page.getByRole("button", { name: "Continue" }).click();
  await page.getByRole("button", { name: "Continue" }).click();
  await page.getByRole("button", { name: "Finish setup" }).click();

  const conflict = page.getByTestId("onboarding-conflict");
  await expect(conflict).toBeVisible();
  await expect(conflict).toContainText("Profile version conflict");
  await expect(page.getByLabel("Target roles")).toHaveValue("Staff Engineer");

  await page.getByRole("button", { name: "Keep my edits on version 3" }).click();

  await expect(page).toHaveURL(/\/$/);
  const rebase = api.log.commits.at(-1);
  expect(rebase?.expected_profile_version).toBe(3);
  expect(rebase?.profile?.role_titles).toEqual(["Staff Engineer"]);
});

test("test_settings_pending_retry_and_initialized_onboarding_return", async ({ page }) => {
  const api = await openOnboarding(page, "/onboarding", {
    settingsPendingOnce: true,
  });

  await page.getByLabel("Target roles").fill("Data Engineer");
  await page.getByRole("button", { name: "Continue" }).click();
  await page.getByRole("button", { name: "Continue" }).click();
  await page.getByRole("button", { name: "Finish setup" }).click();

  const pending = page.getByTestId("onboarding-pending");
  await expect(pending).toBeVisible();
  await expect(pending).toContainText(/settings are still pending/i);

  await page.getByRole("button", { name: "Retry save" }).click();
  await expect(page).toHaveURL(/\/$/);
  expect(api.log.commits.filter((entry) => entry.complete).length).toBe(2);

  await page.goto("/onboarding");
  await expect(
    page.getByRole("heading", { level: 1, name: "Onboarding complete" }),
  ).toBeVisible();
  await expect(page.getByRole("link", { name: "Go to Today" })).toBeVisible();
});

test("test_initialized_landing_is_today_and_api_failure_is_retryable", async ({
  page,
}) => {
  await mockShell(page);
  const api = await installOnboardingApi(page, { initialized: true });
  api.state.failDraft = true;
  api.state.initialized = true;

  await page.goto("/");
  await expect(page.getByRole("heading", { level: 1, name: "Today" })).toBeVisible();
  const error = page.getByTestId("landing-error");
  await expect(error).toBeVisible();
  await expect(error).toContainText(/could not load/i);
  await page.getByRole("button", { name: "Retry" }).click();
  await expect(page.getByTestId("today-queue")).toBeVisible();
  await expect(page).toHaveURL(/\/$/);
});

test("test_onboarding_responsive_localized_accessible: 375/1400, EN/RU/HE, light/dark and axe", async ({
  page,
}) => {
  const cases = [
    { path: "/onboarding", heading: "Set up your search", lang: "en", dir: "ltr" },
    { path: "/ru/onboarding", heading: "Настройка поиска", lang: "ru", dir: "ltr" },
    { path: "/he/onboarding", heading: "הגדרת החיפוש", lang: "he", dir: "rtl" },
  ] as const;

  for (const item of cases) {
    for (const width of [375, 1400]) {
      await page.setViewportSize({ width, height: width === 375 ? 812 : 900 });
      await openOnboarding(page, item.path);
      await expect(page.locator("html")).toHaveAttribute("lang", item.lang);
      await expect(page.locator("html")).toHaveAttribute("dir", item.dir);
      await expect(
        page.getByRole("heading", { level: 1, name: item.heading }),
      ).toBeVisible();
      expect(await hasHorizontalOverflow(page)).toBe(false);
      expect(await axeViolations(page)).toEqual([]);
    }
  }

  await page.setViewportSize({ width: 1400, height: 900 });
  await openOnboarding(page);
  await page.getByRole("button", { name: "Dark", exact: true }).click();
  await expect(page.locator("html")).toHaveClass(/dark/);
  await page.waitForTimeout(300);
  expect(await axeViolations(page)).toEqual([]);
  await page.screenshot({
    path: join(process.cwd(), "test-results", "onboarding-dark-1400.png"),
    fullPage: true,
  });
});
