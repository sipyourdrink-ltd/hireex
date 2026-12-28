// Synthetic fixtures only. How the Node clients identify themselves and which
// boards and places they accept.
import test from "node:test";
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { Readable } from "node:stream";
import { fileURLToPath } from "node:url";
import { run } from "../../scripts/assistant-review.mjs";
import { postingLink, userAgent } from "../../scripts/assistant-postings.mjs";

const {version} = JSON.parse(await readFile(new URL("../package.json", import.meta.url), "utf8"));
const expected = `Hireex/${version} (+https://hireex.ai/employers/)`;
const publicSearch = ["--source", "public", "--limit", "2", "--consent"];
const findJobs = fileURLToPath(new URL("../../scripts/find-jobs.mjs", import.meta.url));
const reviewCli = fileURLToPath(new URL("../../scripts/assistant-review.mjs", import.meta.url));

async function directory(t) {
  const dir = await mkdtemp(join(tmpdir(), "hireex-identity-"));
  t.after(() => rm(dir, {recursive:true, force:true}));
  return dir;
}

const invoke = (dir, argv, input, fetch) =>
  run([...argv, "--dir", dir], {input:Readable.from([input]), fetch});

test("requests name the release and the employer page, or the operator's contact", t => {
  const previous = process.env.HIREEX_CONTACT;
  t.after(() => {
    if (previous === undefined) delete process.env.HIREEX_CONTACT;
    else process.env.HIREEX_CONTACT = previous;
  });
  delete process.env.HIREEX_CONTACT;
  assert.equal(userAgent(), expected);
  process.env.HIREEX_CONTACT = "jobs@operator.org";
  assert.equal(userAgent(), `Hireex/${version} (+jobs@operator.org)`);
  for (const bad of ["not a contact", "ftp://operator.org/", "a@b.org\r\nX-Other: 1", "x".repeat(321)]) {
    process.env.HIREEX_CONTACT = bad;
    assert.throws(userAgent, /HIREEX_CONTACT/);
  }
});

test("the public review sends that User-Agent with every board read", async t => {
  const calls = [];
  await invoke(await directory(t), ["prepare", ...publicSearch], "Backend engineer, London, Python",
    async (url, options) => { calls.push(options); return Response.json({jobs:[]}); });
  assert.equal(calls.length, 5);
  for (const options of calls) {
    assert.equal(options.headers["User-Agent"], expected);
    assert.equal(options.credentials, "omit");
  }
});

test("the no-install search sends that User-Agent too", async t => {
  const stub = join(await directory(t), "stub.mjs");
  await writeFile(stub, "globalThis.fetch = async (url, options) => {" +
    "process.stderr.write(String(options.headers?.['User-Agent']) + '\\n'); return Response.json({jobs:[]}); };");
  const env = {...process.env};
  delete env.HIREEX_CONTACT;
  const child = spawnSync(process.execPath, ["--import", stub, findJobs, "--search"],
    {input:"Backend engineer, London, Python", encoding:"utf8", env});
  assert.equal(child.status, 0, child.stderr);
  assert.deepEqual(child.stderr.trim().split("\n"), Array(5).fill(expected));
});

test("a place Hireex cannot filter by is refused before anything is read", async t => {
  const target = "Backend engineer, based in Ruritania, Python";
  assert.equal(globalThis.HireexSearch.locationGap(target), "Ruritania");
  const child = spawnSync(process.execPath, [findJobs, "--search"], {input:target, encoding:"utf8"});
  assert.equal(child.status, 2);
  assert.match(child.stderr, /Ruritania/);
  assert.equal(child.stdout, "");
  const dir = await directory(t);
  const never = () => assert.fail("read a board");
  for (const argv of [["prepare", ...publicSearch], ["authorize", ...publicSearch, "--days", "2", "--runs", "2"]]) {
    await assert.rejects(invoke(dir, argv, target, never), /Ruritania/);
  }
  const cli = spawnSync(process.execPath, [reviewCli, "prepare", ...publicSearch, "--dir", dir],
    {input:target, encoding:"utf8"});
  assert.equal(cli.status, 2);
  assert.match(cli.stderr, /Ruritania/);
});

test("collected postings follow the public search's location rules", async t => {
  const row = (id, location, work_type) => ({
    id:"11111111-1111-4111-8111-" + String(id).padStart(12, "0"), source:"lever",
    url:"https://jobs.lever.co/acme/" + id, company:"ACME", title:"Backend Engineer",
    location, work_type, action:"open", archived:false, duplicate:null, description:"",
  });
  const rows = [
    row(1, "London", "onsite"), row(2, "Berlin", "onsite"), row(3, "Remote - US only", "remote"),
    row(4, "EMEA", "remote"), row(5, "Worldwide", "remote"),
    {...row(6, "London", "onsite"), closed:true},
  ];
  const batch = await invoke(await directory(t), ["prepare", "--source", "local", "--limit", "5", "--consent"],
    "Backend engineer, London or remote, Python",
    async () => Response.json({page:1, page_size:50, total:rows.length, items:rows}));
  assert.deepEqual(batch.jobs.map(job => job.id.slice(-1)), ["1", "4", "5"]);
});

test("only the search's current boards are accepted from a saved report", async t => {
  const engine = globalThis.HireexSearch;
  t.after(() => { globalThis.HireexSearch = engine; });
  const link = "https://job-boards.greenhouse.io/figma/jobs/7";
  assert.equal(postingLink(link, "public", "figma-7"), link);
  const dir = await directory(t);
  const batch = await invoke(dir, ["prepare", ...publicSearch], "Backend engineer, London, Python",
    async url => {
      const board = url.match(/boards\/([a-z]+)\//)[1];
      if (!["figma", "monzo"].includes(board)) return Response.json({jobs:[]});
      const id = board === "figma" ? 7 : 8;
      const posting = {id, title:"Backend Engineer", location:{name:"London"},
        absolute_url:`https://job-boards.greenhouse.io/${board}/jobs/${id}`,
        first_published:"2026-12-01T00:00:00Z", content:"We require Python."};
      return Response.json(url.endsWith("/jobs") ? {jobs:[posting]} : posting);
    });
  const reviews = batch.jobs.map(job => ({id:job.id, score:50, evidence:job.evidence[0],
    reason:"Matches.", concern:"None stated."}));
  await run(["save", "--dir", dir], {input:Readable.from([JSON.stringify({batchId:batch.batchId, reviews})])});

  const boards = {...engine.boards}; delete boards.figma;
  globalThis.HireexSearch = Object.freeze({...engine, boards});
  assert.equal(postingLink(link, "public", "figma-7"), null);
  const shown = await run(["show", "--dir", dir]);
  assert.deepEqual(shown.review.jobs.map(job => job.id), ["monzo-8"]);
  assert.doesNotMatch(await readFile(shown.path, "utf8"), /figma\/jobs/);
});

test("unsupported exclusions never become an unrestricted assistant search", async t => {
  const target = "Backend engineer, remote. No US-only roles.";
  const dir = await directory(t);
  const stub = join(dir, "offline.mjs");
  await writeFile(stub, "globalThis.fetch = () => { throw Error('unexpected read'); };");
  const child = spawnSync(process.execPath, ["--import", stub, findJobs, "--search"], {input:target, encoding:"utf8"});
  assert.equal(child.status, 2);
  assert.match(child.stderr, /exclude US/);
  await assert.rejects(invoke(dir, ["prepare", ...publicSearch], target, () => assert.fail("read a board")), /exclude US/);
});

test("the assistant respects the narrower remote region on collected postings too", async t => {
  const job = {id:"11111111-1111-4111-8111-000000000012", source:"lever",
    url:"https://jobs.lever.co/acme/12", company:"ACME", title:"Backend Engineer",
    location:"Worldwide", work_type:"remote", action:"open", archived:false, duplicate:null,
    description:"<p>Location: This role will be based remotely in the EMEA region.</p><p>https://example.org</p>"};
  const review = async place => invoke(await directory(t), ["prepare","--source","local","--limit","2","--consent"],
    "Backend engineer, remote only, "+place,
    async () => Response.json({page:1,page_size:50,total:1,items:[job]}));
  assert.equal((await review("Canada")).jobs.length, 0);
  assert.match((await review("Poland")).jobs[0].location, /EMEA/);
});
