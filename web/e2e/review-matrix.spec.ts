import { readFile } from "node:fs/promises";
import { expect, test, type Locator, type Page } from "@playwright/test";
import today from "../messages/lanes/today-action.json";
import discovery from "../messages/lanes/discovery.json";
import decision from "../messages/lanes/job-decision.json";
import evidenceText from "../messages/lanes/requirement-evidence.json";
import drawer from "../messages/lanes/drawer.json";
import reply from "../messages/lanes/reply-suggestion.json";
import { posting, evidence, requirement, ownerId, runId, date } from "../tests/fixtures/review-jobs";

async function fixtures(page: Page) {
  const run = { id: runId, status: "queued", limits: { max_wall_seconds: 60, max_network_calls: 10, max_tokens: 1000 },
    usage: { wall_seconds: 0, network_calls: 0, tokens: 0 }, stop_actor: null, stop_reason: null,
    created_at: date, updated_at: date, started_at: null, finished_at: null, heartbeat_at: null };
  const saved = { meta: { sections: { jobs: 1 } }, jobs: [posting], evidence: [evidence] };
  const rows: Record<string, unknown> = {
    "/account": { id: ownerId, role: "owner", auth_mode: "local", created_at: date },
    "/settings": { experience_mode: "standard", auto_pipeline: false },
    "/settings/profile": { profile: { headline: "Synthetic role" }, version: 2 },
    "/onboarding/draft": { initialized: true, ready: true, needs_onboarding: false, sample_data: false,
      draft: null, recovery: [], profile: null, profile_version: 2, settings: {} },
    "/healthz": { status: "ready", ready: true, checks: { migrations: true, database: true, static: true, static_required: true } },
    "/saved-views": { views: [] }, "/discovery/runs": { items: [run], total: 1, page: 1, page_size: 1 },
    ["/discovery/runs/"+runId]: run,
    ["/discovery/runs/"+runId+"/events"]: { run, events: [], latest_sequence: 0, poll_interval_ms: 5000 },
    "/discovery/schedule": { enabled: false, interval_seconds: 86400, mode: "lite", triggers: [], next_run_at: null, last_run_at: null, last_run_id: null },
    ["/jobs/"+posting.id]: { item: posting, previous_id: null, next_id: null,
      evaluation: { posting_id: posting.id, score: 97, raw_score: 100, model_fit: 100, freshness: 85,
        criteria: [{ name: "US residency", kind: "requirement", met: false, note: "The role requires US residence." }],
        evidence: [], missing_requirements: [], reasoning: "Location requires confirmation.", tailoring: "",
        model: "fixture", provider: "local", profile_version: 2, updated_at: date } },
    ["/jobs/"+posting.id+"/evidence"]: { profile_version: 2, requirements: [requirement], links: [evidence] },
    ["/jobs/"+posting.id+"/state"]: { posting_id: posting.id, action: posting.action, archived: false, reason: null, note: null, updated_at: date },
    "/privacy/export": saved,
  };
  const writes: string[] = [];
  await page.route("**/api/**", async (route) => {
    const url = new URL(route.request().url());
    const path = url.pathname.slice(4);
    if (route.request().method() !== "GET") writes.push(path);
    if (path === "/jobs") {
      const scoped = url.searchParams.get("run_id") === runId;
      return route.fulfill({ json: scoped
        ? { scope: "run", run: { id: runId, state: "automation_disabled", status: "queued", observed_count: 0 },
            items: [], total: 0, page_size: 5, page: 1, has_next: false }
        : { items: [posting], total: 1, page_size: 20, page: 1, has_next: false } });
    }
    return path in rows ? route.fulfill({ json: rows[path] }) : route.fulfill({ status: 404, json: {} });
  });
  await page.addInitScript(({ owner }) => {
    if (!localStorage.getItem("hireex.today.v1."+owner)) localStorage.setItem("hireex.today.v1."+owner,
      JSON.stringify({ lastVisit: Date.now()-15*86400000 }));
    Object.defineProperty(navigator, "clipboard", { configurable: true, value: {
      writeText: async (value: string) => { (window as Window & {copied?: string}).copied = value; },
    } });
  }, { owner: ownerId });
  return { writes, saved };
}

const dimensions = [
  { name: "phone-320", width: 320, height: 690, touch: true },
  { name: "phone-390", width: 390, height: 844, touch: true },
  { name: "zoom-200", width: 640, height: 900, touch: false },
  { name: "desktop", width: 1280, height: 900, touch: false },
];
for (const size of dimensions) {
  test.describe(size.name, () => {
    // Browser zoom reduces the CSS viewport while preserving physical pixels.
    const scale = size.name === "zoom-200" ? 2 : 1;
    test.use({ viewport: { width: size.width/scale, height: size.height/scale }, deviceScaleFactor: scale, hasTouch: size.touch });
    for (const locale of ["en","ru","he"] as const) {
      test(locale + " checks Today, search state, evidence, reply and export", async ({ page }, info) => {
        const { writes, saved } = await fixtures(page);
        const prefix = locale === "en" ? "" : "/"+locale;
        const navigate = async (p: string) => {
          await page.goto(prefix+p);
        };
        const activate = async (element: Locator) => {
          if (size.touch) await element.tap();
          else { await element.focus(); await element.press("Enter"); }
        };
        async function fits() {
          const widths = await page.evaluate(() => ({
            scroll: document.documentElement.scrollWidth, viewport: document.documentElement.clientWidth,
          }));
          if (widths.scroll > widths.viewport+1) {
            const overflow = await page.evaluate(() => Array.from(document.querySelectorAll<HTMLElement>("body *")).filter((el) => {
              const r=el.getBoundingClientRect(); return r.width>0 && (r.right>innerWidth+1 || r.left < -1);
            }).map(el=>({tag:el.tagName,cls:String(el.className).slice(0,90),width:Math.round(el.getBoundingClientRect().width)})).slice(0,18));
            expect(widths.scroll,JSON.stringify(overflow)).toBeLessThanOrEqual(widths.viewport+1);
          }
        }
        await navigate("/");
        const action = page.getByTestId("today-action");
        await expect(action).toContainText(today[locale].automation_disabled);
        await expect(action).toContainText(today[locale].returning);
        await expect(action).toContainText(today[locale].five);
        await expect(action.getByRole("link",{name:today[locale].longer})).toBeVisible();
        await expect(action).not.toContainText(posting.title);
        await fits();
        const search = action.getByRole("link",{name:today[locale].search});
        const rectangle = await search.boundingBox();
        expect(rectangle?.height).toBeGreaterThanOrEqual(size.touch ? 44 : 24);
        if (size.touch) {
          await activate(search);
        } else {
          // Use the actual tab order, including the skip link and the optional action.
          await page.keyboard.press("Tab");
          await expect(page.locator('a[href="#main-content"]')).toBeFocused();
          await page.keyboard.press("Enter");
          await expect(page.locator("#main-content")).toBeFocused();
          for (let i = 0; i < 12 && !await search.evaluate(el => el === document.activeElement); i++) {
            await page.keyboard.press("Tab");
          }
          await expect(search).toBeFocused();
          await page.keyboard.press("Tab");
          await expect(action.getByRole("button", { name: today[locale].mark })).toBeFocused();
          await page.keyboard.press("Tab");
          await expect(action.getByRole("link", { name: today[locale].longer })).toBeFocused();
          await page.keyboard.press("Shift+Tab");
          await page.keyboard.press("Shift+Tab");
          await expect(search).toBeFocused();
          await page.keyboard.press("Enter");
        }
        await expect(page).toHaveURL(new RegExp("run_id="+runId));
        await expect(page.getByTestId("discovery-current")).toBeVisible();
        await expect(page.getByText(discovery[locale]["discovery.results.automation_disabled"], {exact:true})).toBeVisible();
        await fits();

        await navigate("/jobs");
        const open = page.getByTestId("job-match-"+posting.id);
        await activate(open);
        const dialog = page.getByTestId("job-drawer");
        await expect(dialog).toHaveAttribute("dir", locale === "he" ? "rtl" : "ltr");
        await expect(dialog.getByTestId("decision-question")).toContainText(decision[locale].requirement);
        await fits();
        const proof = dialog.getByRole("tab", { name: drawer[locale]["drawer.tabs.evidence"] });
        await activate(proof);
        const panel = dialog.getByTestId("requirement-evidence");
        await expect(panel).toContainText(evidence.excerpt);
        await expect(panel).toContainText(evidenceText[locale].needsReview);
        await activate(panel.getByRole("button",{name:evidenceText[locale].edit}));
        await expect(panel.getByRole("textbox", {name:evidenceText[locale].source_label})).toBeFocused();
        await expect(panel.getByRole("textbox", {name:evidenceText[locale].excerpt})).toHaveValue(evidence.excerpt);
        await activate(panel.getByRole("button",{name:evidenceText[locale].cancel}));
        await expect(panel.getByRole("button",{name:evidenceText[locale].edit})).toBeFocused();
        await activate(dialog.getByTestId("drawer-copy-summary"));
        expect(await page.evaluate(() => (window as Window & {copied?: string}).copied)).toContain(posting.title+" — "+posting.company);
        await panel.getByText(evidence.excerpt).scrollIntoViewIfNeeded();
        const shot = info.outputPath("evidence-"+locale+"-"+size.name+".png");
        await page.screenshot({ path: shot });
        await info.attach("requirement-evidence", { path: shot,contentType:"image/png" });
        await activate(dialog.getByRole("tab",{name:drawer[locale]["drawer.tabs.summary"]}));
        await activate(dialog.getByRole("button",{name:reply[locale].open}));
        const text = dialog.getByRole("textbox",{name:reply[locale].prompt});
        const message = "נשמח לתאם ראיון. Contact hiring@example.test. Дата 14/12.";
        await text.fill(message);
        await expect(text).toHaveAttribute("dir","auto");
        await activate(dialog.getByRole("button",{name:reply[locale].check}));
        await expect(dialog.getByRole("button",{name:reply[locale].apply})).toBeVisible();
        await expect(text).toHaveValue(message);
        await activate(dialog.getByRole("button",{name:today[locale].saveReply}));
        await fits();
        await page.keyboard.press("Escape");
        await expect(dialog).toHaveCount(0);
        await expect(open).toBeFocused();

        await navigate("/data");
        const download = page.waitForEvent("download");
        await activate(page.getByTestId("privacy-export").getByRole("button"));
        const file = await (await download).path();
        expect(JSON.parse(await readFile(file!,"utf8"))).toEqual(saved);
        await expect(page.getByTestId("privacy-export-result")).toBeVisible();
        await fits();
        await navigate("/");
        await expect(action).toContainText(today[locale].realReply);
        await activate(action.getByRole("button",{name:today[locale].mark}));
        await expect(action).toContainText(today[locale].doneBody);
        await navigate("/");
        await expect(action).toContainText(today[locale].doneBody);
        const stored = await page.evaluate((id) => JSON.parse(localStorage.getItem("hireex.today.v1."+id) ?? "{}"),ownerId);
        expect(stored.firstActionSeconds).toBeGreaterThanOrEqual(0);
        expect(JSON.stringify(stored)).not.toContain(message);
        expect(writes).toEqual([]);
      });
    }
  });
}
