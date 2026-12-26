import { expect, test } from "@playwright/test";

// Synthetic transport only. No browser test in CI contacts a live employer.
test("keyboard search, saved jobs, focus position and fresh reruns", async ({ page }) => {
  let ids = [11, 12];
  let offline = false;
  const urls: string[] = [];
  await page.setViewportSize({ width: 320, height: 700 });
  await page.route("https://boards-api.greenhouse.io/**", async (route) => {
    const req = route.request();
    urls.push(req.url());
    expect(req.method()).toBe("GET");
    expect(req.postData()).toBeNull();
    expect(req.url()).toMatch(/^https:\/\/boards-api\.greenhouse\.io\/v1\/boards\/[a-z]+\/jobs(\/\d+)?$/);
    if (offline) return route.abort();
    const jobs = req.url().includes("/monzo/") ? ids.map(id => ({
      id, title: "Backend Engineer " + id, location: { name: "London" },
      absolute_url: "https://job-boards.greenhouse.io/monzo/jobs/" + id,
      content: "Synthetic Python role",
    })) : [];
    const detail = jobs.find(job => req.url().endsWith("/" + job.id));
    await route.fulfill({ json: detail ?? { jobs }, headers: { "Access-Control-Allow-Origin": "*" } });
  });
  await page.goto("/find/");
  await page.locator("#profile").fill("Test Candidate, backend engineer, London, Python");
  await page.locator("#remember").check();
  expect(urls).toHaveLength(0);
  await page.locator("#search").press("Enter");
  await expect(page.locator("#announce")).toContainText("2 matching jobs");
  expect(urls).toHaveLength(7);
  await expect(page.locator("article")).toHaveCount(2);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(320);
  const chat = page.locator("#chat summary");
  const message = page.locator("#message");
  await chat.press("Enter");
  await expect(message).toHaveValue(/monzo\/jobs\/11/);
  await expect(message).not.toHaveValue(/Test Candidate/);
  await page.locator("#fullOnce").press("Space");
  await expect(message).toHaveValue(/Test Candidate/);
  await page.locator("#additionalCV").fill("A one-time edit");
  await expect(message).toHaveValue(/A one-time edit/);
  await expect(message).not.toHaveValue(/Test Candidate/);
  await page.locator("#cancelChat").press("Enter");
  await expect(chat).toBeFocused();
  await expect(message).toHaveValue("");
  await chat.press("Enter");
  await expect(message).not.toHaveValue(/one-time edit|Test Candidate/);
  await expect(page.locator("#fullOnce")).not.toBeChecked();
  await page.locator("#cancelChat").press("Enter");
  expect(urls).toHaveLength(7);
  await page.locator("#focusMode").press("Space");
  await page.locator("#next").press("Enter");
  await expect(page.locator("article h2")).toBeFocused();
  await page.getByRole("button", { name: "Save job" }).press("Enter");
  await page.locator("#savedNav").press("Enter");
  await expect(page.locator("article h2")).toHaveText("Backend Engineer 12");
  await page.locator("#back").press("Enter");
  await expect(page.locator("#position")).toHaveText("Job 2 of 2");
  expect(await page.evaluate(() => JSON.stringify(localStorage))).not.toContain("Test Candidate");
  await page.reload();
  await expect(page.locator("#savedCount")).toHaveText("1");
  await expect(page.locator("#profile")).toHaveValue(/London/);
  offline = true;
  await page.locator("#search").press("Enter");
  await expect(page.locator("#announce")).toContainText("Couldn’t check");
  await expect(page.locator("article")).toHaveCount(0);
  offline = false;
  ids = [12, 13];
  await page.locator("#again").press("Enter");
  await expect(page.locator("#outcome")).toContainText("1 new match since");
  ids = [];
  await page.locator("#again").press("Enter");
  await expect(page.locator("#announce")).toContainText("No matches this time");
  await expect(page.locator("article")).toHaveCount(0);
});
