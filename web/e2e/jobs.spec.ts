import { expect, test } from "@playwright/test";
import type { JobPostingDTO } from "../lib/jobs-api";

test.use({ viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true });

test("mobile filters and match drawer preserve the document, selection and focus", async ({ page }) => {
  const date = "2026-12-01T09:00:00Z";
  const posting: JobPostingDTO = {
    id: "example", title: "Platform Engineer", company: "Example", source: "greenhouse",
    attribution: "Example", url: "https://example.test/jobs/1", source_job_id: null,
    location: "Israel", work_type: "remote", salary_min: null, salary_max: null,
    salary_currency: null, salary_period: null, keywords: [], description: "Develop Python tooling.",
    posted_at: date, collected_at: date, first_seen_at: date, last_seen_at: date,
    score: 88, action: "open", archived: false, duplicate: null,
  };
  const fixtures: Record<string, unknown> = {
    "/account": { id: "00000000-0000-4000-8000-000000000001", role: "owner", auth_mode: "local", created_at: date },
    "/settings": { experience_mode: "standard", auto_pipeline: false },
    "/settings/profile": { profile: { headline: "Engineer" }, version: 1 },
    "/onboarding/draft": { initialized: true, ready: true, needs_onboarding: false, sample_data: false,
      draft: null, recovery: [], profile: null, profile_version: null, settings: {} },
    "/healthz": { status: "ready", ready: true, checks: { migrations: true, database: true, static: true, static_required: true } },
    "/discovery/runs": { items: [], total: 0, page: 1, page_size: 5 },
    "/discovery/schedule": { enabled: false, mode: "lite", next_run_at: null },
    "/saved-views": { views: [] },
    "/jobs/example": {
      item: posting, previous_id: null, next_id: null,
      evaluation: {
        posting_id: posting.id, score: 88, raw_score: 92, model_fit: 92, freshness: 90,
        criteria: [{ name: "Python", met: true, note: "Uses Python." }], evidence: [],
        missing_requirements: [], reasoning: "Your profile mentions Python.", tailoring: "",
        model: "example", provider: "local", profile_version: 1, updated_at: date,
      },
    },
  };
  const documents: string[] = [];
  const writes: string[] = [];
  page.on("request", (request) => {
    if (request.resourceType() === "document") documents.push(request.url());
  });
  await page.route("**/api/**", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const path = url.pathname.slice(4);
    if (request.method() !== "GET") writes.push(path);
    if (path === "/jobs") {
      const items = [posting, { ...posting, id: "second", title: "Platform Analyst", score: 62 }]
        .filter((job) => (job.score ?? 0) >= Number(url.searchParams.get("min_score")));
      return route.fulfill({ json: { items, total: items.length, page_size: 20, page: 1, has_next: false } });
    }
    return path in fixtures ? route.fulfill({ json: fixtures[path] }) : route.fulfill({ status: 404, json: {} });
  });

  await page.goto("/jobs");
  await expect(page.getByText("Platform Analyst")).toBeVisible();
  const search = page.getByRole("searchbox");
  await search.fill("Platform");
  await search.press("Enter");
  await expect(page).toHaveURL(/q=Platform/);
  await page.getByTestId("jobs-filters").tap();
  await page.getByLabel("Minimum score").fill("85");
  await page.getByRole("button", { name: "Apply filters" }).tap();
  await expect(page).toHaveURL(/min_score=85/);
  await expect(page.getByText("Platform Analyst")).toHaveCount(0);

  const selected = page.getByRole("checkbox", { name: "Select Platform Engineer" });
  await selected.tap();
  await expect(selected).toBeChecked();
  const match = page.getByTestId("job-match-example");
  await match.tap();
  await expect(page.getByRole("tab", { name: "Match" })).toHaveAttribute("aria-selected", "true");
  await expect(page.getByText("Your profile mentions Python.")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page.getByTestId("job-drawer")).toHaveCount(0);
  await expect(match).toBeFocused();
  await expect(selected).toBeChecked();
  await expect(page).toHaveURL(/\/jobs\?q=Platform&min_score=85$/);
  await page.getByRole("button", { name: "Clear all", exact: true }).tap();
  await expect(page.getByText("Platform Analyst")).toBeVisible();
  expect(documents).toHaveLength(1);
  expect(writes).toEqual([]);
});
