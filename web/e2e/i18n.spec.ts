import { mkdirSync } from "node:fs";
import { join } from "node:path";

import { expect, test, type Page } from "@playwright/test";

import {
  LOCALE_RUNTIME_SOURCE,
  localePath,
  readLocaleCookie,
  resolveLocale,
} from "../lib/locale-core";

const SHOT_DIR = join(process.cwd(), "test-results");
const BASE_URL = process.env.PLAYWRIGHT_BASE_URL ?? "http://127.0.0.1:4173";

async function mockHttpBoundary(page: Page) {
  await page.route(/\/api\/settings$/, (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ experience_mode: "standard" }),
    }),
  );
  await page.route(/\/api\/jobs(?:\?.*)?$/, (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ items: [], total: 0, page: 1, page_size: 20, has_next: false }),
    }),
  );
  await page.route(/\/api\/jobs\/stats(?:\?.*)?$/, (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({ total: 0, scored: 0, min_score: null, max_score: null, avg_score: null }),
    }),
  );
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
  await page.route("**/api/onboarding/draft", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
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

async function screenshot(page: Page, name: string) {
  mkdirSync(SHOT_DIR, { recursive: true });
  await page.screenshot({ path: join(SHOT_DIR, name), fullPage: true });
}

async function hasHorizontalOverflow(page: Page): Promise<boolean> {
  return page.evaluate(
    () => document.documentElement.scrollWidth > document.documentElement.clientWidth,
  );
}

test("first response carries lang and dir for every edition", async ({ page }) => {
  const editions = [
    { path: "/", lang: "en", dir: "ltr", marker: "Today" },
    { path: "/ru", lang: "ru", dir: "ltr", marker: "Сегодня" },
    { path: "/he", lang: "he", dir: "rtl", marker: "היום" },
  ] as const;

  for (const edition of editions) {
    const response = await page.request.get(edition.path);
    expect(response.status(), `${edition.path} must exist`).toBe(200);
    const html = await response.text();
    expect(html).toMatch(
      new RegExp(`<html[^>]*lang="${edition.lang}"[^>]*dir="${edition.dir}"`),
    );
    expect(html).toContain(edition.marker);
    if (edition.path !== "/") {
      expect(html).not.toContain("Not available in this build");
      expect(html).not.toContain("Skip to content");
    }
  }

  const unknown = await page.request.get("/fr");
  expect(unknown.status()).toBe(404);
});

test("Russian edition renders localized shell text and direct path wins", async ({
  context,
  page,
}) => {
  await context.addInitScript(() => localStorage.setItem("hireex.locale", "he"));
  await mockHttpBoundary(page);
  await page.goto("/ru");

  await expect(page.locator("html")).toHaveAttribute("lang", "ru");
  await expect(page.locator("html")).toHaveAttribute("dir", "ltr");
  await expect(page.getByRole("heading", { level: 1, name: "Сегодня" })).toBeVisible();
  const nav = page.getByRole("navigation", { name: "Основная навигация" });
  await expect(nav).toBeVisible();
  await expect(nav.getByRole("link", { name: "Сегодня" })).toHaveAttribute("href", "/ru");
  await expect(nav.getByRole("link", { name: "Вакансии", exact: true })).toHaveAttribute("href", "/ru/jobs");
  await expect(page.getByRole("link", { name: "Перейти к содержимому" })).toHaveCount(1);
  await expect(page.getByTestId("account-role")).toHaveText("Владелец · Администратор");
  await expect(page.getByTestId("shell-health")).toContainText("API готов");
  await expect(page.getByRole("button", { name: "Свернуть навигацию" })).toBeVisible();
  await expect(nav.getByText("Today")).toHaveCount(0);
  await screenshot(page, "shell-1400-ru.png");
});

test("Hebrew edition is RTL from the first response and survives a stored English locale", async ({
  context,
  page,
}) => {
  await context.addInitScript(() => localStorage.setItem("hireex.locale", "en"));
  await mockHttpBoundary(page);
  await page.goto("/he");

  await expect(page.locator("html")).toHaveAttribute("lang", "he");
  await expect(page.locator("html")).toHaveAttribute("dir", "rtl");
  await expect(page.getByRole("heading", { level: 1, name: "היום" })).toBeVisible();
  const nav = page.getByRole("navigation", { name: "ניווט ראשי" });
  await expect(nav).toBeVisible();
  await expect(nav.getByRole("link", { name: "היום" })).toHaveAttribute("href", "/he");
  await expect(nav.getByRole("link", { name: "משרות", exact: true })).toHaveAttribute("href", "/he/jobs");
  await expect(page.getByTestId("account-role")).toHaveText("בעלים · מנהל");
  await expect(page.getByRole("button", { name: "כיווץ הניווט" })).toBeVisible();
  await expect(nav.getByText("Jobs", { exact: true })).toHaveCount(0);
});

test("switching the language control navigates to the matching edition", async ({ page }) => {
  await mockHttpBoundary(page);
  await page.goto("/ru");
  await page.getByTestId("account-role").click();
  await page.getByLabel("Язык").selectOption("he");
  await expect(page).toHaveURL(/\/he$/);
  await expect(page.locator("html")).toHaveAttribute("lang", "he");
  await expect(page.locator("html")).toHaveAttribute("dir", "rtl");
  await expect(page.getByRole("heading", { level: 1, name: "היום" })).toBeVisible();
});

test("Hebrew has no horizontal overflow at 320 and 375, drawer included", async ({
  page,
}) => {
  await mockHttpBoundary(page);

  for (const width of [320, 375]) {
    await page.setViewportSize({ width, height: 740 });
    await page.goto("/he");
    await expect(page.getByRole("heading", { level: 1, name: "היום" })).toBeVisible();
    await expect.poll(() => hasHorizontalOverflow(page)).toBe(false);
    await screenshot(page, `shell-${width}-he.png`);

    const trigger = page.getByRole("button", { name: "פתיחת הניווט" });
    await expect(trigger).toBeVisible();
    await trigger.click();
    const dialog = page.getByRole("dialog", { name: "ניווט" });
    await expect(dialog).toBeVisible();
    await expect(dialog.getByRole("link", { name: "משרות", exact: true })).toHaveAttribute("href", "/he/jobs");
    await expect(dialog.locator('[aria-disabled="true"]')).toHaveCount(0);
    await expect(dialog).not.toContainText(
      "לצד יעדים לא זמינים מופיעה הסיבה שאי אפשר לפתוח אותם.",
    );
    await expect(dialog).toContainText("לחץ Escape");
    await expect.poll(() => hasHorizontalOverflow(page)).toBe(false);
    const box = await dialog.boundingBox();
    expect(box?.x ?? -1).toBeGreaterThanOrEqual(0);
    expect((box?.x ?? 0) + (box?.width ?? 0)).toBeLessThanOrEqual(width + 0.5);
    await screenshot(page, `shell-${width}-he-drawer.png`);
    await page.keyboard.press("Escape");
    await expect(dialog).toBeHidden();
  }
});


test("stored Hebrew on the prefix-free root redirects to /he without a mixed page", async ({
  context,
  page,
}) => {
  await context.addInitScript(() => localStorage.setItem("hireex.locale", "he"));
  await mockHttpBoundary(page);
  await page.goto("/");

  await expect(page).toHaveURL(/\/he$/);
  await expect(page.locator("html")).toHaveAttribute("lang", "he");
  await expect(page.locator("html")).toHaveAttribute("dir", "rtl");
  await expect(page).toHaveTitle("Hireex — חיפוש עבודה");
  await expect(page.getByRole("heading", { level: 1, name: "היום" })).toBeVisible();
  const body = await page.locator("body").innerText();
  const nav = page.getByRole("navigation", { name: "ניווט ראשי" });
  await expect(nav.getByRole("link", { name: "משרות", exact: true })).toHaveAttribute("href", "/he/jobs");
  await expect(nav.getByText("Today", { exact: true })).toHaveCount(0);
  expect(body).not.toContain("Your decision queue and the next action");
  expect(body).not.toContain("Not available in this build");
});

test("a Hebrew locale cookie alone redirects the root to /he", async ({ context, page }) => {
  await context.addCookies([{ name: "hireex.locale", value: "he", url: BASE_URL }]);
  await mockHttpBoundary(page);
  await page.goto("/");

  await expect(page).toHaveURL(/\/he$/);
  await expect(page.locator("html")).toHaveAttribute("lang", "he");
  await expect(page.getByRole("heading", { level: 1, name: "היום" })).toBeVisible();
});

test("a Hebrew browser preference redirects the root to /he", async ({ browser }) => {
  const context = await browser.newContext({ locale: "he-IL" });
  const page = await context.newPage();
  await mockHttpBoundary(page);
  await page.goto(`${BASE_URL}/`);

  await expect(page).toHaveURL(/\/he$/);
  await expect(page.locator("html")).toHaveAttribute("dir", "rtl");
  await expect(page.getByRole("heading", { level: 1, name: "היום" })).toBeVisible();
  await context.close();
});

test("a direct /ru path wins over a stored Hebrew preference", async ({ context, page }) => {
  await context.addInitScript(() => localStorage.setItem("hireex.locale", "he"));
  await mockHttpBoundary(page);
  await page.goto("/ru");

  await expect(page).toHaveURL(/\/ru$/);
  await expect(page.locator("html")).toHaveAttribute("lang", "ru");
  await expect(page.getByRole("heading", { level: 1, name: "Сегодня" })).toBeVisible();
});

test("the English root stays English without stored preferences", async ({ page }) => {
  await mockHttpBoundary(page);
  await page.goto("/");

  await expect(page).toHaveURL(/\/$/);
  await expect(page.locator("html")).toHaveAttribute("lang", "en");
  await expect(page.locator("html")).toHaveAttribute("dir", "ltr");
  await expect(page.getByRole("heading", { level: 1, name: "Today" })).toBeVisible();
  await expect(page).toHaveTitle("Hireex");
  await screenshot(page, "shell-1400-en.png");
});

test("static server normalizes /ru/ and /he/ while preserving query and hash", async ({
  page,
}) => {
  await mockHttpBoundary(page);
  await page.goto("/ru/?tab=jobs#top");
  await expect(page).toHaveURL(/\/ru\?tab=jobs#top$/);
  await expect(page.locator("html")).toHaveAttribute("lang", "ru");
  await expect(page.getByRole("heading", { level: 1, name: "Сегодня" })).toBeVisible();

  await page.goto("/he/?tab=jobs#top");
  await expect(page).toHaveURL(/\/he\?tab=jobs#top$/);
  await expect(page.locator("html")).toHaveAttribute("lang", "he");
  await expect(page.getByRole("heading", { level: 1, name: "היום" })).toBeVisible();

  const ruRedirect = await page.request.get("/ru/?tab=jobs", { maxRedirects: 0 });
  expect(ruRedirect.status()).toBe(308);
  expect(ruRedirect.headers()["location"]).toBe("/ru?tab=jobs");
  const heRedirect = await page.request.get("/he/", { maxRedirects: 0 });
  expect(heRedirect.status()).toBe(308);
  expect(heRedirect.headers()["location"]).toBe("/he");
});

test("not-found pages hydrate localizations without errors over an English first byte", async ({
  page,
}) => {
  const pageErrors: string[] = [];
  const consoleErrors: string[] = [];
  page.on("pageerror", (error) => pageErrors.push(error.message));
  page.on("console", (message) => {
    if (message.type() === "error") {
      consoleErrors.push(message.text());
    }
  });

  const cases = [
    {
      path: "/ru/does-not-exist",
      lang: "ru",
      dir: "ltr",
      heading: "Страница не найдена",
      title: "Hireex — Страница не найдена",
    },
    {
      path: "/he/does-not-exist",
      lang: "he",
      dir: "rtl",
      heading: "הדף לא נמצא",
      title: "Hireex — הדף לא נמצא",
    },
    {
      path: "/does-not-exist",
      lang: "en",
      dir: "ltr",
      heading: "Page not found",
      title: "Hireex — Page not found",
    },
  ] as const;

  for (const item of cases) {
    const raw = await page.request.get(item.path);
    expect(raw.status()).toBe(404);
    const html = await raw.text();
    expect(html, "a single static 404.html is honestly English first").toMatch(
      /<html\b[^>]*\blang="en"/,
    );
    expect(html).toContain("Page not found");
    expect(html).toContain("hireex.theme");
    if (item.lang !== "en") {
      expect(html).not.toContain(item.heading);
    }

    const response = await page.goto(item.path);
    expect(response?.status()).toBe(404);
    await expect(page.locator("html")).toHaveAttribute("lang", item.lang);
    await expect(page.locator("html")).toHaveAttribute("dir", item.dir);
    await expect(page.getByRole("heading", { level: 1, name: item.heading })).toBeVisible();
    await expect(page).toHaveTitle(item.title);
  }

  expect(pageErrors).toEqual([]);
  expect(
    consoleErrors.filter((text) => /418|hydrat|Minified React error/i.test(text)),
  ).toEqual([]);
});

test("stored Hebrew does not redirect a future non-edition route", async ({ context, page }) => {
  await context.addInitScript(() => localStorage.setItem("hireex.locale", "he"));
  await mockHttpBoundary(page);

  const response = await page.goto("/future-page");
  expect(response?.status()).toBe(404);
  await expect(page).toHaveURL(/\/future-page$/);
  await expect(page.locator("html")).toHaveAttribute("lang", "en");
  await expect(page.getByRole("heading", { level: 1, name: "Page not found" })).toBeVisible();
});

test("inline bootstrap runtime stays in parity with the typed locale runtime", async ({
  page,
}) => {
  const cases = [
    { pathname: "/" },
    { pathname: "/", stored: "he" },
    { pathname: "/", cookie: "ru" },
    { pathname: "/", acceptLanguage: "fr;q=1, he;q=0.6" },
    { pathname: "/ru", stored: "en" },
    { pathname: "/jobs", stored: "he" },
    { pathname: "/", stored: "fr", acceptLanguage: "ru;q=0.4, he;q=0.8" },
    { pathname: "/he/anything" },
    { pathname: "/", acceptLanguage: "he;q=0" },
  ];

  const browser = await page.evaluate(
    ({ source, inputs }) => {
      const runtime = new Function(`return ${source}`)();
      return {
        resolved: inputs.map((input) => runtime.resolveLocale(input)),
        path: runtime.localePath("ru", "/jobs?tab=1#top"),
        cookie: runtime.readLocaleCookie("a=1; hireex.locale=he; b=2"),
      };
    },
    { source: LOCALE_RUNTIME_SOURCE, inputs: cases },
  );

  expect(browser.resolved).toEqual(cases.map((input) => resolveLocale(input)));
  expect(browser.path).toBe(localePath("ru", "/jobs?tab=1#top"));
  expect(browser.cookie).toBe(readLocaleCookie("a=1; hireex.locale=he; b=2"));
});

for (const edition of [
  { locale: "ru", heading: "Администрирование", dir: "ltr" },
  { locale: "he", heading: "ניהול", dir: "rtl" },
] as const) {
  test(`stored ${edition.locale} preference selects the existing admin edition`, async ({
    context,
    page,
  }) => {
    await context.addInitScript((locale) => {
      localStorage.setItem("hireex.locale", locale);
    }, edition.locale);
    await mockHttpBoundary(page);
    await page.route("**/api/admin/monitoring", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          checked_at: "2026-12-09T00:00:00Z",
          database_ok: true,
          users_total: 0,
          users_active: 0,
          active_sessions: 0,
          open_discovery_runs: 0,
          jobs_total: 0,
          last_audit_at: null,
          redis: {},
        }),
      }),
    );
    await page.goto("/admin?tab=users#top");
    await expect(page.getByTestId("admin-page")).toBeVisible();
    await expect(page).toHaveURL(
      new RegExp(`/${edition.locale}/admin\\?tab=users#top$`),
    );
    await expect(page.locator("html")).toHaveAttribute("lang", edition.locale);
    await expect(page.locator("html")).toHaveAttribute("dir", edition.dir);
    await expect(page.getByRole("heading", { level: 1, name: edition.heading })).toBeVisible();
    await screenshot(page, `admin-preference-${edition.locale}.png`);
  });
}


test("Russian navigation stays within the edition on narrow screens", async ({ page }) => {
  await mockHttpBoundary(page);
  for (const width of [320, 375]) {
    await page.setViewportSize({ width, height: 740 });
    await page.goto("/ru");
    await expect(page.getByRole("heading", { level: 1, name: "Сегодня" })).toBeVisible();
    await expect.poll(() => hasHorizontalOverflow(page)).toBe(false);
    await screenshot(page, `shell-${width}-ru.png`);
    const trigger = page.getByRole("button", { name: "Открыть навигацию" });
    await trigger.click();
    const dialog = page.getByRole("dialog", { name: "Навигация" });
    await expect(dialog).toBeVisible();
    await expect(dialog.getByRole("link", { name: "Вакансии", exact: true })).toHaveAttribute("href", "/ru/jobs");
    await expect.poll(() => hasHorizontalOverflow(page)).toBe(false);
    await screenshot(page, `shell-${width}-ru-drawer.png`);
    await page.keyboard.press("Escape");
    await expect(dialog).toBeHidden();
    await expect(trigger).toBeFocused();
  }
});
