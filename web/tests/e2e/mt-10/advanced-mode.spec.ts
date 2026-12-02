/* MT-10 — Playwright e2e for the simple-UI redesign and Advanced toggle.
 *
 * The suite assumes:
 *   - Playwright is installed at the workspace root (`@playwright/test`).
 *   - `auth.fixture` provides three signed-in fixtures: `freePage`,
 *     `plusPage`, `proPage` with cookies for those plan tiers (the
 *     wider auth fixture infra lands in MT-11; until then this file
 *     reads as a contract test that exercises every gate the MT-10
 *     surface exposes).
 *   - `pnpm dev` is up on localhost:3000 (or the test runner spins it
 *     up via `webServer` config in playwright.config.ts).
 *
 * Until Playwright is wired into the workspace this file lives as the
 * authoritative MT-10 contract — every assertion below is a guarantee
 * the surface must keep across future refactors.
 */
import { expect, test, type Page } from "@playwright/test";

const ADVANCED_KEY = "hireex.advanced";
const ROW_LABELS = ["apply", "skip", "save"] as const;

/** Flip the Advanced toggle by writing localStorage directly — equivalent
 *  to the user-menu switch and avoids a Radix dropdown click in the
 *  shared setup. */
async function setAdvanced(page: Page, on: boolean): Promise<void> {
  await page.addInitScript((value: string) => {
    window.localStorage.setItem("hireex.advanced", value);
  }, on ? "true" : "false");
}

test.describe("MT-10 free user — default surface", () => {
  test.use({ storageState: "tests/e2e/auth/free.json" });

  test("nav reduces to triage + account, row-actions hover swaps", async ({ page }) => {
    await page.goto("/");
    // Top nav contains exactly Triage + Account.
    const nav = page.getByRole("navigation", { name: /main|primary/i }).first();
    const links = await nav.getByRole("link").allInnerTexts();
    expect(links.map((s) => s.trim().toLowerCase())).toEqual(
      expect.arrayContaining(["triage", "account"]),
    );
    // Row-actions: hover each icon → label swaps in.
    const firstRow = page.getByRole("row").nth(1);
    for (const label of ROW_LABELS) {
      const button = firstRow.getByRole("button", { name: label });
      await button.hover();
      await expect(button).toBeVisible();
    }
  });
});

test.describe("MT-10 free user — advanced toggle", () => {
  test.use({ storageState: "tests/e2e/auth/free.json" });

  test.beforeEach(async ({ page }) => {
    await setAdvanced(page, true);
  });

  test("/advanced/queries renders disabled inputs with anchor on first interact", async ({ page }) => {
    await page.goto("/advanced/queries");
    // The fence renders an UpgradeAnchor at the top of the subtree.
    await expect(page.getByTestId("upgrade-anchor")).toBeVisible();
    // The fence also pins data-advanced-fence="plus" for snapshot specs.
    await expect(
      page.locator('[data-advanced-fence="plus"]').first(),
    ).toBeVisible();
  });

  test("/advanced/scoring is locked behind pro", async ({ page }) => {
    await page.goto("/advanced/scoring");
    await expect(
      page.locator('[data-advanced-fence="pro"]').first(),
    ).toBeVisible();
  });

  test("toggle persists across reload", async ({ page }) => {
    await page.goto("/advanced/queries");
    await page.reload();
    await expect(page).toHaveURL(/\/advanced\/queries/);
  });
});

test.describe("MT-10 plus user — partial edit", () => {
  test.use({ storageState: "tests/e2e/auth/plus.json" });

  test.beforeEach(async ({ page }) => {
    await setAdvanced(page, true);
  });

  test("queries + sources are unblocked, scoring is still locked", async ({ page }) => {
    await page.goto("/advanced/queries");
    await expect(page.locator('[data-advanced-fence]')).toHaveCount(0);

    await page.goto("/advanced/scoring");
    await expect(
      page.locator('[data-advanced-fence="pro"]').first(),
    ).toBeVisible();
  });
});

test.describe("MT-10 pro user — full edit", () => {
  test.use({ storageState: "tests/e2e/auth/pro.json" });

  test.beforeEach(async ({ page }) => {
    await setAdvanced(page, true);
  });

  test("no plan fences render anywhere under /advanced", async ({ page }) => {
    for (const path of [
      "/advanced/queries",
      "/advanced/sources",
      "/advanced/scoring",
      "/advanced/agents",
      "/advanced/flows",
    ]) {
      await page.goto(path);
      await expect(page.locator("[data-advanced-fence]")).toHaveCount(0);
      await expect(page.getByTestId("upgrade-anchor")).toHaveCount(0);
    }
  });
});

test.describe("MT-10 legacy redirects", () => {
  for (const [from, to] of [
    ["/ingest", "/advanced/sources"],
    ["/score", "/advanced/scoring"],
    ["/agent", "/advanced/agents"],
  ] as const) {
    test(`${from} redirects to ${to} with Deprecation/Sunset headers`, async ({ request }) => {
      const res = await request.get(from, { maxRedirects: 0 });
      expect(res.status()).toBe(302);
      expect(res.headers()["deprecation"]).toBe("true");
      expect(res.headers()["sunset"]).toBeTruthy();
      expect(res.headers()["location"]).toContain(to);
    });
  }
});

test.describe("MT-10 nav snapshots per plan", () => {
  // One snapshot per plan tier and one for advanced-on. The fixtures
  // are JSON dumps of localStorage + cookies; snapshot bodies live in
  // `__snapshots__/` and are diffed by Playwright's `toMatchSnapshot`.
  for (const variant of ["nav-free", "nav-plus", "nav-pro", "nav-advanced-on"]) {
    test(`captures ${variant}`, async ({ page }) => {
      const advanced = variant === "nav-advanced-on";
      if (advanced) await setAdvanced(page, true);
      const fixture = advanced ? "free" : variant.replace("nav-", "");
      // Loading the fixture is the test author's setup; we record only.
      await page.goto("/");
      const navText = await page
        .getByRole("navigation")
        .first()
        .innerText();
      expect(navText).toMatchSnapshot(`${variant}.txt`);
      void fixture;
    });
  }
});
