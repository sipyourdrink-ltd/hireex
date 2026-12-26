import { postingLink } from "./assistant-postings.mjs";

// Keep search terms, assistant output and posting text in text nodes only.
function escape(value) {
  return String(value ?? "").replaceAll("&", "&amp;").replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;").replaceAll('"', "&quot;").replaceAll("'", "&#39;");
}

const date = new Intl.DateTimeFormat("en-GB", {
  timeZone: "UTC", day: "numeric", month: "short", year: "numeric",
});

function when(value, includeTime = false) {
  if (!value || !Number.isFinite(Date.parse(value))) return "";
  const instant = new Date(value);
  const iso = instant.toISOString();
  const time = includeTime ? " · " + iso.slice(11, 16) + " UTC" : "";
  return `<time datetime="${iso}">${date.format(instant)}${time}</time>`;
}

function posting(job, position, source) {
  const href = postingLink(job.url, source, job.id);
  if (!href) return '<p class="notice">Posting link unavailable. Check the employer’s careers page.</p>';
  const host = escape(new URL(href).hostname);
  return `<div class="action">
    <a class="button" href="${escape(href)}" target="_blank" rel="noopener noreferrer" aria-describedby="title-${position}">Open posting
      <svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" aria-hidden="true">
        <path d="M3 13 13 3M4 3h9v9"/>
      </svg>
      <span class="sr"> at ${host} in a new tab</span>
    </a>
    <span class="meta" aria-hidden="true">${host} · New tab</span>
  </div>`;
}

function jobArticle(job, position, count, source) {
  const published = when(job.published);
  const scored = Number.isInteger(job.score) && job.score >= 0 && job.score <= 100;
  const quoted = job.quote && job.evidence.includes(job.quote);
  return `<article id="job-${position}" tabindex="-1" aria-labelledby="title-${position}">
    <div class="row meta">
      <span>Job ${position} of ${count}</span>
      ${count > 1 ? `<a href="#all" class="single">Show all ${count} jobs</a>
      <a href="#job-${position}" class="multiple" aria-describedby="title-${position}">Focus on this job</a>` : ""}
    </div>
    <h2 id="title-${position}"><bdi>${escape(job.title)}</bdi></h2>
    <div class="row">
      <p><strong><bdi>${escape(job.company)}</bdi></strong> · <bdi>${escape(job.location || "Location unavailable")}</bdi></p>
      <p class="meta">${published ? "Posted " + published : "Posting date unavailable"}</p>
    </div>
    <section>
      <h3>Assistant score <span>${scored ? job.score + "/100" : "unavailable"}</span></h3>
      <p dir="auto">${escape(job.reason)}</p>
    </section>
    <figure>
      ${quoted ? `<blockquote dir="auto">${escape(job.quote)}</blockquote>` :
        '<p class="notice">No matching excerpt found. Check the original posting.</p>'}
      <figcaption class="meta">${quoted ? "From the posting" : "Source"} · <bdi>${escape(job.attribution)}</bdi></figcaption>
    </figure>
    <section class="check">
      <h3>What to check</h3>
      <p dir="auto">${escape(job.concern)}</p>
    </section>
    ${posting(job, position, source)}
    ${count > 1 ? `<nav class="single" aria-label="Move between jobs">
      ${position > 1 ? `<a href="#job-${position - 1}">Previous job</a>` : ""}
      ${position < count ? `<a class="next" href="#job-${position + 1}">Next job</a>` : ""}
    </nav>` : ""}
  </article>`;
}

function searchDetails({ criteria, levels = [], source, sources = [], batchId, checkedAt }) {
  const { roles, skills, places, remote, remoteOnly } = criteria;
  const list = (values, empty) => values.map(value => `<bdi>${escape(value)}</bdi>`).join(", ") || empty;
  return `<details>
    <summary>Search criteria and sources</summary>
    <dl>
      <div><dt>Role</dt><dd>${list(roles, "Unspecified")}</dd></div>
      <div><dt>Level</dt><dd>${list(levels, "Unspecified")}</dd></div>
      <div><dt>Location</dt><dd>${list(places, "Any location")}</dd></div>
      <div><dt>Remote</dt><dd>${remoteOnly ? "Required" : remote ? "Requested" : "Unspecified"}</dd></div>
      <div><dt>Skills</dt><dd>${list(skills, "Unspecified")}</dd></div>
      <div><dt>Source</dt><dd>${source === "public" ? "Public employer boards" : "Local listings"}</dd></div>
      <div><dt>Checked</dt><dd>${when(checkedAt, true) || "Time unavailable"}</dd></div>
      <div><dt>Batch ID</dt><dd>${escape(batchId)}</dd></div>
    </dl>
    ${sources.length ? `<ul>${sources.map(item => `<li><bdi>${escape(item.name)}</bdi> · ${item.error ?
      "Check incomplete" : escape(item.count) + (item.count === 1 ? " listing" : " listings")}</li>`).join("")}</ul>` : ""}
    <p>To change your criteria, ask your assistant for a new search. Saving the next review in this folder replaces this report.</p>
  </details>`;
}

// Fragment navigation preserves the current job on reload without scripts or storage.
// Older browsers and printers get the full list.
const styles = `
:root {
  color-scheme: light dark;
  --paper: #fff;
  --wash: #f5f7f9;
  --ink: #1f242b;
  --muted: #565d65;
  --rule: #d5d8db;
  --brand: #a85b1e;
  --tone: #7f4212;
  --on-brand: #fff;
  --serif: Georgia, 'Times New Roman', serif;
  background: var(--paper);
  color: var(--ink);
  font: 100%/1.5 system-ui, -apple-system, sans-serif;
}
@media screen and (prefers-color-scheme: dark) {
  :root {
    --paper: #17191c;
    --wash: #242526;
    --ink: #f4f5f6;
    --muted: #c1c6cc;
    --rule: #47494c;
    --brand: #d9a441;
    --tone: #f3c383;
    --on-brand: #17191c;
  }
}
* { box-sizing: border-box; }
body, h1, h2, h3, p, figure, blockquote, dd, dl { margin: 0; }
body { overflow-wrap: anywhere; font-variant-numeric: tabular-nums; }
.shell { width: min(46rem, calc(100% - 2.5rem)); margin-inline: auto; }
.row, .brand, .action, .button { display: flex; align-items: center; gap: .5rem; }
.row, .action { flex-wrap: wrap; }
.row { justify-content: space-between; gap: .25rem 1rem; }
header { border-bottom: 1px solid var(--rule); padding-block: 1rem; }
.brand { font: 1.625rem/1 var(--serif); letter-spacing: -.04em; }
main { padding-top: clamp(1.5rem, 4vw, 2.5rem); }
h1, h2 { font-family: var(--serif); font-weight: 400; line-height: 1.12; letter-spacing: -.035em; text-wrap: balance; }
h1 { font-size: clamp(2.25rem, 6vw, 3.5rem); }
h2 { font-size: clamp(1.75rem, 5vw, 2.25rem); margin: .25rem 0 .5rem; }
h3 { font-size: 1rem; font-weight: 650; margin-bottom: .25rem; }
h3 span, .notice { color: var(--tone); }
h3 span { margin-inline-start: .25rem; }
.intro { margin-top: .5rem; color: var(--muted); }
.meta, details, footer { font-size: .875rem; color: var(--muted); }
.notice { margin-top: .75rem; font-weight: 600; }
#all { margin-top: 1.5rem; }
article, .empty { border-top: 1px solid var(--ink); padding-block: .5rem 1.5rem; }
.empty { padding-top: 1.5rem; }
article > .meta { min-height: 44px; }
section, figure, .action { margin-top: 1.25rem; }
section p, blockquote { max-width: 72ch; text-wrap: pretty; }
figure { border-inline-start: 3px solid var(--brand); padding-inline-start: 1rem; }
blockquote { font: 1.25rem/1.4 var(--serif); }
figcaption { margin-top: .375rem; }
.check { padding: .875rem 1rem; background: var(--wash); }
.action { gap: .5rem 1rem; }
a, summary {
  color: var(--tone);
  font-size: .9375rem;
  font-weight: 600;
  text-underline-offset: .21em;
  min-height: 44px;
  padding-block: .6875rem;
  scroll-margin-block: .75rem;
}
a { display: inline-flex; align-items: center; }
summary { cursor: pointer; width: fit-content; }
a:hover, summary:hover { color: var(--ink); text-decoration: underline; }
a:active, summary:active { text-decoration-thickness: 2px; }
a:focus-visible, summary:focus-visible { outline: 3px solid var(--ink); outline-offset: 3px; }
[tabindex="-1"]:focus-visible { outline: 2px solid var(--ink); outline-offset: .5rem; }
[tabindex="-1"] { scroll-margin-top: .75rem; }
.button {
  display: inline-flex;
  min-height: 46px;
  padding: .625rem 1.125rem;
  background: var(--brand);
  color: var(--on-brand);
  border: 1px solid var(--brand);
  border-radius: 6px;
  text-decoration: none;
}
.button:hover, .button:active { background: var(--tone); border-color: var(--tone); color: var(--on-brand); }
.sr { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); white-space: nowrap; }
.single, .multiple { display: none; }
@supports selector(:has(:target)) {
  @media screen {
    #all:not(:target) article:not(:first-child, :target),
    #all:has(article:target) article:not(:target) { display: none; }
    #all:not(:target) .single, #all:target .multiple { display: flex; }
  }
}
nav { margin-top: 1rem; gap: .75rem; border-top: 1px solid var(--rule); }
.next { margin-inline-start: auto; text-align: end; }
details, footer { border-top: 1px solid var(--rule); }
details { padding-block: .25rem; }
details p { margin-bottom: .875rem; }
dl div { display: grid; grid-template-columns: 6rem minmax(0, 1fr); padding-block: .5rem; border-top: 1px solid var(--rule); }
dd { color: var(--ink); }
ul { padding-inline-start: 1.25rem; }
footer { padding: 1.25rem 0 2rem; }
footer p + p { margin-top: 1rem; }
@media (max-width: 30rem) {
  .shell { width: calc(100% - 2rem); }
  header .row { align-items: flex-start; flex-direction: column; }
  .action { align-items: stretch; flex-direction: column; text-align: center; }
  .button { justify-content: center; }
}
@media print {
  :root { color-scheme: light; font-size: 11pt; }
  .shell { width: 100%; }
  article { break-inside: avoid; padding-block: .75rem; }
  section, figure, .action { margin-top: .75rem; }
  figure, .check, .action { break-inside: avoid; }
  .check { padding: 0; }
  .action .meta, .button svg, .sr { display: none; }
  .button { display: block; padding: 0; min-height: 0; background: none; border: 0; color: var(--ink); }
  .button::after { content: " · " attr(href); font-weight: 400; }
  details::details-content { content-visibility: visible; }
  summary { list-style: none; }
}
`;

export function renderReview(review) {
  const { jobs, reviewedAt, sources = [] } = review;
  const reviewed = when(reviewedAt, true);
  return `<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
  <meta http-equiv="x-dns-prefetch-control" content="off">
  <meta name="referrer" content="no-referrer">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Your shortlist · Hireex</title>
  <style>${styles}</style>
</head>
<body>
  <header>
    <div class="shell row">
      <div class="brand">
        <svg width="28" height="28" viewBox="0 0 32 32" aria-hidden="true">
          <rect width="32" height="32" rx="5" fill="#a85b1e"/>
          <path d="M8 8v16M16.5 8v16M8 16h8.5" fill="none" stroke="#fff" stroke-width="3.2"/>
          <circle cx="23.5" cy="22" r="2.15" fill="#fff"/>
        </svg>
        Hireex
      </div>
      <p class="meta">${reviewed ? "Reviewed " + reviewed : "Review time unavailable"}</p>
    </div>
  </header>
  <main class="shell">
    <h1>Your shortlist</h1>
    ${jobs.length ? '<p class="intro">Scores reflect your assistant’s assessment of fit. The suggested weights are 40 points for role and level, 30 for location and 30 for skills. They don’t predict hiring decisions.</p>' : ""}
    ${sources.some(item => item.error) ? '<p class="notice">Some sources couldn’t be fully checked. See the source list below.</p>' : ""}
    <div id="all" tabindex="-1">
      ${jobs.length ? jobs.map((job, i) => jobArticle(job, i + 1, jobs.length, review.source)).join("\n") :
        '<p class="empty">No scored jobs in this report. Check the search criteria and sources below.</p>'}
    </div>
    ${searchDetails(review)}
  </main>
  <footer class="shell">
    <p>This file contains your search criteria.${jobs.length > 1 ? " Printing includes all jobs and criteria." : ""}
    ${jobs.length ? "Confirm availability on the posting. Hireex doesn’t apply for you." : ""}</p>
    <p>Hireex Job Seeker License 1.0 · https://hireex.ai/license/1.0<br>
    Required Notice: Copyright (c) 2025-2026 Alex Chernysh (https://hireex.ai)</p>
  </footer>
</body>
</html>`;
}
