// Exercise the real loopback server and the public CLI API with synthetic grants only.
import test from "node:test";
import assert from "node:assert/strict";
import { mkdtemp, rm } from "node:fs/promises";
import { request } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { startControls } from "../../scripts/assistant-controls.mjs";
import { run } from "../../scripts/assistant-review.mjs";

const body = "confirm=pause";
const headers = {"Content-Type":"application/x-www-form-urlencoded", "Content-Length":body.length};

function read(url, method = "GET", fields = {}, data = "") {
  return new Promise((resolve, reject) => {
    const req = request(url, {method, headers:fields, agent:false}, response => {
      let text = "";
      response.setEncoding("utf8");
      response.on("data", part => { text += part; });
      response.on("end", () => resolve({code:response.statusCode, headers:response.headers, text}));
    });
    req.on("error", reject);
    req.end(data);
  });
}

async function fixture(t) {
  const dir = await mkdtemp(join(tmpdir(), "hireex-pause-"));
  t.after(() => rm(dir, {recursive:true, force:true}));
  const authorize = days => run(["authorize", "--dir", dir, "--limit", "3", "--days", days,
    "--runs", "6", "--source", "public", "--consent"], {input:"Backend Engineer, London, Python"});
  const grant = await authorize("6");
  const controls = await startControls(dir);
  t.after(controls.close);
  const origin = new URL(controls.url).origin;
  const pause = controls.url + "pause";
  return {...controls, grant, dir, origin, pause, authorize, submit:() => read(pause, "POST", {...headers, origin}, body)};
}

test("controls never enable automation or bind a listener for an unconfigured directory", async t => {
  const dir = await mkdtemp(join(tmpdir(), "hireex-unconfigured-"));
  t.after(() => rm(dir, {recursive:true, force:true}));
  await assert.rejects(startControls(dir), /No daily/);
  assert.equal((await run(["status", "--dir", dir])).status, "unauthorized");
});

test("short-lived local link serves private status only and a visible keyboard-accessible Pause", async t => {
  const {url, expiresAt, dir} = await fixture(t);
  assert.match(url, /^http:\/\/127\.0\.0\.1:\d+\/[A-Za-z0-9_-]{32}\/$/);
  const ttl = Date.parse(expiresAt) - Date.now();
  assert.ok(ttl > 590000 && ttl <= 600000);
  const second = await startControls(dir);
  t.after(second.close);
  assert.notEqual(new URL(second.url).pathname, new URL(url).pathname);
  const response = await read(url);
  assert.equal(response.code, 200);
  const {headers, text} = response;
  assert.equal(headers["cache-control"], "no-store");
  assert.equal(headers["access-control-allow-origin"], undefined);
  assert.equal(headers["set-cookie"], undefined);
  const csp = headers["content-security-policy"];
  const nonce = text.match(/<style nonce="([\w-]+)">/)[1];
  assert.ok(csp.includes("style-src 'nonce-" + nonce + "'"));
  for (const item of ["default-src 'none'", "form-action 'self'", "frame-ancestors 'none'", "base-uri 'none'"]) {
    assert.ok(csp.includes(item));
  }
  for (const item of ["Active", "Permission expires", "UTC", "Runs left", "Up to 3",
    'method="post" action="pause"', "Pause daily reviews", "Turn off the automation", "private link closes"]) {
    assert.ok(text.includes(item), item);
  }
  assert.doesNotMatch(text, /Python|London|Backend|<script|<iframe|<img|127\.0\.0\.1|https?:\/\//);
  assert.equal(text.includes(dir), false);
});

test("only the exact same-origin form can pause a grant", async t => {
  const {url, origin, pause, dir, submit} = await fixture(t);
  const bad = "https://unrelated.invalid";
  for (const [request, code] of [
    [[origin + "/"], 404], [[url + "?unused=true"], 404],
    [[url, "GET", {Host:"localhost"}], 403], [[url, "GET", {origin:bad}], 403],
    [[pause], 405], [[pause, "OPTIONS"], 405], [[url, "POST", {...headers, origin}, body], 405],
    [[pause, "POST", headers, body], 403], [[pause, "POST", {...headers, origin:bad}, body], 403],
    [[pause, "POST", {...headers, origin, Host:"other.invalid"}, body], 403],
    [[pause, "POST", {...headers, origin, "Sec-Fetch-Site":"cross-site"}, body], 403],
    [[pause, "POST", {...headers, origin}, "confirm=blaah"], 403],
    [[pause, "POST", {...headers, origin, "Content-Type":"text/plain"}, body], 403],
  ]) {
    const invalid = await read(...request);
    assert.equal(invalid.code, code);
    assert.equal(invalid.headers["access-control-allow-origin"], undefined);
    assert.equal(invalid.headers["cache-control"], "no-store");
  }
  assert.equal((await run(["status", "--dir", dir])).status, "active");
  const result = await submit();
  assert.equal(result.code, 200);
  assert.match(result.text, /Paused/);
  assert.doesNotMatch(result.text, /<form|<button/);
  assert.match((await read(url)).text, /Scheduled reviews have stopped/);
  assert.equal((await run(["status", "--dir", dir])).status, "paused");
  assert.equal((await run(["next", "--dir", dir])).status, "paused");
});

test("an old link cannot pause a newer grant", async t => {
  const {authorize, submit, dir} = await fixture(t);
  await authorize("5");
  assert.equal((await submit()).code, 410);
  assert.equal((await run(["status", "--dir", dir])).status, "active");
});

test("expired control links refuse reads and writes without pausing the grant", async t => {
  const {url, submit, dir, expiresAt} = await fixture(t);
  t.mock.method(Date, "now", () => Date.parse(expiresAt));
  assert.equal((await read(url)).code, 410);
  assert.equal((await submit()).code, 410);
  assert.equal((await run(["status", "--dir", dir])).status, "active");
});

test("a previous control cannot pause a new grant with the same expiry", async t => {
  const start = Date.now();
  t.mock.method(Date, "now", () => start);
  const {grant, authorize, submit, dir} = await fixture(t);
  const next = await authorize("6");
  assert.equal(next.schedule.expiresAt, grant.schedule.expiresAt);
  assert.notEqual(next.schedule.grantId, grant.schedule.grantId);
  assert.equal((await submit()).code, 410);
  assert.equal((await run(["status", "--dir", dir])).status, "active");
});
