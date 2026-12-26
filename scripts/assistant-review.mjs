#!/usr/bin/env node
// One foreground action per invocation. Scheduling and inference both
// belong to the user's existing assistant. No provider or daemon here.
import { randomUUID } from "node:crypto";
import { lstat, mkdir, readFile, rename, rmdir, unlink, writeFile } from "node:fs/promises";
import { isAbsolute, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { parseArgs } from "node:util";
import { postingLink, shortlist } from "./assistant-postings.mjs";
import { renderReview } from "./assistant-report.mjs";

const usage = [
  "Use an absolute private --dir for every command. The latest report is review.html.",
  "prepare --dir PATH --source public|local --limit 1..5 --consent   < short English target",
  "authorize --dir PATH --source public|local --limit 1..5 --runs 1..30 --days 1..30 --consent   < short English target",
  "next | pause | status | show   --dir PATH",
  "save --dir PATH   < JSON with batchId and reviews [{id,score,evidence,reason,concern}]",
  "Only use --consent with permission to share criteria and posting excerpts with the acting assistant.",
  "Authorization permits at most one next attempt per UTC date. No schedule is installed.",
].join("\n");
const hour = 3600000;
const day = 24 * hour;
const iso = ms => new Date(ms).toISOString();
const integer = (value, max) => Number.isInteger(value) && value >= 1 && value <= max;
const validSource = source => ["local", "public"].includes(source);
class InputError extends Error {}
function requireInput(condition, message = usage) {
  if (!condition) throw new InputError(message);
}

function options([command, ...args]) {
  const setup = command === "prepare" || command === "authorize";
  requireInput(setup || ["next", "pause", "status", "show", "save"].includes(command));
  const names = ["dir"];
  if (setup) names.push("source", "limit", "consent");
  if (command === "authorize") names.push("runs", "days");
  let parsed;
  try {
    parsed = parseArgs({args, tokens:true, options:Object.fromEntries(
      names.map(name => [name, {type:name === "consent" ? "boolean" : "string"}]),
    )});
  } catch { throw new InputError(usage); }
  const values = parsed.values;
  requireInput(parsed.tokens.length === names.length && names.every(name => values[name]));
  requireInput(isAbsolute(values.dir) && !/^[\\/]{2}/.test(values.dir), "Use an absolute local directory.");
  if (setup) requireInput(validSource(values.source), "Choose public or local explicitly.");
  for (const key of ["limit", "runs", "days"]) {
    if (!values[key]) continue;
    requireInput(/^[1-9]\d?$/.test(values[key]) && integer(+values[key], key === "limit" ? 5 : 30));
    values[key] = +values[key];
  }
  return {command, ...values, dir:resolve(values.dir)};
}

async function readInput(input, maxBytes) {
  requireInput(!input.isTTY, "Supply the input via stdin.");
  let bytes = 0;
  const chunks = [];
  for await (const part of input) {
    const buffer = Buffer.from(part);
    bytes += buffer.length;
    requireInput(bytes <= maxBytes, "Input is too long.");
    chunks.push(buffer);
  }
  return Buffer.concat(chunks).toString("utf8");
}

async function settings(args, input) {
  const {source, limit} = args;
  const target = await readInput(input, 512);
  const criteria = globalThis.HireexSearch.profile(target);
  // Preserve the requested level for tomorrow without retaining free text.
  const levels = ["intern", "junior", "mid-level", "senior", "staff", "principal", "lead"]
    .filter(level => new RegExp("\\b" + level + "\\b", "i").test(target));
  requireInput(globalThis.HireexSearch.validProfile(criteria),
    "Give a short English target with a supported role, location and skills.");
  const gap = globalThis.HireexSearch.locationGap(target);
  requireInput(gap === null, "Hireex cannot filter by \"" + gap +
    "\" yet. Name a supported city, country or region, or leave the place out.");
  const excluded = globalThis.HireexSearch.refusedPlaces(target);
  requireInput(!excluded.length, "Hireex cannot exclude " + excluded.join(", ") +
    ". Name the places you can work in instead.");
  return {source, limit, criteria, levels};
}

async function inspect(path) {
  try { return await lstat(path); }
  catch (err) { if (err.code !== "ENOENT") throw err; }
}

function privatePath(stat) {
  return process.platform === "win32" || (stat.uid === process.getuid() && !(stat.mode & 0o077));
}

async function atomic(path, content) {
  const tmp = path + "." + randomUUID() + ".tmp";
  await writeFile(tmp, content, {flag:"wx", mode:0o600, flush:true});
  await rename(tmp, path);
}

// Serialize only local state changes. A slow board must not hold up Pause.
async function transaction(dir, change) {
  await mkdir(dir, {recursive:true, mode:0o700});
  const root = await inspect(dir);
  requireInput(root?.isDirectory() && privatePath(root), "Use a dedicated private directory (0700 on POSIX), not a symlink.");
  const lock = join(dir, ".assistant-lock");
  const receipt = join(dir, "assistant-review.json");
  const marker = join(dir, "PAUSED");
  const path = join(dir, "review.html");
  await mkdir(lock, {mode:0o700});
  try {
    const stat = await inspect(receipt);
    requireInput(!stat || (stat.isFile() && privatePath(stat) && stat.size <= 512 * 1024),
      "The review receipt must be a private regular file.");
    const state = stat ? JSON.parse(await readFile(receipt, "utf8")) :
      {version:1, schedule:null, lastRunDay:null, pending:null, latest:null};
    if (state.version !== 1) throw new Error("Unsupported receipt");
    const before = JSON.stringify(state);
    // An employer the search no longer covers leaves saved and pending lists too.
    for (const batch of [state.latest, state.pending]) {
      if (batch?.source !== "public" || !batch.jobs) continue;
      batch.jobs = batch.jobs.filter(job => {
        const board = /^([a-z\d]+)-\d+$/.exec(job.id)?.[1];
        return !board || Object.hasOwn(globalThis.HireexSearch.boards, board);
      });
    }
    const hasReport = Boolean(state.latest);
    const paused = await inspect(marker);
    if (state.schedule && paused) state.schedule.paused = true;
    if (state.schedule?.paused && state.pending?.scheduled) state.pending = null;
    const result = await change(state, path);
    if (result.review) {
      const previous = await inspect(path);
      requireInput(!previous || (hasReport && previous.isFile() && privatePath(previous)),
        "The report path is occupied. Use a dedicated private directory.");
      const {source, jobs} = result.review;
      requireInput(validSource(source) && jobs.every(job => postingLink(job.url, source, job.id)),
        "The receipt contains an invalid posting link.");
    }
    if (result.status === "active" && paused) {
      requireInput(stat && paused.isFile() && paused.size === 0, "Cannot clear an unrecognized pause marker.");
    }
    const after = JSON.stringify(state);
    if (before !== after) await atomic(receipt, after + "\n");
    if (result.status === "paused" && !paused) {
      await writeFile(marker, "", {flag:"wx", mode:0o600});
    } else if (result.status === "active" && paused) {
      // Reauthorization is the only operation that can supersede a pause.
      await unlink(marker);
    }
    if (result.review) await atomic(path, renderReview(result.review));
    return result;
  } finally {
    await rmdir(lock);
  }
}

function scheduleStatus(schedule, now) {
  if (!schedule) return "unauthorized";
  if (schedule.paused) return "paused";
  if (!(Date.parse(schedule.expiresAt) > now)) return "expired";
  if (!integer(schedule.remaining, 30)) return "exhausted";
  return "active";
}

function status(state, path, now) {
  const {schedule, lastRunDay, pending, latest} = state;
  const {batchId, checkedAt, source} = pending || {};
  return {
    status:scheduleStatus(schedule, now),
    schedule:schedule && {grantId:schedule.grantId, source:schedule.source, limit:schedule.limit, remaining:schedule.remaining,
      expiresAt:schedule.expiresAt, paused:schedule.paused, lastRunDay, criteria:schedule.criteria, levels:schedule.levels || []},
    pending:fresh(pending, now) ? {batchId, checkedAt, source} : null, path:latest ? path : null,
  };
}

function fresh(batch, now) {
  const elapsed = now - Date.parse(batch?.checkedAt);
  return elapsed >= 0 && elapsed < hour;
}

async function prepare(args, config, fetcher, now) {
  const scheduled = args.command === "next";
  const batchId = randomUUID();
  const start = await transaction(args.dir, state => {
    const time = now();
    const today = iso(time).slice(0, 10);
    const plan = state.schedule;
    if (scheduled) {
      const current = scheduleStatus(plan, time);
      if (current !== "active") return {status:current};
      if (state.lastRunDay && state.lastRunDay >= today) return {status:"already-ran"};
      if (fresh(state.pending, time)) return {status:"pending"};
      requireInput(validSource(plan.source) && integer(plan.limit, 5) &&
        globalThis.HireexSearch.validProfile(plan.criteria), "Invalid authorization.");
      // Reserve before doing any I/O. A failure or interruption still counts.
      state.lastRunDay = today;
      plan.remaining--;
      config = plan;
    }
    state.pending = {batchId, scheduled, source:config.source, checkedAt:iso(time)};
    return {status:"reserved"};
  });
  if (start.status !== "reserved") return start;
  const {source, criteria} = config;
  // An in-flight request can finish. A pause or expiry blocks further reads
  // and the transaction below discards any unsent results of this batch.
  const read = async (url, options) => {
    if (scheduled) {
      // A new grant may clear PAUSED. It must never revive an old request,
      // even with the same deadline. The last reserved attempt can finish.
      const allowed = await transaction(args.dir, state => ({
        allowed:state.pending?.batchId === batchId && state.pending.scheduled &&
          state.schedule?.grantId === config.grantId && !state.schedule.paused &&
          now() < Date.parse(state.schedule.expiresAt),
      }));
      if (!allowed.allowed) throw new Error("Authorization ended");
    }
    return fetcher(url, options);
  };
  const {jobs, sources} = await shortlist(config, read);
  return transaction(args.dir, state => {
    if (state.pending?.batchId !== batchId) return {status:"cancelled"};
    const time = now();
    if (scheduled && !(Date.parse(state.schedule?.expiresAt) > time)) {
      state.pending = null;
      return {status:"expired"};
    }
    const batch = {batchId, checkedAt:iso(time), source, criteria, levels:config.levels || [], sources};
    state.pending = jobs.length ? {...batch, scheduled, jobs} : null;
    return {
      status:jobs.length ? "ready" : sources.some(s => s.error) ? "unavailable" : "empty",
      ...batch, jobs:jobs.map(({id, title, company, location, attribution, published, evidence}) =>
        ({id, title, company, location, attribution, published, evidence})),
    };
  });
}

const exactKeys = (obj, keys) => obj && typeof obj === "object" && !Array.isArray(obj) &&
  Object.keys(obj).length === keys.length && keys.every(k => Object.hasOwn(obj, k));
const plain = s => typeof s === "string" && s.trim() && s.length <= 240 &&
  !/[\p{Cc}\p{Cf}<>@]|https?:\/\/|www\./iu.test(s);

function reviewBatch(raw, pending, now) {
  requireInput(pending?.jobs && fresh(pending, now), "No fresh pending batch. Prepare a new review.");
  let reply;
  try { reply = JSON.parse(raw); }
  catch { throw new InputError("Expected a single JSON object."); }
  const keys = ["id", "score", "evidence", "reason", "concern"];
  // JSON.parse accepts repeated keys. Count key tokens as well as checking
  // the exact closed shape below, including escaped spellings of a key.
  const tokens = raw.match(/"(?:\\.|[^"\\])*"(?:\s*:)?/g) ?? [];
  const count = tokens.filter(token => token.endsWith(":")).length;
  requireInput(exactKeys(reply, ["batchId", "reviews"]) && reply.batchId === pending.batchId &&
    Array.isArray(reply.reviews) && reply.reviews.length === pending.jobs.length &&
    count === 2 + keys.length * pending.jobs.length, "Expected this batch and exactly one review per opening.");
  const waiting = new Map(pending.jobs.map(job => [job.id, job]));
  const jobs = reply.reviews.map(item => {
    requireInput(exactKeys(item, keys), "Unexpected or missing review field.");
    const {id, score, evidence, reason, concern} = item;
    const job = waiting.get(id);
    requireInput(job && waiting.delete(id), "Unknown or repeated opening.");
    requireInput(Number.isInteger(score) && score >= 0 && score <= 100, "Use an integer score from 0 to 100.");
    requireInput(job.evidence.includes(evidence), "Copy one complete evidence line from this opening.");
    requireInput(plain(reason) && plain(concern), "Provide a plain reason and concern of 1–240 characters each.");
    return {...job, score, quote:evidence, reason:reason.trim(), concern:concern.trim()};
  });
  const {batchId, checkedAt, source, criteria, sources} = pending;
  return {version:1, batchId, checkedAt, reviewedAt:iso(now), source, criteria, levels:pending.levels || [], sources,
    jobs:jobs.sort((a,b) => b.score - a.score || a.id.localeCompare(b.id))};
}

export async function run(argv, {input = process.stdin, fetch = globalThis.fetch, now = Date.now, expectedGrant} = {}) {
  const args = options(argv);
  const {command, dir} = args;
  const config = ["prepare", "authorize"].includes(command) ? await settings(args, input) : null;
  if (command === "prepare" || command === "next") return prepare(args, config, fetch, now);
  const raw = command === "save" ? await readInput(input, 24576) : null;
  return transaction(dir, (state, path) => {
    const time = now();
    if (command === "authorize") {
      state.schedule = {...config, grantId:randomUUID(), remaining:args.runs, expiresAt:iso(time + args.days * day), paused:false, seen:[]};
      if (state.pending?.scheduled) state.pending = null;
    }
    if (expectedGrant !== undefined && expectedGrant !== state.schedule?.grantId) {
      return {status:"replaced"};
    }
    if (command === "pause" && state.schedule) {
      state.schedule.paused = true;
      if (state.pending?.scheduled) state.pending = null;
    }
    if (command === "show") {
      requireInput(state.latest, "No saved review in this directory.");
      return {status:"shown", path, review:state.latest};
    }
    if (command === "save") {
      const {pending, schedule} = state;
      if (pending?.scheduled) {
        requireInput(schedule && !schedule.paused && Date.parse(schedule.expiresAt) > time, "Authorization has ended.");
      }
      const review = reviewBatch(raw, pending, time);
      if (pending.scheduled) schedule.seen.push(...review.jobs.map(job => job.id));
      state.latest = review;
      state.pending = null;
      return {status:"saved", path, review};
    }
    return status(state, path, time);
  });
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  try {
    const result = await run(process.argv.slice(2));
    process.stdout.write(JSON.stringify(result) + "\n");
    if (result.status === "unavailable") process.exitCode = 1;
  } catch (err) {
    const invalid = err instanceof InputError;
    process.stderr.write((invalid ? err.message :
      "Review interrupted. Check the private directory. Use status or show before retrying.") + "\n");
    process.exitCode = invalid ? 2 : 1;
  }
}
