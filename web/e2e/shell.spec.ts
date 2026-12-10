import { mkdirSync } from "node:fs";
import { join } from "node:path";

import AxeBuilder from "@axe-core/playwright";
import { expect, test, type Page } from "@playwright/test";

const SHOT_DIR = join(process.cwd(), "test-results");
const WCAG_TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"];

type HealthFixture = { ready: boolean; delayMs?: number } | "offline";

async function mockHttpBoundary(
  page: Page,
  health: HealthFixture = { ready: true },
  role: "owner" | "member" = "owner",
) {
  await page.route("**/api/account", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        id: "00000000-0000-4000-8000-000000000001",
        role,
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
  await page.route("**/api/healthz", async (route) => {
    if (health === "offline") {
      return route.abort("failed");
    }
    const ready = health.ready;
    if (health.delayMs) {
      await new Promise((resolve) => setTimeout(resolve, health.delayMs));
    }
    return route.fulfill({
      status: ready ? 200 : 503,
      contentType: "application/json",
      body: JSON.stringify({
        status: ready ? "ready" : "not_ready",
        ready,
        checks: { migrations: ready, database: ready, static: ready, static_required: true },
      }),
    });
  });
}

async function open(page: Page, health?: HealthFixture, role?: "owner" | "member") {
  await mockHttpBoundary(page, health, role);
  await page.goto("/");
  await expect(page.getByTestId("account-role")).toContainText(/Owner|Member/);
}

async function screenshot(page: Page, name: string) {
  mkdirSync(SHOT_DIR, { recursive: true });
  await page.screenshot({ path: join(SHOT_DIR, name), fullPage: true });
}

async function railWidth(page: Page) {
  const box = await page.getByTestId("app-rail").boundingBox();
  return box?.width ?? 0;
}

async function axeViolations(page: Page) {
  const result = await new AxeBuilder({ page }).withTags(WCAG_TAGS).analyze();
  return result.violations.map((violation) => ({
    id: violation.id,
    impact: violation.impact,
    nodes: violation.nodes.map((node) => node.target.join(" ")),
  }));
}

test("desktop 1400: rail persistence, role, health, theme, locale and screenshots", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1400, height: 900 });
  await open(page);

  expect(
    await page.getByRole("banner").evaluate((element) => getComputedStyle(element).position),
  ).toBe("sticky");
  const rail = page.getByTestId("app-rail");
  await expect(rail).toBeVisible();
  await expect.poll(async () => Math.round(await railWidth(page))).toBe(240);
  await expect(page.getByRole("button", { name: "Open navigation" })).toBeHidden();
  const skipBox = await page.getByRole("link", { name: "Skip to content" }).boundingBox();
  expect((skipBox?.y ?? 0) + (skipBox?.height ?? 0)).toBeLessThanOrEqual(0);
  const headerLayout = await page.getByRole("banner").evaluate((banner) => {
    const inner = banner.querySelector(".shell-header-inner");
    const actions = banner.querySelector(".shell-header-actions");
    return {
      inner: inner ? getComputedStyle(inner).flexWrap : "",
      actions: actions ? getComputedStyle(actions).flexWrap : "",
    };
  });
  expect(headerLayout).toEqual({ inner: "nowrap", actions: "nowrap" });
  const railToggle = page.getByRole("button", { name: "Collapse navigation" });
  const railNavigation = rail
    .getByRole("navigation", { name: "Primary" })
    .boundingBox();
  const toggleBox = await railToggle.boundingBox();
  expect((await railNavigation)?.y ?? 0).toBeGreaterThan(toggleBox?.y ?? 0);
  await expect(page.getByTestId("account-role")).toContainText("Owner · Administrator");
  await expect(page.getByTestId("shell-health")).toContainText("Ready");
  const primary = page.getByRole("navigation", { name: "Primary" });
  const today = primary.getByRole("link", { name: "Today" });
  await expect(today).toHaveAttribute("aria-current", "page");
  await expect(primary.getByRole("link", { name: "Agent" })).toHaveAttribute("href", "/agent");

  await screenshot(page, "shell-desktop-1400-light.png");

  await page.getByRole("button", { name: "Collapse navigation" }).click();
  await expect(rail).toHaveAttribute("data-collapsed", "true");
  await expect.poll(async () => Math.round(await railWidth(page))).toBe(56);
  const collapsedToggle = page.getByRole("button", { name: "Expand navigation" });
  const collapsedNav = rail.getByRole("navigation", { name: "Primary" }).boundingBox();
  const collapsedToggleBox = await collapsedToggle.boundingBox();
  expect((await collapsedNav)?.y ?? 0).toBeGreaterThan(collapsedToggleBox?.y ?? 0);
  await screenshot(page, "shell-desktop-1400-collapsed.png");

  await page.reload();
  await expect(rail).toHaveAttribute("data-collapsed", "true");
  await expect.poll(async () => Math.round(await railWidth(page))).toBe(56);
  await page.keyboard.press("Control+b");
  await expect(rail).toHaveAttribute("data-collapsed", "false");
  await expect.poll(async () => Math.round(await railWidth(page))).toBe(240);
  await expect(rail.getByRole("button", { name: "Insights" })).toHaveAttribute("aria-expanded", "true");
  await rail.getByRole("button", { name: "Insights" }).click();
  await expect(rail.getByRole("link", { name: "Progress" })).toBeHidden();
  await rail.getByRole("button", { name: "Insights" }).click();
  await expect(rail.getByRole("link", { name: "Progress" })).toBeVisible();

  await page.getByTestId("account-role").click();
  await page.getByRole("button", { name: "Dark", exact: true }).click();
  await page.keyboard.press("Escape");
  await expect(page.locator("html")).toHaveClass(/dark/);
  await expect(page.locator("html")).toHaveAttribute("data-theme", "dark");
  await screenshot(page, "shell-desktop-1400-dark.png");

  await page.reload({ waitUntil: "domcontentloaded" });
  expect(
    await page.evaluate(() => document.documentElement.classList.contains("dark")),
  ).toBe(true);

  await page.getByTestId("account-role").click();
  await page.getByRole("button", { name: "Light", exact: true }).click();
  await page.keyboard.press("Escape");
  await expect(page.locator("html")).not.toHaveClass(/dark/);
  await page.evaluate(() => {
    document.documentElement.style.filter = "grayscale(1)";
  });
  await screenshot(page, "shell-desktop-1400-grayscale.png");
  await page.evaluate(() => {
    document.documentElement.style.filter = "";
  });

  await page.getByTestId("account-role").click();
  await page.getByLabel("Language").selectOption("he");
  await expect(page).toHaveURL(/\/he$/);
  await expect(page.locator("html")).toHaveAttribute("lang", "he");
  await expect(page.locator("html")).toHaveAttribute("dir", "rtl");
  const railIconTransform = await page
    .getByRole("button", { name: /כיווץ הניווט|הרחבת הניווט/ })
    .locator("svg")
    .evaluate((element) => getComputedStyle(element).transform);
  expect(railIconTransform).toContain("-1");
  await page.reload();
  await expect(page.locator("html")).toHaveAttribute("lang", "he");
  await expect(page.locator("html")).toHaveAttribute("dir", "rtl");
  await expect(page.getByRole("navigation", { name: "ניווט ראשי" })).toBeVisible();
  await expect(page.getByRole("link", { name: "היום" })).toHaveAttribute(
    "href",
    "/he",
  );
  await screenshot(page, "shell-desktop-1400-rtl.png");

  expect(await axeViolations(page)).toEqual([]);
});

test("a collapsed rail keeps the experience error and retry accessible from the account", async ({ page }) => {
  let recovered = false;
  await page.route("**/api/settings", (route) => route.fulfill({
    status: recovered ? 200 : 503,
    json: recovered ? { experience_mode: "power", auto_pipeline: false } : {},
  }));
  await open(page);
  await page.getByRole("button", { name: "Collapse navigation" }).click();
  const account = page.getByTestId("account-role");
  await expect(account).toHaveAccessibleDescription(/could not load or save your experience mode/);
  await account.click();
  const menu = page.getByRole("dialog", { name: "Account and appearance" });
  await expect(menu.getByRole("alert")).toContainText("last known setting");
  recovered = true;
  await menu.getByRole("button", { name: "Retry", exact: true }).click();
  await expect(page.getByTestId("app-rail")).toHaveAttribute("data-experience-mode", "power");
  await expect(account).not.toHaveAttribute("aria-describedby");
  await expect(menu.getByRole("alert")).toHaveCount(0);
  await page.keyboard.press("Escape");
  await expect(account).toBeFocused();
});

test("role gating: a member never sees administration", async ({ page }) => {
  await open(page, undefined, "member");
  const primary = page.getByRole("navigation", { name: "Primary" });
  await expect(page.getByTestId("account-role")).toHaveText("Member");
  await expect(primary.getByText("Administration")).toHaveCount(0);
  await expect(primary.getByRole("link")).toHaveCount(8);
  await expect(primary.getByRole("link", { name: "System" })).toHaveCount(0);
});

test("mobile 375: drawer focus trap, restore, scroll lock, backdrop and RTL docking", async ({
  page,
}) => {
  await page.setViewportSize({ width: 375, height: 812 });
  await open(page);

  await expect(page.getByTestId("app-rail")).toBeHidden();
  const trigger = page.getByRole("button", { name: "Open navigation" });
  await expect(trigger).toBeVisible();
  await screenshot(page, "shell-mobile-375.png");

  await trigger.click();
  const dialog = page.getByRole("dialog", { name: "Navigation" });
  await expect(dialog).toBeVisible();
  await expect
    .poll(async () => Math.round((await dialog.boundingBox())?.x ?? -1))
    .toBe(0);
  const box = await dialog.boundingBox();
  expect(box?.width).toBeLessThanOrEqual(327);
  expect(
    await page.evaluate(
      () => document.activeElement?.closest('[role="dialog"]') !== null,
    ),
  ).toBe(true);
  expect(await page.evaluate(() => getComputedStyle(document.body).overflow)).toBe("hidden");
  expect(await page.evaluate(() => document.body.dataset.scrollLocked)).toBe("1");
  await screenshot(page, "shell-mobile-375-drawer.png");

  for (let index = 0; index < 6; index += 1) {
    await page.keyboard.press("Tab");
    expect(
      await page.evaluate(
        () => document.activeElement?.closest('[role="dialog"]') !== null,
      ),
    ).toBe(true);
  }

  await page.keyboard.press("Escape");
  await expect(dialog).toBeHidden();
  await expect(trigger).toBeFocused();
  expect(await page.evaluate(() => getComputedStyle(document.body).overflow)).not.toBe("hidden");
  expect(await page.evaluate(() => document.body.dataset.scrollLocked)).toBeUndefined();

  await trigger.click();
  await expect(dialog).toBeVisible();
  await page.locator('[data-slot="dialog-overlay"]').click({ position: { x: 360, y: 300 } });
  await expect(dialog).toBeHidden();

  await trigger.click();
  await expect(dialog).toBeVisible();
  await dialog.getByRole("link", { name: "Today" }).click();
  await expect(dialog).toBeHidden();

  await page.getByTestId("account-role").click();
  await page.getByLabel("Language").selectOption("he");
  await expect(page).toHaveURL(/\/he$/);
  await expect(page.locator("html")).toHaveAttribute("dir", "rtl");
  const hebrewTrigger = page.getByRole("button", { name: "פתיחת הניווט" });
  await hebrewTrigger.click();
  const hebrewDialog = page.getByRole("dialog", { name: "ניווט" });
  await expect(hebrewDialog).toBeVisible();
  await expect
    .poll(async () => {
      const current = await hebrewDialog.boundingBox();
      return Math.round((current?.x ?? 0) + (current?.width ?? 0));
    })
    .toBe(375);
  await screenshot(page, "shell-mobile-375-drawer-rtl.png");
  await page.keyboard.press("Escape");
});

test("resizing from 375 to desktop closes the open drawer and unlocks scroll", async ({
  page,
}) => {
  await page.setViewportSize({ width: 375, height: 812 });
  await open(page);
  await page.getByRole("button", { name: "Open navigation" }).click();
  const dialog = page.getByRole("dialog", { name: "Navigation" });
  await expect(dialog).toBeVisible();
  expect(await page.evaluate(() => getComputedStyle(document.body).overflow)).toBe("hidden");
  expect(await page.evaluate(() => document.body.dataset.scrollLocked)).toBe("1");

  await page.setViewportSize({ width: 1400, height: 900 });
  await expect(dialog).toBeHidden();
  expect(await page.evaluate(() => getComputedStyle(document.body).overflow)).not.toBe("hidden");
  expect(await page.evaluate(() => document.body.dataset.scrollLocked)).toBeUndefined();
  await expect(page.getByTestId("app-rail")).toBeVisible();
  await expect(page.getByRole("button", { name: "Open navigation" })).toBeHidden();
  await expect(page.getByRole("button", { name: "Collapse navigation" })).toBeFocused();
});

test("mobile 320: no horizontal overflow and the drawer fits", async ({ page }) => {
  await page.setViewportSize({ width: 320, height: 700 });
  await open(page);
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= document.documentElement.clientWidth,
    ),
  ).toBe(true);
  const layout = await page.getByRole("banner").evaluate((banner) => {
    const inner = banner.querySelector(".shell-header-inner");
    const actions = banner.querySelector(".shell-header-actions");
    return {
      inner: inner ? getComputedStyle(inner).flexWrap : "",
      actions: actions ? getComputedStyle(actions).flexWrap : "",
    };
  });
  expect(layout).toEqual({ inner: "nowrap", actions: "nowrap" });

  await page.getByRole("button", { name: "Open navigation" }).click();
  const dialog = page.getByRole("dialog", { name: "Navigation" });
  await expect(dialog).toBeVisible();
  await expect
    .poll(async () => Math.round((await dialog.boundingBox())?.x ?? -1))
    .toBe(0);
  const box = await dialog.boundingBox();
  expect(box?.width).toBeLessThanOrEqual(272);
  await screenshot(page, "shell-mobile-320-drawer.png");
  await page.keyboard.press("Escape");
  await screenshot(page, "shell-mobile-320.png");
});

test("keyboard only: tab to the menu, open, trap, escape and restore focus", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 812 });
  await open(page);

  await page.keyboard.press("Tab");
  expect(await page.evaluate(() => document.activeElement?.textContent?.trim())).toBe(
    "Skip to content",
  );
  await page.keyboard.press("Tab");
  const trigger = page.getByRole("button", { name: "Open navigation" });
  await expect(trigger).toBeFocused();
  const outline = await trigger.evaluate((element) => {
    const style = getComputedStyle(element);
    return { width: style.outlineWidth, style: style.outlineStyle };
  });
  expect(outline.style).not.toBe("none");
  expect(outline.width).not.toBe("0px");

  await page.keyboard.press("Enter");
  const dialog = page.getByRole("dialog", { name: "Navigation" });
  await expect(dialog).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(dialog).toBeHidden();
  await expect(trigger).toBeFocused();
});

test("health fake boundary: not-ready and offline are reported honestly", async ({ page }) => {
  await open(page, { ready: false });
  await expect(page.getByTestId("shell-health")).toContainText("Not ready");
  await expect(page.getByTestId("shell-health")).not.toContainText("API Ready");

  await page.unroute("**/api/healthz");
  await page.route("**/api/healthz", (route) => route.abort("failed"));
  await page.reload();
  await expect(page.getByTestId("shell-health")).toContainText("Offline");
});

test("health animates only the checking icon", async ({ page }) => {
  await open(page, { ready: true, delayMs: 1500 });
  await expect(page.getByTestId("shell-health")).toHaveText(/Checking/);
  const animation = await page
    .locator('[data-health-state="checking"] svg')
    .evaluate((element) => getComputedStyle(element).animationName);
  expect(animation).toBe("loading-spin");
  await expect(page.getByTestId("shell-health")).toHaveText(/Ready/, { timeout: 5000 });
  const readyAnimation = await page
    .locator('[data-health-state="ready"] svg')
    .evaluate((element) => getComputedStyle(element).animationName);
  expect(readyAnimation).toBe("none");
});

test("reduced motion removes drawer and checking-icon animation", async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 812 });
  await page.emulateMedia({ reducedMotion: "reduce" });
  await open(page, { ready: true, delayMs: 1500 });
  await page.getByRole("button", { name: "Open navigation" }).click();
  const dialog = page.getByRole("dialog", { name: "Navigation" });
  await expect(dialog).toBeVisible();
  const durations = await dialog.evaluate((element) =>
    getComputedStyle(element)
      .transitionDuration.split(",")
      .map((value) => value.trim()),
  );
  for (const duration of durations) {
    const seconds = duration.endsWith("ms")
      ? Number.parseFloat(duration) / 1000
      : Number.parseFloat(duration);
    expect(seconds).toBeLessThanOrEqual(0.001);
  }
  await expect(page.getByTestId("shell-health")).toHaveText(/Checking/);
  const spinner = await page
    .locator('[data-health-state="checking"] svg')
    .evaluate((element) => getComputedStyle(element).animationName);
  expect(spinner).toBe("none");
});

test("axe WCAG A/AA on desktop light and mobile drawer", async ({ page }) => {
  await open(page);
  expect(await axeViolations(page)).toEqual([]);

  await page.getByTestId("account-role").click();
  await page.getByRole("button", { name: "Dark", exact: true }).click();
  await page.keyboard.press("Escape");
  await page.waitForTimeout(300);
  expect(await axeViolations(page)).toEqual([]);

  await page.getByTestId("account-role").click();
  await page.getByRole("button", { name: "Light", exact: true }).click();
  await page.keyboard.press("Escape");
  await page.waitForTimeout(300);
  await page.setViewportSize({ width: 375, height: 812 });
  await page.getByRole("button", { name: "Open navigation" }).click();
  await expect(page.getByRole("dialog", { name: "Navigation" })).toBeVisible();
  await page.waitForTimeout(250);
  expect(await axeViolations(page)).toEqual([]);
});

test("no autoplay or embedded media exists in the shell", async ({ page }) => {
  await open(page);
  expect(await page.locator("video, audio, iframe, object, embed, [autoplay]").count()).toBe(0);
});

test("the static server rejects malformed percent encoding with 400", async () => {
  const base = process.env.PLAYWRIGHT_BASE_URL ?? "http://127.0.0.1:4173";
  const response = await fetch(`${base}/%E0%A4%A`);
  expect(response.status).toBe(400);
});

test("coarse pointer keeps theme controls at 44px", async ({ browser }) => {
  const context = await browser.newContext({
    hasTouch: true,
    viewport: { width: 1400, height: 900 },
  });
  const page = await context.newPage();
  await open(page);
  expect(await page.evaluate(() => matchMedia("(pointer: coarse)").matches)).toBe(true);
  await page.getByTestId("account-role").click();
  const dark = page.getByRole("button", { name: "Dark", exact: true });
  // The popover's entry animation briefly scales its contents.
  await expect.poll(async () => (await dark.boundingBox())?.height ?? 0).toBeGreaterThanOrEqual(44);
  await expect.poll(async () => (await dark.boundingBox())?.width ?? 0).toBeGreaterThanOrEqual(44);
  await context.close();
});
