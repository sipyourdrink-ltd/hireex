import { expect, test, type Page } from "@playwright/test";

const demo = "https://demo.hireex.ai";
const home = "https://hireex.ai/";
const install = home + "#setup";

const locales = [
  ["en", "Back to home", "Install for free", "Run Hireex locally for free.", "Open navigation"],
  ["ru", "На главную", "Установить бесплатно", "Запустите Hireex у себя локально — бесплатно", "Открыть навигацию"],
  ["he", "לעמוד הבית", "התקנה בחינם", "אפשר להריץ את Hireex במחשב שלכם בחינם.", "פתיחת הניווט"],
] as const;

// Serve the same local export under both origins. No request reaches the public demo.
async function openShell(page: Page, baseURL: string, path: string, origin = demo) {
  const fixtures: Record<string, unknown> = {
    "/api/account": { id: "sample", role: "member", auth_mode: "local", created_at: "2026-12-01T00:00:00Z" },
    "/api/settings": { experience_mode: "standard", auto_pipeline: false },
    "/api/healthz": { ready: true, build: { version: "0.0.0", sha: "dev" } },
    "/api/onboarding/draft": {
      initialized: true, ready: true, needs_onboarding: false, sample_data: false, sample_profile: null,
      draft: null, recovery: [], profile: null, profile_version: null, settings: {},
    },
    "/api/jobs": { items: [], total: 0, page_size: 20, page: 1, has_next: false },
  };
  await page.route("**/*", async (route) => {
    const url = new URL(route.request().url());
    if (url.origin !== origin || route.request().method() !== "GET") return route.abort();
    if (url.pathname.startsWith("/api/")) {
      return url.pathname in fixtures
        ? route.fulfill({ json: fixtures[url.pathname] })
        : route.fulfill({ status: 404, json: {} });
    }
    const local = new URL(baseURL);
    local.pathname = url.pathname;
    local.search = url.search;
    return route.fulfill({ response: await page.request.get(local.toString()) });
  });
  await page.goto(origin + path);
  await expect(page.getByTestId("shell-build-footer")).toBeAttached();
}

test("local installs keep the build link only", async ({ page, baseURL }) => {
  await openShell(page, baseURL!, "/jobs", new URL(baseURL!).origin);
  const siteLinks = page.locator('a[href^="https://hireex.ai/"]');
  await expect(page.getByTestId("app-rail")).toBeVisible();
  await expect(siteLinks).toHaveCount(0);
  await page.setViewportSize({ width: 320, height: 568 });
  await page.getByRole("button", { name: "Open navigation" }).click();
  await expect(page.getByRole("dialog")).toBeVisible();
  await expect(siteLinks).toHaveCount(0);
});

for (const width of [1280, 390, 320]) {
  test.describe(`demo links at ${width}px`, () => {
    const touch = width < 768;
    test.use({ viewport: { width, height: width === 320 ? 568 : 844 }, hasTouch: touch, isMobile: touch });

    for (const [locale, back, setup, hint, menu] of locales) {
      for (const route of ["/onboarding", "/jobs"]) {
        test(`${locale} ${route}`, async ({ page, baseURL }) => {
          const path = (locale === "en" ? "" : "/" + locale) + route;
          await openShell(page, baseURL!, path);
          const panel = touch ? page.getByRole("dialog") : page.getByTestId("app-rail");
          if (touch) await page.getByRole("button", { name: menu }).tap();
          const first = panel.getByRole("link", { name: back, exact: true });
          const second = panel.getByRole("link", { name: setup, exact: true });
          for (const [link, href, text] of [[first, home, back], [second, install, setup]] as const) {
            await expect(link).toHaveAttribute("href", href);
            await expect(link).not.toHaveAttribute("download");
            await expect(link.getByText(text, { exact: true })).toBeInViewport();
          }
          await expect.poll(() => panel.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true);
          await expect(page.locator("html")).toHaveAttribute("dir", locale === "he" ? "rtl" : "ltr");
          await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
          if (touch) {
            await expect(second.getByText(hint, { exact: true })).toBeInViewport();
          } else {
            const tip = page.getByRole("tooltip", { name: hint, exact: true });
            await second.hover();
            await expect(tip).toBeVisible();
            await page.keyboard.press("Escape");
            await page.mouse.move(width / 2, 10, { steps: 8 });
            await expect(tip).toBeHidden();
            await first.focus();
            await page.keyboard.press("Tab");
            await expect(second).toBeFocused();
            await expect(tip).toBeVisible();
            await page.keyboard.press("Escape");
            await panel.locator("button[aria-controls='primary-rail-navigation']").click();
            await expect(panel).toHaveAttribute("data-collapsed", "true");
            await expect.poll(() => panel.evaluate((el) => Math.round(el.getBoundingClientRect().width))).toBe(56);
            await expect(first).toBeVisible();
            await expect(second).toBeVisible();
            await first.focus();
            await page.keyboard.press("Tab");
            await expect(second).toBeFocused();
            await expect(tip).toBeVisible();
          }
          expect(page.url()).toBe(demo + path);
        });
      }
    }
  });
}

test.describe("collapsed touch navigation", () => {
  test.use({ viewport: { width: 1024, height: 768 }, hasTouch: true, isMobile: true });
  for (const [locale, back, setup, hint] of locales) {
    test(`${locale} keeps the local setup explanation visible`, async ({ page, baseURL }) => {
      await openShell(page, baseURL!, (locale === "en" ? "" : "/" + locale) + "/jobs");
      const rail = page.getByTestId("app-rail");
      await rail.locator("button[aria-controls='primary-rail-navigation']").tap();
      await expect(rail).toHaveAttribute("data-collapsed", "true");
      await rail.evaluate(async (el) => {
        await Promise.all(el.getAnimations().map((animation) => animation.finished));
      });
      for (const text of [back, setup, hint]) {
        const label = rail.getByText(text, { exact: true });
        await expect(label).toBeInViewport({ ratio: 0.99 });
        await expect.poll(() => label.evaluate((el) => {
          const box = el.closest(".shell-nav-text")!;
          return box.clientWidth >= box.scrollWidth && box.clientHeight >= box.scrollHeight;
        })).toBe(true);
      }
      await expect.poll(() => rail.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true);
    });
  }
});
