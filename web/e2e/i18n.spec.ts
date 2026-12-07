import { mkdirSync } from "node:fs";
import { join } from "node:path";

import { expect, test, type Page } from "@playwright/test";

const SHOT_DIR = join(process.cwd(), "test-results");
const BASE_URL = process.env.PLAYWRIGHT_BASE_URL ?? "http://127.0.0.1:4173";

async function mockHttpBoundary(page: Page) {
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
  await expect(nav.getByText("Недоступно в этой сборке").first()).toBeVisible();
  await expect(page.getByRole("link", { name: "Перейти к содержимому" })).toHaveCount(1);
  await expect(page.getByTestId("account-role")).toHaveText("Владелец · Администратор");
  await expect(page.getByRole("status")).toContainText("Готово");
  await expect(page.getByRole("button", { name: "Свернуть навигацию" })).toBeVisible();
  await expect(nav.getByText("Today")).toHaveCount(0);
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
  await expect(nav.getByText("מועמדויות")).toBeVisible();
  await expect(nav.getByText("לא זמין בבנייה הזו").first()).toBeVisible();
  await expect(page.getByRole("heading", { level: 2, name: "טרם נבנו" })).toBeVisible();
  await expect(page.getByTestId("account-role")).toHaveText("בעלים · מנהל");
  await expect(page.getByRole("button", { name: "כיווץ הניווט" })).toBeVisible();
  await expect(page.getByText("6 יעדים עדיין לא מוכנים")).toBeVisible();
});

test("switching the language control navigates to the matching edition", async ({ page }) => {
  await mockHttpBoundary(page);
  await page.goto("/ru");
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
    await expect(dialog).toContainText(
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
  expect(body).toContain("הגרסה הזו כוללת את מעטפת האפליקציה");
  expect(body).not.toContain("This build contains the application shell");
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

test("not-found pages are localized for all three locales", async ({ page }) => {
  const cases = [
    { path: "/ru/does-not-exist", heading: "Страница не найдена" },
    { path: "/he/does-not-exist", heading: "הדף לא נמצא" },
    { path: "/does-not-exist", heading: "Page not found" },
  ] as const;

  for (const item of cases) {
    const response = await page.goto(item.path);
    expect(response?.status()).toBe(404);
    await expect(page.getByRole("heading", { level: 1, name: item.heading })).toBeVisible();
  }
});
