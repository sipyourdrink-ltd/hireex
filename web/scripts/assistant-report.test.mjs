import test from "node:test";
import assert from "node:assert/strict";
import { renderReview } from "../../scripts/assistant-report.mjs";

const quote = "We use Python and PostgreSQL.";
const posting = {
  id: "monzo-11", title: "Backend Engineer", company: "Monzo", location: "London",
  published: "2026-02-09T13:00:00Z", attribution: "Greenhouse",
  url: "https://job-boards.greenhouse.io/monzo/jobs/11",
  score: 85, quote, evidence: [quote, "Other source material"],
  reason: "Python matches your criteria.", concern: "Confirm the number of office days.",
};
const review = {
  version: 1, batchId: "batch-a", source: "public",
  checkedAt: "2026-02-10T13:50:22Z", reviewedAt: "2026-02-10T14:02:00Z",
  criteria: { roles: ["Backend engineer"], skills: ["Python"], places: ["UK"], remote: true, remoteOnly: false },
  sources: [{ name: "Monzo", count: 12, error: null }],
  jobs: [posting],
};

test("a standalone shortlist distinguishes scores, evidence, uncertainty and the link destination", () => {
  const html = renderReview(review);
  assert.match(html, /^<!doctype html>/i);
  for (const item of ["Assistant score", "85/100", "What to check", "Greenhouse", "12 listings",
    "Posted", "9 Feb 2026", "13:50 UTC", "14:02 UTC", "batch-a", "job-boards.greenhouse.io · New tab",
    posting.reason, posting.concern, quote, `href="${posting.url}"`]) {
    assert.ok(html.includes(item), item);
  }
  assert.match(html, /rel="noopener noreferrer"/);
  assert.match(html, /name="referrer" content="no-referrer"/);
  assert.match(html, /default-src 'none'/);
  assert.doesNotMatch(html, /<(?:script|link|img|form|iframe|object)\b|\burl\(|@import/i);
  assert.doesNotMatch(html, /Other source material|Next job|Previous job|Show all|85%/);
});

test("job navigation uses local fragments in supplied order, with all postings available in print", () => {
  const second = {
    ...posting, id: "stripe-22", company: "Stripe", title: "API Engineer",
    url: "https://stripe.com/jobs/search?gh_jid=22", score: 0, published: null,
  };
  const html = renderReview({ ...review, jobs: [posting, second] });
  assert.ok(html.indexOf(posting.title) < html.indexOf(second.title));
  assert.match(html, /href="#all"[^>]*>Show all 2 jobs/);
  assert.match(html, /href="#job-2">Next job/);
  assert.match(html, /href="#job-1">Previous job/);
  assert.match(html, /id="job-2" tabindex="-1"/);
  assert.match(html, /Job 2 of 2/);
  assert.match(html, /<span>0\/100<\/span>/);
  assert.ok(html.includes(`href="${second.url}"`));
  assert.match(html, /Posting date unavailable/);
  assert.match(html, /@media print/);
  assert.match(html, /attr\(href\)/);
});

test("untrusted text cannot add markup or expose unrelated fields", () => {
  const text = `</style><script>run()</script>" & 'דוגמה'`;
  const job = { ...posting, title: text, company: text, location: text, attribution: text,
    reason: text, concern: text, quote: text, evidence: [text], privateNote: "private field" };
  const html = renderReview({
    ...review, batchId: text, jobs: [job], criteria: { ...review.criteria, skills: [text] },
    sources: [{ name: text, count: 0, error: "internal error details" }], cv: "raw résumé",
  });
  assert.equal(html.toLowerCase().includes("<script"), false);
  assert.doesNotMatch(html, /private field|internal error details|raw résumé/);
  assert.ok(html.includes("&lt;script&gt;run()&lt;/script&gt;&quot; &amp; &#39;דוגמה&#39;"));
  assert.match(html, /Check incomplete/);
  assert.doesNotMatch(html, /0 listings/);
});

test("withholds unsafe links, out-of-range scores and unsupported quotes", () => {
  for (const url of ["javascript:alert(1)", "file:///private/path", "https://localhost/jobs/1",
    "https://board.invalid/job/1", "https://user@stripe.com/jobs/1",
    "https://stripe.com/jobs/search?gh_jid=22&tracking=private", "https://stripe.com/jobs/search?gh_jid=11",
    "https://job-boards.greenhouse.io/monzo/jobs/12", "https://job-boards.greenhouse.io/figma/jobs/11"]) {
    const job = { ...posting, url, score: 101, quote: "Missing from evidence" };
    const html = renderReview({ ...review, jobs: [job] });
    assert.doesNotMatch(html, /href="|101\/100|Missing from evidence/);
    assert.match(html, /Posting link unavailable/);
    assert.match(html, /No matching excerpt/);
  }
});

test("a local entry retains its source and reports missing location without inventing one", () => {
  const job = { ...posting, id: "local-job", attribution: "Lever", location: "",
    url: "https://jobs.lever.co/team/role" };
  const html = renderReview({ ...review, source: "local", jobs: [job] });
  assert.match(html, /Local listings/);
  assert.match(html, /Location unavailable/);
  assert.match(html, /Lever/);
  assert.ok(html.includes(`href="${job.url}"`));
  assert.match(html, /replaces this report/);
});

test("empty and incomplete local reports preserve criteria without implying a successful search", () => {
  const html = renderReview({ ...review, jobs: [], source: "local",
    criteria: { ...review.criteria, places: [], skills: [], remoteOnly: true },
    sources: [{ name: "Hireex Lite", count: 0, error: "Unavailable" }],
  });
  assert.match(html, /No scored jobs/);
  assert.match(html, /Some sources couldn’t be fully checked/);
  assert.match(html, /Local listings/);
  assert.match(html, /Any location/);
  assert.match(html, /Required<\/dd>/);
  assert.doesNotMatch(html, /Open posting|0 listings|<article\b/);
});
