import { expect, test, type Page } from "@playwright/test";

const memberId = "11111111-1111-4111-8111-111111111111";
const date = "2026-12-01T09:00:00Z";
const profile = { full_name: "Ada Lovelace", headline: "Platform engineer" };
const settings = {
  experience_mode: "standard",
  sources: { greenhouse: false, lever: false, ashby: false, remoteok: false },
  source_boards: { greenhouse: [], lever: [], ashby: [] },
  dedup_threshold: 0.97,
  followed_companies: [], followed_keywords: [], blocked_companies: [], auto_pipeline: false,
  onboarding: {
    initialized: true, completed_steps: ["profile", "sources", "ai"], skipped_steps: [],
    llm_provider: "none", llm_model: null,
  },
};
const fixtures: Record<string, unknown> = {
  "/account": { id: "00000000-0000-4000-8000-000000000001", role: "owner", auth_mode: "local", created_at: date },
  "/settings/profile": { profile, version: 1 },
  "/settings": settings,
  "/onboarding/draft": {
    initialized: true, ready: true, needs_onboarding: false, sample_data: false, sample_profile: null,
    draft: null, recovery: [], profile, profile_version: 1, settings,
  },
  "/healthz": { status: "ready", ready: true, checks: { database: true, migrations: true, static: true, static_required: true } },
  "/sources": [
    { id: "greenhouse", label: "Greenhouse", enabled: false, available: true, board_kind: "slug", slug_pattern: "[a-z0-9-]+" },
    { id: "remoteok", label: "RemoteOK", enabled: false, available: true },
  ],
  "/llm/settings": {
    provider: "none", model: "", local_base_url: null, custom_base_url: null, num_ctx: 4096,
    reasoning: "off", api_key_configured: false, updated_at: date,
  },
  "/jobs/scoring/status": {
    auto_pipeline: false, score_limit: 20, unscored_backlog: 7, last_match: null, skipped_reasons: {},
  },
  "/privacy/feedback": [],
  "/admin/monitoring": {
    checked_at: date, database_ok: true, users_total: 2, users_active: 2, active_sessions: 1,
    open_discovery_runs: 0, jobs_total: 0, last_audit_at: date, redis: { configured: true, probed: false, note: "not probed" },
  },
  "/admin/users": {
    items: [{
      id: memberId, email: "ada@example.com", role: "member", status: "active", is_owner: false,
      created_at: date, deactivated_at: null, deleted_at: null, active_sessions: 0,
    }],
    total: 1, page: 1, page_size: 20,
  },
  "/admin/invitations": [],
  "/admin/jobs": { items: [], page: 1, page_size: 20, total: 0 },
  "/admin/discovery/runs": { items: [], page: 1, page_size: 20, total: 0 },
  "/admin/audit": [{
    id: 91, actor_user_id: memberId, action: "invitation.created", target_user_id: null,
    detail: { role: "member", email: "invitee@example.com" }, created_at: date,
  }],
};

async function mockWorkspace(page: Page) {
  const writes: string[] = [];
  await page.route("**/api/**", (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname.slice(4);
    if (request.method() !== "GET") writes.push(path);
    return path in fixtures ? route.fulfill({ json: fixtures[path] }) : route.fulfill({ status: 404, json: {} });
  });
  return writes;
}

async function fits(page: Page) {
  await expect.poll(() => page.evaluate(() =>
    document.documentElement.scrollWidth - document.documentElement.clientWidth,
  )).toBeLessThanOrEqual(1);
}

for (const { prefix, width, colorScheme } of [
  { prefix: "/ru", width: 1440, colorScheme: "light" },
  { prefix: "/he", width: 320, colorScheme: "dark" },
] as const) {
  test(`${prefix} settings and admin tabs fit at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    await page.emulateMedia({ colorScheme, reducedMotion: "reduce" });
    const writes = await mockWorkspace(page);
    for (const [path, count] of [["/settings", 5], ["/admin", 6]] as const) {
      await page.goto(prefix + path);
      const tabs = page.getByRole("tab");
      await expect(tabs).toHaveCount(count);
      for (let index = 0; index < count; index++) {
        await tabs.nth(index).click();
        await expect(tabs.nth(index)).toHaveAttribute("aria-selected", "true");
        await expect(page.getByRole("tabpanel")).toBeVisible();
        await fits(page);
      }
    }
    await page.getByTestId("admin-audit-91").locator("summary").click();
    await expect(page.getByText(/invitee@example.com/)).toBeVisible();
    await fits(page);
    expect(writes).toEqual([]);
  });
}

test("admin actions open a cancellable dialog and return focus without a write", async ({ page }) => {
  const writes = await mockWorkspace(page);
  await page.goto("/admin");
  await page.getByRole("tab", { name: "Users" }).click();
  const menu = page.getByRole("button", { name: /Actions.*ada@example.com/ });
  await menu.click();
  await page.getByRole("menuitem", { name: "Deactivate" }).click();
  const dialog = page.getByRole("alertdialog");
  await expect(dialog.getByRole("button", { name: "Cancel" })).toBeFocused();
  await page.keyboard.press("Escape");
  await expect(dialog).toHaveCount(0);
  await expect(menu).toBeFocused();
  expect(writes).toEqual([]);
});

test("section links target the selected section by keyboard in both account views", async ({ page }) => {
  await mockWorkspace(page);
  for (const [path, count] of [["/account", 3], ["/data", 4]] as const) {
    await page.goto(path);
    const links = page.locator("main nav a[href^='#']");
    await expect(links).toHaveCount(count);
    for (let i = 0; i < count; i++) {
      const link = links.nth(i);
      const target = await link.getAttribute("href");
      await link.focus();
      await page.keyboard.press("Enter");
      await expect(page.locator(target!)).toBeFocused();
    }
  }
});

test("a deep link waits for the account profile and clears the sticky header", async ({ page }) => {
  await page.setViewportSize({ width: 768, height: 600 });
  await mockWorkspace(page);
  await page.route("**/api/settings/profile", async (route) => {
    await new Promise((resolve) => setTimeout(resolve, 250));
    await route.fulfill({ json: fixtures["/settings/profile"] });
  });
  await page.goto("/account#account-experience");
  await expect(page.locator("#account-experience")).toBeFocused();
  await page.locator('a[href="#account-profile"]').click();
  const section = await page.locator("#account-profile").boundingBox();
  const header = await page.locator(".shell-header").boundingBox();
  expect(section!.y).toBeGreaterThanOrEqual(header!.y + header!.height);
});

test("both legal documents provide working contents and a localized return route", async ({ page }) => {
  for (const document of ["privacy", "terms"]) {
    await page.goto("/he/legal/" + document);
    const article = page.locator("article");
    await expect(article).toHaveAttribute("dir", "ltr");
    await article.locator("summary").click();
    const links = article.locator("nav a");
    for (const link of await links.all()) {
      const target = await link.getAttribute("href");
      await expect(page.locator(target!)).toHaveCount(1);
    }
    await links.first().click();
    await expect(article.locator("h2:target")).toBeVisible();
    await expect(article.getByRole("link", { name: "Hireex", exact: true })).toHaveAttribute("href", "/he");
  }
});
