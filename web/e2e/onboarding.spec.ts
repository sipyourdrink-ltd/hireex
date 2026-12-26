import { join } from "node:path";

import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page, type Route } from "@playwright/test";

const WCAG_TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"];

type WorkMode = "remote" | "hybrid" | "onsite";
type SalaryPeriod = "year" | "month" | "hour";

type CandidateProfile = {
  full_name: string | null;
  headline: string | null;
  seniority: string | null;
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
  equity: { minimum_percent: number; required: boolean } | null;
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
  /** Current profile version for a 409 on the final commit. */
  conflictVersion?: number;
  /** Current profile version for a 409 on a complete:false draft save. */
  draftConflictVersion?: number;
  /** Real backend 503: profile is written at this version, settings stay pending. */
  settingsPendingVersion?: number;
  settingsPendingNoProfile?: boolean;
  failDraftOnce?: boolean;
  /** Holds the first complete:false response until the gate resolves. */
  firstDraftCommitGate?: Promise<void>;
  draftSave503Once?: boolean;
  draftSaveFailures?: number;
  extractLimitsError?: boolean;
  savedRemoteModel?: boolean;
  draftProfile?: CandidateProfile;
  hangFinalCommitOnce?: boolean;
  firstDraftCommitDelayMs?: number;
  commit422Once?: boolean;
  draftCommitGate?: Promise<void>;
  draftCommitGateAt?: number;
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

const remoteTarget = {
  provider: "own_key", model: "synthetic-model", updated_at: "2026-12-08T08:00:00.123456Z",
};

type ExtractBody = {
  confirm_remote_cv?: boolean;
  remote_cv_consent_for?: typeof remoteTarget;
  files?: { name: string; content_base64: string }[];
  text?: string;
  provider?: string;
  model?: string | null;
};

async function installOnboardingApi(page: Page, options: MockOptions = {}) {
  const initialDraft = options.initialized
    ? null
    : emptyDraft(options.profileVersion ?? 0);
  if (initialDraft && options.draftProfile) {
    initialDraft.extracted = options.draftProfile;
  }
  const state = {
    initialized: options.initialized ?? false,
    sample: options.sample ?? false,
    profileVersion: options.profileVersion ?? 0,
    conflictVersion: options.conflictVersion ?? (null as number | null),
    draftConflictVersion: options.draftConflictVersion ?? (null as number | null),
    settingsPending:
      options.settingsPendingVersion !== undefined ||
      (options.settingsPendingNoProfile ?? false),
    pendingStarted: false,
    profileWrites: 0,
    failDraft: options.failDraftOnce ?? false,
    draftSave503: options.draftSave503Once ?? false,
    draftSaveRemaining: options.draftSaveFailures ?? 0,
    firstDraftHeld: false,
    firstDraftDelayed: false,
    commit422Sent: false,
    draftSaves: 0,
    hungFinal: false,
    draft: initialDraft as Draft | null,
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
    responses: [] as { action: string; status: number }[],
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

  const respond = (route: Route, body: unknown, statusCode = 200, action = "unknown") => {
    log.responses.push({ action, status: statusCode });
    return route.fulfill({
      status: statusCode,
      contentType: "application/json",
      body: JSON.stringify(body),
    });
  };

  await page.route("**/api/settings/profile", (route) =>
    route.fulfill({ json: { profile: state.profile ?? EMPTY_PROFILE, version: state.profileVersion } }),
  );
  await page.route("**/api/llm/settings", (route) =>
    route.fulfill({ json: {
      provider: options.savedRemoteModel ? "own_key" : "none",
      model: options.savedRemoteModel ? "synthetic-model" : null,
      api_key_configured: options.savedRemoteModel ?? false,
      local_base_url: null,
      num_ctx: 4096,
      reasoning: "off",
      updated_at: options.savedRemoteModel ? remoteTarget.updated_at : null,
    } }),
  );
  await page.route("**/api/onboarding/draft", (route) => {
    log.drafts += 1;
    if (state.failDraft) {
      state.failDraft = false;
      return respond(route, { detail: "unavailable" }, 503, "draft");
    }
    return respond(route, status(), 200, "draft");
  });

  await page.route("**/api/onboarding/extract", async (route) => {
    const body = route.request().postDataJSON() as ExtractBody;
    log.extracts.push(body);
    if (options.extractLimitsError) {
      return respond(
        route,
        {
          detail: {
            error: "onboarding_limits",
            errors: [
              {
                code: "text_too_large",
                message: "Pasted text must be 10 MiB or smaller.",
                file: null,
              },
            ],
          },
        },
        422,
        "extract",
      );
    }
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
    const provider = body.provider ?? (options.savedRemoteModel && body.confirm_remote_cv ? "own_key" : "none");
    if (text && provider === "none") {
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
      if (provider !== "none") {
        extracted = {
          ...EMPTY_PROFILE,
          full_name: "Ada Lovelace",
          headline: "Backend engineer",
          role_titles: ["Backend Engineer"],
          locations: ["Tel Aviv"],
          work_modes: ["remote"],
          skills: ["Python"],
        };
        if (body.provider) {
          state.provider = body.provider;
          state.providerSelected = true;
        }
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
    draft.extracted = extracted ?? draft.extracted;
    draft.paste_text = pasteText;
    draft.errors = errors;
    if (draft.profile_version === null) {
      draft.profile_version = state.profileVersion;
    }
    return respond(route, status(), 200, "extract");
  });

  await page.route("**/api/onboarding/commit", async (route) => {
    const body = route.request().postDataJSON() as CommitBody;
    log.commits.push(body);
    if (options.commit422Once && !state.commit422Sent) {
      state.commit422Sent = true;
      return respond(
        route,
        {
          detail: {
            error: "onboarding_invalid",
            errors: [
              {
                loc: ["skills", 0],
                msg: "String should have at most 200 characters",
                type: "string_too_long",
              },
            ],
          },
        },
        422,
        "commit",
      );
    }
    const draft = (state.draft ??= emptyDraft(state.profileVersion));
    const expected = body.expected_profile_version;
    const conflict =
      body.complete === true ? state.conflictVersion : state.draftConflictVersion;

    if (conflict !== null && expected !== undefined && expected !== conflict) {
      return respond(
        route,
        {
          detail: {
            error: "profile_version_conflict",
            expected_version: expected,
            current_version: conflict,
          },
        },
        409,
        "commit",
      );
    }

    if (body.complete === false) {
      state.draftSaves += 1;
      if (options.firstDraftCommitGate && !state.firstDraftHeld) {
        state.firstDraftHeld = true;
        await options.firstDraftCommitGate;
      }
      if (
        options.draftCommitGate &&
        options.draftCommitGateAt === state.draftSaves
      ) {
        await options.draftCommitGate;
      }
      if (options.firstDraftCommitDelayMs && !state.firstDraftDelayed) {
        state.firstDraftDelayed = true;
        await new Promise((resolve) =>
          setTimeout(resolve, options.firstDraftCommitDelayMs),
        );
      }
      if (state.draftSaveRemaining > 0) {
        state.draftSaveRemaining -= 1;
        return respond(
          route,
          { detail: { error: "onboarding_service_unavailable", detail: "Unavailable." } },
          500,
          "commit",
        );
      }
      if (state.draftSave503) {
        state.draftSave503 = false;
        return respond(
          route,
          { detail: { error: "onboarding_service_unavailable", detail: "Unavailable." } },
          503,
          "commit",
        );
      }
      if (body.profile !== undefined) {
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
        draft.provider_selected = true;
        draft.llm_provider = body.provider as Draft["llm_provider"];
        draft.llm_model = state.model;
      }
      state.composedSteps = Array.from(
        new Set([...state.composedSteps, ...(body.completed_steps ?? [])]),
      );
      state.skippedSteps = Array.from(
        new Set([...state.skippedSteps, ...(body.skipped_steps ?? [])]),
      );
      draft.completed_steps = state.composedSteps;
      draft.skipped_steps = state.skippedSteps;
      if (expected !== undefined) {
        draft.profile_version = expected;
        state.profileVersion = expected;
      }
      return respond(route, status(), 200, "commit");
    }

    if (state.settingsPending) {
      if (state.pendingStarted && expected !== state.profileVersion) {
        return respond(
          route,
          {
            detail: {
              error: "profile_version_conflict",
              expected_version: expected,
              current_version: state.profileVersion,
            },
          },
          409,
          "commit",
        );
      }
      if (!state.pendingStarted) {
        state.pendingStarted = true;
        if (body.profile !== undefined) {
          state.profile = body.profile;
          state.profileWrites += 1;
          state.profileVersion =
            options.settingsPendingVersion ?? state.profileVersion + 1;
          draft.extracted = body.profile;
          draft.profile_version = state.profileVersion;
        }
        return respond(
          route,
          {
            detail: {
              error: "onboarding_settings_pending",
              profile_version: body.profile !== undefined ? state.profileVersion : null,
              detail: "Retry the same commit; the existing draft is preserved.",
            },
          },
          503,
          "commit",
        );
      }
      state.initialized = true;
      state.sample = false;
      state.draft = null;
      return respond(route, status(), 200, "commit");
    }

    if (options.hangFinalCommitOnce && !state.hungFinal) {
      state.hungFinal = true;
      return new Promise(() => undefined);
    }

    if (body.profile !== undefined) {
      state.profile = body.profile;
      state.profileWrites += 1;
      state.profileVersion = (expected ?? state.profileVersion) + 1;
    } else if (draft.extracted) {
      state.profile = draft.extracted;
    }
    if (body.sources) {
      state.sources = { ...state.sources, ...body.sources };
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
      new Set([...state.skippedSteps, ...(body.skipped_steps ?? [])]),
    );
    state.initialized = true;
    state.sample = false;
    state.draft = null;
    return respond(route, status(), 200, "commit");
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
    return respond(route, status(), 200, "skip");
  });

  await page.route("**/api/onboarding/reset", (route) => {
    log.resets += 1;
    state.draft = null;
    return respond(route, status(), 200, "reset");
  });

  return { state, log };
}

async function mockShell(page: Page) {
  await page.route("**/api/settings", (route) => route.fulfill({
    json: { experience_mode: "guided", auto_pipeline: false },
  }));
  await page.route("**/api/discovery/runs?*", (route) => route.fulfill({
    json: { items: [], total: 0, page: 1, page_size: 5 },
  }));
  await page.route("**/api/discovery/schedule", (route) => route.fulfill({
    json: { enabled: false, mode: "lite", next_run_at: null },
  }));
  await page.route("**/api/jobs?*", (route) => route.fulfill({
    json: { items: [], total: 0, page: 1, page_size: 20, has_next: false },
  }));
  await page.route("**/api/jobs/stats?*", (route) => route.fulfill({
    json: { total: 0, scored: 0, applied: 0, in_progress: 0 },
  }));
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

async function enterManually(page: Page) {
  await page.getByRole("button", { name: "Enter details by hand instead" }).click();
  await expect(page.getByTestId("onboarding-step-check")).toBeVisible();
}

async function readWithConsent(page: Page) {
  const consent = page.getByRole("checkbox", { name: /Send my CV text to the selected provider/ });
  await expect(consent).not.toBeChecked();
  await consent.check();
  await page.getByRole("button", { name: "Read my CV" }).click();
}

async function clearVisibleProfile(page: Page) {
  await page.getByLabel("Full name").fill("");
  await page.getByLabel("Headline").fill("");
  await page.getByLabel("Target roles").fill("");
  await page.getByLabel("Locations").fill("");
  await page.getByLabel("Skills").fill("");
  await page.getByLabel("Summary").fill("");
  await page.getByLabel("Minimum salary").fill("");
  await page.getByLabel("Maximum salary").fill("");
  for (const name of ["Remote", "Hybrid", "On-site"]) {
    const checkbox = page.getByRole("checkbox", { name });
    if (await checkbox.isChecked()) {
      await checkbox.uncheck();
    }
  }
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
  const upload = queue.getByRole("link", { name: "Upload your CV" });
  await expect(upload).toBeVisible();
  await expect(upload).toHaveAttribute("href", "/onboarding");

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

test("test_localized_file_picker_hides_native_chrome_and_opens_the_real_dialog", async ({
  browser,
}) => {
  const cases = [
    {
      path: "/ru/onboarding",
      heading: "Настройка поиска",
      label: "Загрузить файлы резюме",
      prompt: "Перетащите CV сюда",
      dir: "ltr",
    },
    {
      path: "/he/onboarding",
      heading: "הגדרת החיפוש",
      label: "העלה קבצי קורות חיים",
      prompt: "גררו את קורות החיים לכאן",
      dir: "rtl",
    },
  ] as const;

  for (const item of cases) {
    const context = await browser.newContext({ viewport: { width: 375, height: 812 } });
    const page = await context.newPage();
    await openOnboarding(page, item.path);

    await expect(
      page.getByRole("heading", { level: 1, name: item.heading }),
    ).toBeVisible();
    await expect(page.locator("html")).toHaveAttribute("dir", item.dir);
    await expect(page.getByText(/Choose files|No file chosen/)).toHaveCount(0);

    const input = page.getByLabel(item.label);
    await expect(input).toHaveCount(1);
    await expect(input).toHaveAttribute("type", "file");

    const picker = page.getByTestId("file-picker");
    await expect(picker).toBeVisible();
    await expect(picker).toContainText(item.prompt);

    const nativeStyle = await input.evaluate((element) => {
      const style = getComputedStyle(element);
      const box = element.getBoundingClientRect();
      return {
        opacity: style.opacity,
        position: style.position,
        width: box.width,
        height: box.height,
      };
    });
    expect(Number(nativeStyle.opacity)).toBeLessThanOrEqual(0.01);
    expect(nativeStyle.position).toBe("absolute");
    expect(nativeStyle.width).toBeLessThanOrEqual(2);
    expect(nativeStyle.height).toBeLessThanOrEqual(2);

    await input.focus();
    await expect(input).toBeFocused();
    const outline = await picker.evaluate((element) => {
      const style = getComputedStyle(element);
      return { style: style.outlineStyle, width: style.outlineWidth };
    });
    expect(outline.style).not.toBe("none");
    expect(outline.width).not.toBe("0px");

    const chooserPromise = page.waitForEvent("filechooser");
    await picker.click();
    const chooser = await chooserPromise;
    expect(chooser.isMultiple()).toBe(true);

    await context.close();
  }
});

test("test_cv_failure_recovery_and_persisted_editable_draft: per-file error, paste/manual recovery, autosave and reload", async ({
  page,
}) => {
  const api = await openOnboarding(page, "/onboarding", { savedRemoteModel: true });

  await page.getByLabel("Upload CV files").setInputFiles({
    name: "cv.pdf",
    mimeType: "application/pdf",
    buffer: Buffer.from("%PDF-1.4 sample"),
  });
  await readWithConsent(page);

  const recovery = page.getByTestId("onboarding-recovery");
  await expect(recovery).toBeVisible();
  await expect(recovery).toContainText("cv.pdf");
  await expect(recovery).toContainText(/document parser/i);
  await expect(recovery).toContainText(/paste/i);
  await expect(recovery).toContainText(/manual/i);

  await enterManually(page);
  await page.getByLabel("Target roles").fill("Backend Engineer, Platform Engineer");
  await page.getByLabel("Locations").fill("Tel Aviv");
  await page.getByRole("checkbox", { name: "Remote" }).check();
  await expect(page.getByTestId("draft-status")).toHaveText(/^Saved$/, { timeout: 5000 });

  const autosave = api.log.commits.at(-1);
  expect(autosave?.complete).toBe(false);
  expect(autosave?.profile?.role_titles).toEqual([
    "Backend Engineer",
    "Platform Engineer",
  ]);

  await page.reload();
  await enterManually(page);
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
  await enterManually(page);

  await page.getByLabel("Full name").fill("Dana Levi");
  await page.getByLabel("Target roles").fill("Product Manager");
  await page.getByLabel("Locations").fill("Haifa");
  await page.getByRole("button", { name: "Looks right, continue" }).click();

  await expect(page.getByRole("group", { name: "Job sources" })).toBeVisible();
  await expect(page.getByTestId("onboarding-step-sources").getByRole("checkbox", { checked: false })).toHaveCount(4);

  await expect(page.getByRole("heading", { name: "AI model" })).toBeVisible();
  await page.getByLabel("AI provider").selectOption("none");
  await page.getByRole("button", { name: "Finish", exact: true }).click();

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
  const next = page.getByTestId("next-step");
  await expect(next).toContainText("Nothing has been collected yet");
  const collect = next.getByRole("link", { name: "Collect jobs" });
  await expect(collect).toBeVisible();
  await expect(collect).toHaveAttribute("href", "/ingest");

  await page.goto("/onboarding");
  await expect(
    page.getByRole("heading", { level: 1, name: "Onboarding complete" }),
  ).toBeVisible();
  await expect(page.getByRole("link", { name: "Go to Today" })).toBeVisible();
});

test("test_skipping_sources_is_not_an_explicit_all_off_choice", async ({ page }) => {
  const api = await openOnboarding(page);
  await enterManually(page);

  await page.getByLabel("Target roles").fill("Role Kept");
  await page.getByRole("button", { name: "Looks right, continue" }).click();
  await page.getByRole("button", { name: "Skip this step" }).click();
  await page.getByLabel("AI provider").selectOption("none");
  await page.getByRole("button", { name: "Finish", exact: true }).click();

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
  await enterManually(page);

  await page.getByLabel("Target roles").fill("Staff Engineer");
  await page.getByRole("button", { name: "Looks right, continue" }).click();
  await page.getByLabel("AI provider").selectOption("none");
  await page.getByRole("button", { name: "Finish", exact: true }).click();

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

test("test_settings_pending_retry_uses_server_version_and_never_rewrites_profile", async ({
  page,
}) => {
  const api = await openOnboarding(page, "/onboarding", {
    settingsPendingVersion: 1,
  });
  await enterManually(page);

  await page.getByLabel("Target roles").fill("Data Engineer");
  await page.getByRole("button", { name: "Looks right, continue" }).click();
  await page.getByLabel("AI provider").selectOption("none");
  await page.getByRole("button", { name: "Finish", exact: true }).click();

  const pending = page.getByTestId("onboarding-pending");
  await expect(pending).toBeVisible();
  await expect(pending).toContainText(/profile is saved/i);
  expect(api.state.profileWrites).toBe(1);
  expect(api.log.commits[0]?.expected_profile_version).toBe(0);

  await page.getByRole("button", { name: "Retry save" }).click();
  await expect(page).toHaveURL(/\/$/);
  const finals = api.log.commits.filter((entry) => entry.complete === true);
  expect(finals.length).toBe(2);
  expect(finals[0]?.expected_profile_version).toBe(0);
  expect(finals[1]?.expected_profile_version).toBe(1);
  expect(api.state.profileWrites).toBe(1);

  await page.goto("/onboarding");
  await expect(
    page.getByRole("heading", { level: 1, name: "Onboarding complete" }),
  ).toBeVisible();
  await expect(page.getByRole("link", { name: "Go to Today" })).toBeVisible();
});

test("test_settings_pending_without_profile_uses_truthful_copy", async ({ page }) => {
  const api = await openOnboarding(page, "/onboarding", {
    settingsPendingNoProfile: true,
  });

  await page.getByRole("button", { name: "Skip this step" }).click();
  await page.getByRole("button", { name: "Skip this step" }).click();
  await page.getByLabel("AI provider").selectOption("none");
  await page.getByRole("button", { name: "Finish", exact: true }).click();

  const pending = page.getByTestId("onboarding-pending");
  await expect(pending).toBeVisible();
  await expect(pending).toContainText(/No profile data was written/i);
  expect(api.state.profileWrites).toBe(0);

  await page.getByRole("button", { name: "Retry save" }).click();
  await expect(page).toHaveURL(/\/$/);
  expect(api.state.profileWrites).toBe(0);
});

test("test_generic_draft_503_does_not_claim_profile_was_saved", async ({ page }) => {
  const api = await openOnboarding(page, "/onboarding", {
    draftSave503Once: true,
  });
  await enterManually(page);

  await page.getByLabel("Target roles").fill("Retry Writer");
  await expect(page.getByTestId("draft-status")).toHaveText(/Save failed/i);
  await expect(page.getByTestId("onboarding-pending")).toHaveCount(0);
  await expect(page.getByText(/profile is saved/i)).toHaveCount(0);

  await page.getByTestId("draft-retry").click();
  await expect(page.getByTestId("draft-status")).toHaveText(/^Saved$/i);
  expect(api.log.commits.some((entry) => entry.complete === false)).toBe(true);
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
  await page.getByRole("button", { name: "Retry", exact: true }).click();
  await expect(page.getByTestId("today-queue")).toBeVisible();
  await expect(page).toHaveURL(/\/$/);
});

test("test_invalid_salary_after_saved_draft_is_blocked_never_saving_then_saves_all", async ({
  page,
}) => {
  const api = await openOnboarding(page);
  await enterManually(page);

  await page.getByLabel("Target roles").fill("Saved Role");
  await expect(page.getByTestId("draft-status")).toHaveText(/^Saved$/i);
  const commitsBefore = api.log.commits.length;

  await page.getByLabel("Locations").fill("Haifa");
  await page.getByLabel("Minimum salary").fill("abc");
  await expect(page.getByTestId("salary-error-minimum")).toBeVisible();
  await expect(page.getByTestId("draft-status")).toHaveText(/Not saved/i);
  await expect(page.getByTestId("draft-status")).not.toHaveText(/Saving/i);

  await page.waitForTimeout(1_000);
  expect(api.log.commits.length).toBe(commitsBefore);

  await page.getByLabel("Minimum salary").fill("1000");
  await expect(page.getByTestId("draft-status")).toHaveText(/^Saved$/i, {
    timeout: 8_000,
  });

  const last = api.log.commits
    .filter((entry) => entry.complete === false)
    .at(-1);
  expect(last?.profile?.locations).toEqual(["Haifa"]);
  expect(last?.profile?.salary).toEqual({
    minimum: 1000,
    maximum: null,
    currency: "USD",
    period: "year",
  });
});

test("test_reset_waits_for_in_flight_draft_save_and_leaves_no_draft", async ({
  page,
}) => {
  const api = await openOnboarding(page, "/onboarding", {
    firstDraftCommitDelayMs: 2_500,
  });
  await enterManually(page);

  await page.getByLabel("Target roles").fill("Delayed Role");
  await expect.poll(() => api.log.commits.length).toBe(1);
  await expect(page.getByTestId("draft-status")).toHaveText(/Saving/i);

  await page.getByRole("button", { name: "Reset saved answers" }).click();
  await page.getByLabel("Locations").fill("After reset");

  await expect
    .poll(
      () => api.log.responses.filter((entry) => entry.action === "commit").length,
      { timeout: 8_000 },
    )
    .toBe(1);
  await expect.poll(() => api.log.resets, { timeout: 8_000 }).toBe(1);
  await enterManually(page);
  await expect.poll(() => page.getByLabel("Target roles").inputValue(), {
    timeout: 8_000,
  }).toBe("");

  await page.waitForTimeout(300);
  expect(api.state.draft).toBeNull();
  const commitsAfterReset = api.log.commits.length;
  await page.waitForTimeout(1_000);
  expect(api.log.commits.length).toBe(commitsAfterReset);
  await expect(page.getByTestId("draft-status")).toHaveAttribute("data-state", "idle");

  await page.reload();
  await enterManually(page);
  await expect(page.getByLabel("Target roles")).toHaveValue("");
  await expect(page.getByLabel("Locations")).toHaveValue("");
  await expect(page.getByTestId("draft-status")).toHaveAttribute("data-state", "idle");
  expect(api.state.draft).toBeNull();
});

test("test_edit_mode_hides_skip_controls_and_finish_commits_the_edit", async ({
  page,
}) => {
  const api = await openOnboarding(page, "/onboarding", { initialized: true });

  await expect(
    page.getByRole("heading", { level: 1, name: "Onboarding complete" }),
  ).toBeVisible();
  await page.getByRole("button", { name: "Edit profile and sources" }).click();
  await expect(page.getByTestId("onboarding-step-check")).toBeVisible();
  await expect(page.getByRole("button", { name: "Skip this step" })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Skip all steps" })).toHaveCount(0);

  await page.getByLabel("Target roles").fill("Updated Role");
  await page.getByRole("button", { name: "Looks right, continue" }).click();
  const connect = page.getByTestId("onboarding-step-connect");
  await expect(connect.getByTestId("onboarding-step-sources")).toBeVisible();
  await expect(connect.getByTestId("onboarding-step-ai")).toBeVisible();
  await expect(page.getByRole("button", { name: "Skip this step" })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Skip all steps" })).toHaveCount(0);

  await page.getByRole("button", { name: "Finish", exact: true }).click();
  await expect(page).toHaveURL(/\/$/);
  const finalCommit = api.log.commits.filter((entry) => entry.complete === true).at(-1);
  expect(finalCommit?.profile?.role_titles).toEqual(["Updated Role"]);
  expect(api.log.skips).toHaveLength(0);
});

test("test_duplicate_skills_and_oversized_summary_are_blocked_then_deduped", async ({
  page,
}) => {
  const api = await openOnboarding(page);
  await enterManually(page);

  await page.getByLabel("Target roles").fill("Engineer");
  await expect(page.getByTestId("draft-status")).toHaveText(/^Saved$/i);
  const commitsBefore = api.log.commits.length;

  await page.getByLabel("Skills").fill("Python, Python, React");
  await page.getByLabel("Summary").fill("x".repeat(4001));
  await expect(page.getByTestId("profile-error-summary")).toContainText(/4000/);
  await expect(page.getByTestId("draft-status")).toHaveText(/Not saved/i);
  await expect(page.getByTestId("draft-retry")).toHaveCount(0);

  await page.getByRole("button", { name: "Looks right, continue" }).click();
  await expect(page.getByTestId("onboarding-step-check")).toBeVisible();
  await page.waitForTimeout(1_000);
  expect(api.log.commits.length).toBe(commitsBefore);

  await page.getByLabel("Summary").fill("Short summary");
  await expect(page.getByTestId("draft-status")).toHaveText(/^Saved$/i, {
    timeout: 8_000,
  });
  const last = api.log.commits
    .filter((entry) => entry.complete === false)
    .at(-1);
  expect(last?.profile?.skills).toEqual(["Python", "React"]);
  expect(last?.profile?.summary).toBe("Short summary");
});

test("test_loc_shaped_422_maps_the_field_without_server_prose_or_retry", async ({
  page,
}) => {
  const api = await openOnboarding(page, "/onboarding", { commit422Once: true });
  await enterManually(page);

  await page.getByLabel("Skills").fill("Rejected Skill");
  const panel = page.getByTestId("profile-field-errors");
  await expect(panel).toBeVisible();
  await expect(panel).toContainText("Skills");
  await expect(panel).not.toContainText(/String should have at most/);
  await expect(page.getByTestId("draft-retry")).toHaveCount(0);

  await page.getByLabel("Skills").fill("Accepted Skill");
  await expect(page.getByTestId("draft-status")).toHaveText(/^Saved$/i, {
    timeout: 8_000,
  });
  const last = api.log.commits
    .filter((entry) => entry.complete === false)
    .at(-1);
  expect(last?.profile?.skills).toEqual(["Accepted Skill"]);
});

test("test_terminal_finish_waits_for_in_flight_autosave_and_leaves_no_draft", async ({
  page,
}) => {
  let release: () => void = () => undefined;
  const gate = new Promise<void>((resolve) => {
    release = resolve;
  });
  const api = await openOnboarding(page, "/onboarding", {
    draftCommitGate: gate,
    draftCommitGateAt: 3,
  });
  await enterManually(page);

  await page.getByLabel("Target roles").fill("Terminal Role");
  await expect(page.getByTestId("draft-status")).toHaveText(/^Saved$/i);
  await page.getByRole("button", { name: "Looks right, continue" }).click();
  await expect(page.getByTestId("draft-status")).toHaveText("Saved");
  await page.getByLabel("AI provider").selectOption("openai");

  await expect.poll(() => api.log.commits.length).toBe(3);
  await page.getByRole("button", { name: "Finish", exact: true }).click();
  await page.waitForTimeout(300);
  expect(api.log.commits.filter((entry) => entry.complete === true)).toHaveLength(0);

  release();
  await expect(page).toHaveURL(/\/$/);
  await page.waitForTimeout(500);
  expect(api.log.commits.filter((entry) => entry.complete === true)).toHaveLength(1);
  expect(api.state.draft).toBeNull();
});

test("test_terminal_skip_all_waits_for_in_flight_autosave", async ({ page }) => {
  let release: () => void = () => undefined;
  const gate = new Promise<void>((resolve) => {
    release = resolve;
  });
  const api = await openOnboarding(page, "/onboarding", {
    draftCommitGate: gate,
    draftCommitGateAt: 2,
  });
  await enterManually(page);

  await page.getByLabel("Target roles").fill("First Role");
  await expect(page.getByTestId("draft-status")).toHaveText(/^Saved$/i);
  await page.getByLabel("Headline").fill("Queued headline");
  await expect.poll(() => api.log.commits.length).toBe(2);

  await page.getByRole("button", { name: "Skip all steps" }).click();
  await page.waitForTimeout(300);
  expect(api.log.skips).toHaveLength(0);

  release();
  await expect(page).toHaveURL(/\/$/);
  await page.waitForTimeout(500);
  expect(api.log.skips).toHaveLength(1);
  expect(api.state.draft).toBeNull();
});

test("test_failed_extraction_preserves_files_for_retry", async ({ page }) => {
  const api = await openOnboarding(page, "/onboarding", {
    extractLimitsError: true, savedRemoteModel: true,
  });

  await page.getByLabel("Upload CV files").setInputFiles({
    name: "cv.pdf",
    mimeType: "application/pdf",
    buffer: Buffer.from("%PDF-1.4 sample"),
  });
  await readWithConsent(page);
  await expect(page.getByTestId("extraction-errors")).toBeVisible();
  await expect(page.getByRole("button", { name: "Remove cv.pdf" })).toBeVisible();

  await readWithConsent(page);
  await expect.poll(() => api.log.extracts.length).toBe(2);
  for (const request of api.log.extracts) {
    expect(request.confirm_remote_cv).toBe(true);
    expect(request.remote_cv_consent_for).toEqual(remoteTarget);
    expect(request.files).toEqual([{
      name: "cv.pdf",
      content_base64: Buffer.from("%PDF-1.4 sample").toString("base64"),
    }]);
  }
  await expect(page.getByRole("button", { name: "Remove cv.pdf" })).toBeVisible();
});

test("test_navigation_moves_focus_to_the_new_step", async ({ page }) => {
  await openOnboarding(page);
  await enterManually(page);

  await page.getByLabel("Target roles").fill("Focus Role");
  await page.getByRole("button", { name: "Looks right, continue" }).click();
  await expect(page.getByTestId("onboarding-step-connect")).toBeFocused();

  await page.getByRole("button", { name: "Back" }).click();
  await expect(page.getByTestId("onboarding-step-check")).toBeFocused();

  await page.getByRole("button", { name: "Back", exact: true }).click();
  await expect(page.getByTestId("onboarding-step-profile")).toBeFocused();
  await enterManually(page);
  await expect(page.getByTestId("onboarding-step-check")).toBeFocused();
});

test("test_autosave_serializes_concurrent_edits: a later edit is never dropped or shown as saved early", async ({
  page,
}) => {
  let release: () => void = () => undefined;
  const gate = new Promise<void>((resolve) => {
    release = resolve;
  });
  const api = await openOnboarding(page, "/onboarding", {
    firstDraftCommitGate: gate,
  });
  await enterManually(page);

  await page.getByLabel("Target roles").fill("Alpha");
  await expect.poll(() => api.log.commits.length).toBe(1);
  await expect(page.getByTestId("draft-status")).toHaveText(/Saving/i);

  await page.getByLabel("Locations").fill("Beta");
  release();

  await expect(page.getByTestId("draft-status")).toHaveText(/^Saved$/i, {
    timeout: 8_000,
  });
  const drafts = api.log.commits.filter((entry) => entry.complete === false);
  expect(drafts.length).toBeGreaterThanOrEqual(2);
  const last = drafts.at(-1);
  expect(last?.profile?.role_titles).toEqual(["Alpha"]);
  expect(last?.profile?.locations).toEqual(["Beta"]);
});

test("test_failed_draft_save_blocks_navigation_and_retries_without_losing_edits", async ({
  page,
}) => {
  const api = await openOnboarding(page, "/onboarding", {
    draftSaveFailures: 4,
  });
  await enterManually(page);

  await page.getByLabel("Target roles").fill("Resilient Engineer");
  await expect(page.getByTestId("draft-status")).toHaveText(/Save failed/i);

  await page.getByRole("button", { name: "Looks right, continue" }).click();
  await expect(page.getByTestId("onboarding-step-check")).toBeVisible();
  await expect(page.getByTestId("onboarding-step-sources")).toHaveCount(0);
  await expect(page.getByTestId("draft-retry")).toBeVisible();

  // The progress indicator is read-only. A second Continue attempt must
  // still flush the draft, and neither Continue nor Skip may bypass failure.
  await page.getByRole("button", { name: "Looks right, continue" }).click();
  await expect.poll(() => api.log.commits.length).toBe(3);
  await expect(page.getByTestId("draft-status")).toHaveText("Save failed");
  await expect(page.getByTestId("onboarding-step-check")).toBeVisible();
  expect(api.log.commits.filter((entry) => entry.complete === true)).toHaveLength(0);

  await page.getByRole("button", { name: "Skip this step" }).click();
  await expect.poll(() => api.log.commits.length).toBe(4);
  await expect(page.getByTestId("draft-status")).toHaveText("Save failed");
  await expect(page.getByTestId("onboarding-step-check")).toBeVisible();
  expect(api.log.skips).toHaveLength(0);

  await page.getByTestId("draft-retry").click();
  await expect(page.getByTestId("draft-status")).toHaveText(/^Saved$/i);
  await page.reload();
  await enterManually(page);
  await expect(page.getByLabel("Target roles")).toHaveValue("Resilient Engineer");
});

test("test_hidden_profile_fields_survive_visible_edits", async ({ page }) => {
  const hidden: CandidateProfile = {
    ...EMPTY_PROFILE,
    full_name: "Hidden Fields",
    role_titles: ["Engineer"],
    locations: ["Haifa"],
    seniority: "senior",
    equity: { minimum_percent: 5, required: true },
    dealbreakers: ["No on-call"],
  };
  const api = await openOnboarding(page, "/onboarding", { draftProfile: hidden });
  await enterManually(page);

  await expect(page.getByLabel("Full name")).toHaveValue("Hidden Fields");
  await page.getByLabel("Locations").fill("Tel Aviv");
  await expect(page.getByTestId("draft-status")).toHaveText(/^Saved$/i);

  const withProfile = api.log.commits
    .filter((entry) => entry.complete === false && entry.profile !== undefined)
    .at(-1);
  expect(withProfile?.profile?.seniority).toBe("senior");
  expect(withProfile?.profile?.equity).toEqual({
    minimum_percent: 5,
    required: true,
  });
  expect(withProfile?.profile?.dealbreakers).toEqual(["No on-call"]);
});

test("test_clearing_every_visible_field_sends_an_explicit_empty_profile", async ({
  page,
}) => {
  const filled: CandidateProfile = {
    ...EMPTY_PROFILE,
    full_name: "Clear Me",
    headline: "Headline",
    role_titles: ["Role"],
    locations: ["Location"],
    work_modes: ["remote"],
    skills: ["Skill"],
    summary: "Summary",
    salary: { minimum: 1000, maximum: 2000, currency: "USD", period: "year" },
  };
  const api = await openOnboarding(page, "/onboarding", { draftProfile: filled });
  await enterManually(page);

  await clearVisibleProfile(page);
  await expect(page.getByTestId("draft-status")).toHaveText(/^Saved$/i);

  const drafts = api.log.commits.filter(
    (entry) => entry.complete === false && entry.profile !== undefined,
  );
  expect(drafts.length).toBeGreaterThan(0);
  expect(drafts.at(-1)?.profile).toEqual(EMPTY_PROFILE);

  await page.getByRole("button", { name: "Looks right, continue" }).click();
  await page.getByLabel("AI provider").selectOption("none");
  await page.getByRole("button", { name: "Finish", exact: true }).click();
  await expect(page).toHaveURL(/\/$/);
  const finalCommit = api.log.commits.filter((entry) => entry.complete === true).at(-1);
  expect(finalCommit?.profile).toEqual(EMPTY_PROFILE);
  expect(api.state.profile).toEqual(EMPTY_PROFILE);
});

test("test_source_only_edits_do_not_create_or_wipe_a_profile", async ({ page }) => {
  const existing: CandidateProfile = {
    ...EMPTY_PROFILE,
    full_name: "Keep Me",
    role_titles: ["Existing Role"],
  };
  const api = await openOnboarding(page, "/onboarding", {
    draftProfile: existing,
  });
  await enterManually(page);

  await page.getByRole("button", { name: "Looks right, continue" }).click();
  const greenhouse = page.getByRole("checkbox", { name: "Greenhouse" });
  await greenhouse.click();
  await expect(greenhouse).toBeChecked();
  await expect(page.getByTestId("draft-status")).toHaveText(/^Saved$/i);
  expect(api.state.draft?.sources.greenhouse).toBe(true);
  expect(api.state.draft?.extracted).toEqual(existing);

  const drafts = api.log.commits.filter((entry) => entry.complete === false);
  expect(drafts.length).toBeGreaterThan(0);
  for (const entry of drafts) {
    expect(entry.profile).toBeUndefined();
  }
});

test("test_salary_validation_blocks_continue_and_finish_and_shows_inline_errors", async ({
  page,
}) => {
  const api = await openOnboarding(page);
  await enterManually(page);

  await page.getByLabel("Minimum salary").fill("abc");
  await expect(page.getByTestId("salary-error-minimum")).toContainText(/whole number/i);
  await page.getByRole("button", { name: "Looks right, continue" }).click();
  await expect(page.getByTestId("onboarding-step-check")).toBeVisible();
  expect(api.log.commits.filter((entry) => entry.complete === true)).toHaveLength(0);

  await page.getByLabel("Minimum salary").fill("1000");
  await page.getByLabel("Maximum salary").fill("abc");
  await expect(page.getByTestId("salary-error-maximum")).toContainText(/whole number/i);

  await page.getByLabel("Maximum salary").fill("500");
  await expect(page.getByTestId("salary-error-maximum")).toContainText(/below the minimum/i);

  await page.getByLabel("Maximum salary").fill("2000");
  await page.getByLabel("Currency").fill("EU");
  await expect(page.getByTestId("salary-error-currency")).toContainText(
    /three-letter currency/i,
  );

  await page.getByLabel("Currency").fill("EUR");
  await page.getByLabel("Minimum salary").fill("");
  await expect(page.getByTestId("salary-error-maximum")).toContainText(/minimum salary/i);

  await page.getByLabel("Minimum salary").fill("1000");
  await page.getByRole("button", { name: "Looks right, continue" }).click();
  await page.getByLabel("AI provider").selectOption("none");
  await page.getByRole("button", { name: "Finish", exact: true }).click();

  await expect(page).toHaveURL(/\/$/);
  const commit = api.log.commits.at(-1);
  expect(commit?.profile?.salary).toEqual({
    minimum: 1000,
    maximum: 2000,
    currency: "EUR",
    period: "year",
  });
});

test("test_connect_finish_is_blocked_until_every_step_is_explicit", async ({
  page,
}) => {
  const api = await openOnboarding(page);
  await enterManually(page);

  await page.getByRole("button", { name: "Looks right, continue" }).click();
  await page.getByRole("button", { name: "Finish", exact: true }).click();

  const blocked = page.getByTestId("finish-blocked");
  await expect(blocked).toBeVisible();
  await expect(blocked).toContainText(/CV and profile/i);
  await expect(page.getByTestId("onboarding-step-check")).toBeVisible();
  await expect(page.getByTestId("onboarding-step-check")).toBeFocused();
  expect(api.log.commits.filter((entry) => entry.complete === true)).toHaveLength(0);

  await page.getByRole("button", { name: "Skip this step" }).click();
  await expect(page.getByTestId("onboarding-step-sources")).toBeVisible();
  await page.getByRole("button", { name: "Skip this step" }).click();
  await expect(page.getByTestId("onboarding-step-ai")).toBeVisible();
  await page.getByLabel("AI provider").selectOption("none");
  await page.getByRole("button", { name: "Finish", exact: true }).click();
  await expect(page).toHaveURL(/\/$/);
});

test("test_draft_conflict_rebase_keeps_edits_and_does_not_initialize", async ({ page }) => {
  const api = await openOnboarding(page, "/onboarding", {
    profileVersion: 2,
    draftConflictVersion: 3,
  });
  await enterManually(page);

  await page.getByLabel("Target roles").fill("Draft Editor");
  const conflict = page.getByTestId("onboarding-conflict");
  await expect(conflict).toBeVisible();
  await expect(conflict).toHaveAttribute("data-mode", "draft");
  await expect(page).toHaveURL(/\/onboarding$/);

  await page.getByRole("button", { name: "Keep my edits on version 3" }).click();
  await expect(conflict).toHaveCount(0);
  await expect(page).toHaveURL(/\/onboarding$/);
  await expect(page.getByLabel("Target roles")).toHaveValue("Draft Editor");

  const drafts = api.log.commits.filter((entry) => entry.complete === false);
  expect(drafts.at(-1)?.expected_profile_version).toBe(3);
  expect(api.state.initialized).toBe(false);
  expect(api.log.commits.filter((entry) => entry.complete === true)).toHaveLength(0);
});

test("test_mixed_pdf_and_text_extraction_is_success_with_warnings", async ({ page }) => {
  const api = await openOnboarding(page, "/onboarding", { savedRemoteModel: true });

  await page.getByLabel("Upload CV files").setInputFiles({
    name: "cv.pdf",
    mimeType: "application/pdf",
    buffer: Buffer.from("%PDF-1.4 sample"),
  });
  await page.getByLabel("Paste CV text").fill("Backend engineer with Python");
  await page.getByRole("button", { name: "Read my CV" }).click();
  await expect(page.getByText(/Tick the consent box beside the model/)).toBeVisible();
  expect(api.log.extracts).toHaveLength(0);
  await readWithConsent(page);

  const warnings = page.getByTestId("extraction-warnings");
  await expect(warnings).toBeVisible();
  await expect(warnings).toContainText(/Finished reading your CV with warnings/i);
  await expect(page.getByTestId("onboarding-step-check")).toContainText("Ada Lovelace");
  expect(api.log.extracts).toHaveLength(1);
  expect(api.log.extracts[0]).toMatchObject({ text: "Backend engineer with Python", confirm_remote_cv: true });
  expect(api.log.extracts[0].remote_cv_consent_for).toEqual(remoteTarget);
  expect(api.log.extracts[0]).not.toHaveProperty("provider");
  await expect(warnings).toContainText("cv.pdf");
  await expect(page.getByTestId("onboarding-recovery")).toHaveCount(0);
  await expect(page.getByText("Reading your CV did not finish")).toHaveCount(0);
  await expect(page.getByText(/No AI result was saved/)).toHaveCount(0);
});

test("test_422_detail_errors_surface_specific_codes", async ({ page }) => {
  await openOnboarding(page, "/onboarding", { extractLimitsError: true, savedRemoteModel: true });

  await page.getByLabel("Paste CV text").fill("Synthetic CV text");
  await readWithConsent(page);
  const errors = page.getByTestId("extraction-errors");
  await expect(errors).toBeVisible();
  await expect(errors).toContainText(/Pasted text is larger than 10 MiB/i);
  await expect(page.getByTestId("onboarding-recovery")).toHaveCount(0);
  await expect(page.getByText(/Reading your CV did not finish/)).toHaveCount(0);
});

test("test_initial_status_timeout_is_retryable_on_home_and_onboarding", async ({ page }) => {
  await mockShell(page);
  await page.route("**/api/onboarding/draft", () => new Promise(() => undefined));
  await page.clock.install();

  // The shared loading copy can appear before RegularHome starts its timeout.
  const landingDraft = page.waitForRequest(
    (request) => request.method() === "GET" && new URL(request.url()).pathname === "/api/onboarding/draft",
  );
  await page.goto("/");
  await landingDraft;
  await expect(page.getByText("Loading your workspace")).toBeVisible();
  await page.clock.fastForward(16_000);
  await expect(page.getByTestId("landing-error")).toBeVisible();
  await expect(page.getByRole("button", { name: "Retry", exact: true })).toBeVisible();

  const onboardingDraft = page.waitForRequest(
    (request) => request.method() === "GET" && new URL(request.url()).pathname === "/api/onboarding/draft",
  );
  await page.goto("/onboarding");
  await onboardingDraft;
  await expect(page.getByText("Loading your saved answers")).toBeVisible();
  await page.clock.fastForward(16_000);
  await expect(page.getByTestId("onboarding-load-error")).toBeVisible();
  await expect(page.getByRole("button", { name: "Retry", exact: true })).toBeVisible();
});

test("test_hung_final_commit_exits_saving_and_permits_retry", async ({ page }) => {
  await openOnboarding(page, "/onboarding", { hangFinalCommitOnce: true });
  await enterManually(page);

  await page.getByLabel("Target roles").fill("Timeout Engineer");
  await page.getByRole("button", { name: "Looks right, continue" }).click();
  await page.getByLabel("AI provider").selectOption("none");
  await expect(page.getByTestId("draft-status")).toHaveText(/^Saved$/i);

  await page.clock.install();
  await page.getByRole("button", { name: "Finish", exact: true }).click();
  await expect(page.getByRole("button", { name: "Finishing setup" })).toBeDisabled();

  await page.clock.fastForward(16_000);
  await expect(page.getByRole("button", { name: "Finish", exact: true })).toBeEnabled();
  await expect(page.getByText(/timed out/i)).toBeVisible();

  await page.getByRole("button", { name: "Finish", exact: true }).click();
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
  await page.getByTestId("account-role").click();
  await page.getByRole("button", { name: "Dark", exact: true }).click();
  await page.keyboard.press("Escape");
  await expect(page.locator("html")).toHaveClass(/dark/);
  await page.waitForTimeout(300);
  expect(await axeViolations(page)).toEqual([]);
  await page.screenshot({
    path: join(process.cwd(), "test-results", "onboarding-dark-1400.png"),
    fullPage: true,
  });
});

