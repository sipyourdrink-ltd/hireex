import { expect, test } from "@playwright/test";
import { jobFilterToSearchParams } from "../lib/job-filters";
import copy from "../messages/lanes/job-decision.json";
import {
  adjacent, comparisonAnchor, comparisonFilter, comparisonJob, comparisonPool, competitor, sameEmployerJobs,
} from "../tests/fixtures/other-employers";
import { date } from "../tests/fixtures/review-jobs";

test.use({ viewport: { width: 390, height: 844 }, serviceWorkers: "block" });

const options = {
  "/account": { id: "00000000-0000-4000-8000-000000000001", role: "owner", auth_mode: "local", created_at: date },
  "/settings": { experience_mode: "standard", auto_pipeline: false },
  "/settings/profile": { profile: { headline: "Engineer" }, version: 1 },
  "/onboarding/draft": { initialized: true, ready: true, needs_onboarding: false, sample_data: false,
    draft: null, recovery: [], profile: null, profile_version: null, settings: {} },
  "/healthz": { status: "ready", ready: true, checks: { migrations: true, database: true, static: true, static_required: true } },
  "/discovery/runs": { items: [], total: 0, page: 1, page_size: 5 },
  "/discovery/schedule": { enabled: false, mode: "lite", next_run_at: null },
  "/saved-views": { views: [] },
} satisfies Record<string, unknown>;

for (const locale of ["en", "ru", "he"] as const) {
  test(`${locale}: other employers preserves the filtered pool, score and keyboard navigation`, async ({ page, baseURL }) => {
    const labels = copy[locale];
    const origin = new URL(baseURL!).origin;
    const documents: string[] = [];
    const writes: string[] = [];
    const external: string[] = [];
    const errors: string[] = [];
    const listRequests: URLSearchParams[] = [];
    const details: string[] = [];
    page.on("request", (request) => { if (request.resourceType() === "document") documents.push(request.url()); });
    page.on("pageerror", (error) => errors.push(error.message));
    await page.route("**/*", async (route) => {
      const request = route.request();
      const url = new URL(request.url());
      if (url.origin !== origin) {
        external.push(url.href);
        return route.abort();
      }
      if (!url.pathname.startsWith("/api/")) return route.continue();
      const path = url.pathname.slice(4);
      if (request.method() !== "GET") writes.push(path);
      if (path === "/jobs") {
        listRequests.push(url.searchParams);
        const comparison = url.searchParams.get("page_size") === "50";
        const items = comparison ? comparisonPool : [comparisonAnchor];
        return route.fulfill({ json: { items, total: items.length, page: 1, page_size: comparison ? 50 : 20, has_next: comparison } });
      }
      const item = path === `/jobs/${comparisonAnchor.id}` ? comparisonAnchor : path === `/jobs/${adjacent.id}` ? adjacent : null;
      if (item) {
        details.push(item.id);
        if (url.searchParams.get("location") !== "Haifa" || url.searchParams.get("action") !== "applied" ||
            url.searchParams.get("q") !== "Platform" || url.searchParams.get("work_type") !== "hybrid") {
          return route.fulfill({ status: 404, json: {} });
        }
        return route.fulfill({ json: { item, previous_id: null, next_id: null, evaluation: null } });
      }
      if (Object.hasOwn(options, path)) return route.fulfill({ json: options[path as keyof typeof options] });
      return route.fulfill({ status: 404, json: {} });
    });

    const prefix = locale === "en" ? "" : `/${locale}`;
    await page.goto(`${prefix}/jobs?${jobFilterToSearchParams(comparisonFilter)}`);
    const originalTrigger = page.getByTestId(`job-match-${comparisonAnchor.id}`);
    await expect(originalTrigger).toBeVisible();
    const originalSearch = new URL(page.url()).searchParams.toString();
    const initialListCount = listRequests.length;
    await originalTrigger.focus();
    await page.keyboard.press("Enter");
    const compare = page.getByRole("button", { name: labels.compareRoles, exact: true });
    await expect(compare).toBeVisible();
    await compare.focus();
    await page.keyboard.press("Enter");
    for (const row of sameEmployerJobs) {
      await expect(page.getByRole("link", { name: new RegExp(row.title) })).toBeVisible();
    }
    const other = page.getByRole("button", { name: labels.otherEmployers, exact: true });
    await other.focus();
    await page.keyboard.press("Enter");
    await expect(other).toHaveAttribute("aria-expanded", "true");
    await expect(page.getByRole("button", { name: new RegExp(competitor.company) })).toBeVisible();
    await expect(page.getByRole("button", { name: /Cross-board Mirror|Confidential|Location Conflict|Work Type Conflict|Status Conflict|Score Conflict|Archive Conflict/ })).toHaveCount(0);
    await expect(page.getByRole("button", { name: /Synthetic Unconfirmed/ }).locator("..").getByText(labels.eligibilityUnconfirmed)).toBeVisible();
    const openAdjacent = page.getByRole("button", { name: new RegExp(adjacent.title) });
    await expect(openAdjacent).toHaveCount(0);
    await page.keyboard.press("Tab");
    const widen = page.getByRole("button", { name: labels.widenOtherEmployers, exact: true });
    await expect(widen).toBeFocused();
    await page.keyboard.press("Space");
    await expect(widen).toHaveAttribute("aria-pressed", "true");
    await expect(openAdjacent).toBeVisible();

    const urlFilters = new URL(page.url()).searchParams;
    urlFilters.delete("job");
    urlFilters.delete("detail");
    expect(urlFilters.toString()).toBe(originalSearch);
    expect(listRequests).toHaveLength(initialListCount + 1);
    const [comparisonRequest] = listRequests.filter((params) => params.get("page_size") === "50");
    expect(comparisonRequest.toString()).toBe(jobFilterToSearchParams({ ...comparisonFilter, closed: false, page_size: 50 }).toString());
    await openAdjacent.focus();
    await page.keyboard.press("Enter");
    await expect(page).toHaveURL(/job=adjacent/);
    await expect(page.getByRole("heading", { name: adjacent.title })).toBeFocused();
    await page.keyboard.press("Escape");
    await expect(page.getByTestId("job-drawer")).toHaveCount(0);
    await expect(originalTrigger).toBeFocused();
    expect(new URL(page.url()).searchParams.toString()).toBe(originalSearch);
    expect(listRequests).toHaveLength(initialListCount + 1);
    expect(details).toEqual([comparisonAnchor.id, adjacent.id]);
    expect(documents).toHaveLength(1);
    expect(writes).toEqual([]);
    expect(external).toEqual([]);
    expect(errors).toEqual([]);
  });
}

for (const [scenario, anchorCompany, missingSource] of [
  ["archived employers and transitive duplicates", "Straße GmbH", false],
  ["unknown archived Airtable employer", "Airtable", true],
  ["unknown archived BOM-only employer", "\uFEFF", false],
] as const) {
  test(`${scenario}: retains the archive view in both comparison modes`, async ({ page, baseURL }) => {
    const origin = new URL(baseURL!).origin;
    const labels = copy.en;
    const missingAnchor = missingSource || !anchorCompany.trim();
    const anchor = { ...comparisonAnchor, archived: true, company: anchorCompany,
      source: missingSource ? "airtable" : comparisonAnchor.source };
    const sameEmployer = comparisonJob("same-label", "STRASSE GmbH", { archived: true });
    const bomSameEmployer = comparisonJob("bom-same", "\uFEFFSTRASSE GmbH\uFEFF", {
      title: "Platform BOM alias", archived: true,
    });
    const bomBlank = comparisonJob("bom-blank", "\uFEFF", {
      title: "Platform BOM unknown", archived: true,
    });
    const fallback = comparisonJob("fallback", "Airtable", { source: "airtable", archived: true });
    const mirror = comparisonJob("mirror", "Synthetic Bridge", { source: "lever", url: anchor.url, archived: true });
    const linked = comparisonJob("linked", "Synthetic Linked Copy", {
      source: "ashby", archived: true, duplicate: { duplicate_of: mirror.id, similarity: 0.99 },
    });
    const archivedRival = { ...competitor, company: "\uFEFF" + competitor.company, archived: true };
    const requests: URLSearchParams[] = [];
    const external: string[] = [];
    const writes: string[] = [];
    await page.route("**/*", async (route) => {
      const request = route.request();
      const url = new URL(request.url());
      if (url.origin !== origin) {
        external.push(url.href);
        return route.abort();
      }
      if (!url.pathname.startsWith("/api/")) return route.continue();
      const path = url.pathname.slice(4);
      if (request.method() !== "GET") writes.push(path);
      if (path === "/jobs") {
        requests.push(url.searchParams);
        const comparison = url.searchParams.get("page_size") === "50";
        const archived = url.searchParams.get("archived") === "true";
        const archivedPool = [anchor, linked, sameEmployer, bomSameEmployer, bomBlank, fallback, mirror, archivedRival];
        const items = archived ? (comparison ? archivedPool : [anchor]) : [competitor];
        return route.fulfill({ json: { items, total: items.length, page: 1, page_size: comparison ? 50 : 20, has_next: false } });
      }
      if (path === `/jobs/${anchor.id}`) {
        return route.fulfill({ json: { item: anchor, previous_id: null, next_id: null, evaluation: null } });
      }
      if (Object.hasOwn(options, path)) return route.fulfill({ json: options[path as keyof typeof options] });
      return route.fulfill({ status: 404, json: {} });
    });

    await page.goto("/jobs?view=archived&location=Haifa");
    await page.getByTestId(`job-match-${anchor.id}`).click();
    await page.getByRole("button", { name: labels.compareRoles, exact: true }).click();
    await page.getByRole("button", { name: labels.otherEmployers, exact: true }).click();
    const checkResults = async () => {
      const rival = page.getByRole("button", { name: /Synthetic Competitor/ });
      if (missingAnchor) {
        await expect(page.getByText(labels.noOtherEmployers, { exact: true })).toBeVisible();
        await expect(rival).toHaveCount(0);
      } else {
        await expect(rival).toBeVisible();
      }
      await expect(page.getByRole("button", { name: /STRASSE|Airtable|BOM alias|BOM unknown|Synthetic Bridge|Synthetic Linked Copy/ })).toHaveCount(0);
    };
    await checkResults();
    await page.getByRole("button", { name: labels.widenOtherEmployers, exact: true }).click();
    await checkResults();
    const [list, comparison] = requests;
    expect(requests).toHaveLength(2);
    expect(list.get("archived")).toBe("true");
    expect(comparison.get("archived")).toBe("true");
    expect(comparison.get("location")).toBe("Haifa");
    expect(comparison.get("page_size")).toBe("50");
    await expect(page).toHaveURL(/view=archived/);
    expect(external).toEqual([]);
    expect(writes).toEqual([]);
  });
}
