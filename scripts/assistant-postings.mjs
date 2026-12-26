// The input here is untrusted posting data. No model, profile, account,
// stored score, action history, or employer link is consulted for a review.
import { readFileSync } from "node:fs";
import "../web/public/find/engine.js";

const engine = globalThis.HireexSearch;
const localJobs = "http://127.0.0.1:8080/api/jobs?action=open&archived=false&sort=recent&page=1&page_size=50";
const credits = {
  airtable: "Airtable shared view", ashby: "Ashby", greenhouse: "Greenhouse",
  jobicy: "Jobicy", lever: "Lever", remoteok: "Remote OK", rippling: "Rippling",
  smartrecruiters: "SmartRecruiters", workable: "Workable",
};

// Employers and boards can see who is asking. Same text as the Python client.
export function userAgent() {
  const {version} = JSON.parse(readFileSync(new URL("../web/package.json", import.meta.url), "utf8"));
  const contact = process.env.HIREEX_CONTACT || "https://hireex.ai/employers/";
  let usable = contact.length <= 320 && !/[\s\p{Cc}]/u.test(contact);
  if (usable && !/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(contact)) {
    try {
      const url = new URL(contact);
      usable = ["http:", "https:"].includes(url.protocol) && Boolean(url.hostname);
    } catch { usable = false; }
  }
  if (!usable) throw new Error("HIREEX_CONTACT must be an email address or http(s) URL.");
  return `Hireex/${version} (+${contact})`;
}

export function identified(fetcher) {
  const agent = userAgent();
  return (url, options = {}) =>
    fetcher(url, {...options, headers:{...options.headers, "User-Agent":agent}});
}

// Only used for display. Never dereference an arbitrary posting URL. Avoid
// rewriting query-dependent links to a different job or exposing private links.
export function postingLink(value, source, id) {
  if (typeof value !== "string" || value.length > 1024 ||
      !/^https:\/\/[a-z\d.-]+\//i.test(value) || /[\s\\#<>"]/.test(value)) return null;
  let link;
  try { link = new URL(value); } catch { return null; }
  const host = link.hostname;
  if (!/^(?:[a-z\d-]+\.)+[a-z]{2,}$/.test(host) ||
      /(?:^|\.)(?:localhost|local|internal|lan|home|invalid|test|example|example\.(?:com|net|org))$/.test(host) ||
      link.pathname === "/") return null;
  if (value.includes("?") && !(host === "stripe.com" && link.pathname === "/jobs/search" &&
      /^\?gh_jid=[1-9]\d*$/.test(link.search))) return null;
  if (source === "public") {
    const match = /^([a-z\d]+)-([1-9]\d*)$/.exec(id);
    if (!match || !Object.hasOwn(globalThis.HireexSearch.boards, match[1])) return null;
    const [, board, number] = match;
    const greenhouse = ["boards.greenhouse.io", "job-boards.greenhouse.io"].includes(host) &&
      link.pathname === "/" + board + "/jobs/" + number;
    const stripe = board === "stripe" && host === "stripe.com" &&
      link.pathname === "/jobs/search" && link.search === "?gh_jid=" + number;
    if (!greenhouse && !stripe) return null;
  }
  return link.href;
}

function text(value, limit) {
  if (typeof value !== "string") return "";
  const plain = value.replace(/\s+/g, " ").trim();
  if (/[\p{Cc}\p{Cf}<>@]|https?:\/\/|www\.|\b(?:\d[ ().+-]*){9}/iu.test(plain)) return "";
  return plain.slice(0, limit);
}

function postingText(content) {
  if (typeof content !== "string") return "";
  // One pass for the board's small entity vocabulary. Preserve literal
  // encoded markup as text. Only the known nested space is whitespace.
  const entities = {
    lt:"<", "#60":"<", gt:">", "#62":">", amp:"&", quot:'"', "#39":"'", "#x27":"'",
    nbsp:" ", "amp;nbsp":" ", "#160":" ", "#xa0":" ",
  };
  return content.slice(0, 80000)
    .replace(/&(amp;nbsp|nbsp|amp|lt|gt|quot|#(?:60|62|160|xa0|39|x27));/gi,
      (_, name) => entities[name.toLowerCase()])
    .replace(/<\/?(?:li|p|div|br|h[1-6])\b[^<>]*>/gi, "\n")
    .replace(/<[^<>]*>/g, " ");
}

function excerpts(content, criteria, employer) {
  const plain = postingText(content);
  const lines = new Set();
  for (const sentence of plain.split(/\n+|(?<=[.!?;])\s+/)) {
    const line = text(sentence, 220);
    if (line.length < 8 || /\b(?:system prompt|ignore|assistant|instructions?|password|token|api key|click|download)\b/i.test(line)) continue;
    lines.add(line);
  }
  const ranked = [];
  for (const line of lines) {
    if (/\b(application limits?|sales incentive compensation|annual bonus plan|equal opportunity employer|recruitment privacy)\b/i.test(line)) continue;
    // A brand mention alone is ambiguous. Explicit use of the tool still counts.
    const toolUse = /\b(?:use|using|proficient in|proficiency with|experience (?:in|with)|knowledge of|skilled in|fluency in)\s+figma\b/i.test(line);
    const skills = engine.profile(line).skills.filter(skill =>
      skill.toLowerCase() !== String(employer).toLowerCase() || toolUse);
    const overlap = skills.some(skill => criteria.skills.includes(skill));
    // A requirement can include a recency window ("in the past five years").
    // Keep explicit requirements even when a history phrase also appears.
    const qualification = /\b(experience|you|your|candidate|applicants?|must|required|minimum|proficiency)\b/i.test(line);
    const history = /\b(?:last|past|nearly|over|for)\s+\d+\+?\s+years?\b|\byears? ago\b/i.test(line);
    if (history && !qualification) continue;
    const years = /\b\d{1,2}\+?\s+years?\b/i.test(line) &&
      (qualification || /\b(working|building|developing|designing|managing)\b|\d\+\s+years?\b/i.test(line));
    const restriction = /\b(?:miles?|kilometers?|kilometres?|reside|residency|work authorization|right to work|sponsorship|must be based|based remotely in)\b/i.test(line);
    const relevant = /\b(experience|proficien\w+|expertise|required|must|eligible|based in|remote|hybrid|qualifications)\b/i.test(line);
    if (skills.length || years || restriction || relevant) {
      ranked.push({line, years, restriction, weight: Number(overlap) * 4 + Number(relevant)});
    }
  }
  // Reserve one slot each for tenure and location before filling with skills.
  ranked.sort((a, b) => b.weight - a.weight);
  const priority = [ranked.find(item => item.years), ranked.find(item => item.restriction)];
  return [...new Set([...priority, ...ranked].filter(Boolean))].slice(0, 3).map(item => item.line);
}

async function boundedJSON(response) {
  if (!response.ok || !response.body) throw new Error("unavailable");
  let size = 0;
  const chunks = [];
  for await (const chunk of response.body) {
    size += chunk.byteLength;
    if (size > 4 * 1024 * 1024) throw new Error("size");
    chunks.push(chunk);
  }
  return JSON.parse(await new Blob(chunks).text());
}

function card(job, lines) {
  const title = text(job.title, 140);
  const company = text(job.company, 100);
  const location = text(job.location, 120);
  const url = postingLink(job.url);
  if (!title || !company || !url) return null;
  const published = typeof job.published === "string" && Number.isFinite(Date.parse(job.published))
    ? new Date(job.published).toISOString() : null;
  const evidence = [...new Set([...lines, title, location].filter(Boolean))];
  return {id:job.id, title, company, location, attribution:job.attribution, published, evidence, url};
}

async function publicJobs(criteria, fetcher) {
  const details = new Map();
  const read = identified(fetcher);
  // Reuse the existing search's individual detail reads. Do not clone a
  // response into an unbounded second stream, or make another request.
  const result = await engine.search(criteria, {fetch:async (url, options) => {
    const response = await read(url, options);
    const detail = url.match(/\/boards\/([a-z\d]+)\/jobs\/(\d+)$/);
    if (!response.ok || !detail) return response;
    const row = await boundedJSON(response);
    details.set(detail[1] + "-" + detail[2], excerpts(row?.content, criteria, detail[1]));
    return Response.json(row);
  }});
  const sources = result.sources.map(({name, count, error}) => ({name, count, error}));
  const jobs = result.jobs.map(job => {
    // The engine verified the board, ID and HTTPS path. Preserve only
    // Stripe's numeric job selector, never a referral or tracking string.
    const url = new URL(job.url);
    url.hash = "";
    url.search = url.hostname === "stripe.com" ? "?gh_jid=" + job.id.split("-")[1] : "";
    return card({...job, url:url.href, attribution:"Greenhouse"}, details.get(job.id) ?? []);
  });
  return {sources, jobs};
}

function localCard(row, criteria) {
  // Deliberately select fields from the actual Lite JobItem. In particular,
  // never include a private Airtable identifier or a saved match evaluation.
  if (row?.action !== "open" || row.archived !== false || row.closed === true || row.duplicate ||
      typeof row.source !== "string" || !Object.hasOwn(credits, row.source) ||
      typeof row.id !== "string" || !/^[a-f\d]{8}(?:-[a-f\d]{4}){3}-[a-f\d]{12}$/i.test(row.id)) return null;
  const title = text(row.title, 140);
  if (!engine.profile(title).roles.some(role => criteria.roles.includes(role))) return null;
  const location = text(row.location, 100);
  const mode = ["hybrid","remote","onsite"].includes(row.work_type) ? row.work_type : "";
  // Lite keeps the work type beside the location; the engine reads one string.
  if (criteria.remoteOnly && mode && mode !== "remote") return null;
  if (!engine.fitsLocation(criteria, mode === "remote" ? location + "; Remote" : location)) return null;
  const region = engine.remoteRegion(postingText(row.description));
  if (region && !engine.fitsLocation(criteria, "Remote - " + region)) return null;
  return card({
    id:row.id, title, company:row.company, location:[region || location, mode].filter(Boolean).join(" · "),
    attribution:credits[row.source], published:row.posted_at, url:row.url,
  }, excerpts(row.description, criteria, row.company));
}

async function collectedJobs(criteria, fetcher) {
  const source = {name:"Hireex Lite", count:0, error:null};
  try {
    const page = await boundedJSON(await fetcher(localJobs, {
      method:"GET", credentials:"omit", redirect:"error", cache:"no-store",
      referrerPolicy:"no-referrer", signal:AbortSignal.timeout(9000),
    }));
    if (page?.page !== 1 || page.page_size !== 50 || !Number.isSafeInteger(page.total) ||
        !Array.isArray(page.items) || page.items.length !== Math.min(page.total, 50)) {
      throw new Error("shape");
    }
    source.count = page.items.length;
    return {sources:[source], jobs:page.items.map(row => localCard(row, criteria))};
  } catch {
    source.error = "Could not read open jobs from Hireex Lite at 127.0.0.1:8080.";
    return {sources:[source], jobs:[]};
  }
}

export async function shortlist({source, criteria, limit, seen = []}, fetcher) {
  const result = source === "public" ? await publicJobs(criteria, fetcher) : await collectedJobs(criteria, fetcher);
  const jobs = [];
  const ids = new Set(seen);
  const urls = new Set();
  for (const job of result.jobs) {
    if (!job || ids.has(job.id) || urls.has(job.url)) continue;
    ids.add(job.id);
    urls.add(job.url);
    jobs.push(job);
    if (jobs.length === limit) break;
  }
  return {jobs, sources:result.sources};
}
