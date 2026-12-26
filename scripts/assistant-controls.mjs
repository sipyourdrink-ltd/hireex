#!/usr/bin/env node
// A temporary, foreground Pause button for a grant already made in this
// directory. Never install a schedule or expose the full review receipt.
import { randomBytes } from "node:crypto";
import { createServer } from "node:http";
import { once } from "node:events";
import { resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { run } from "./assistant-review.mjs";

const token = () => randomBytes(24).toString("base64url");
const utc = new Intl.DateTimeFormat("en-GB", {
  timeZone:"UTC", day:"numeric", month:"short", year:"numeric", hour:"2-digit", minute:"2-digit",
});
const labels = {
  active:"Active", paused:"Paused", expired:"Expired", exhausted:"Run limit reached",
};
const styles = `
  :root { color-scheme: light dark; --paper:#fff; --ink:#1f242b; --note:#565d65; --line:#d5d8db; --accent:#914714; }
  @media (prefers-color-scheme: dark) {
    :root { --paper:#17191c; --ink:#f4f5f6; --note:#c1c6cc; --line:#47494c; --accent:#f4be79; }
  }
  body { background:var(--paper); color:var(--ink); margin:0 auto; max-width:33rem; padding:1.5rem;
    font:100%/1.5 system-ui, sans-serif; overflow-wrap:anywhere; }
  header, div { display:flex; justify-content:space-between; align-items:baseline; flex-wrap:wrap; gap:.25rem 1rem; }
  header { border-bottom:1px solid var(--line); padding-bottom:1rem; }
  header span { font:1.625rem Georgia, serif; letter-spacing:-.04em; }
  h1 { font:clamp(2rem,7vw,3rem)/1.1 Georgia, serif; letter-spacing:-.035em; margin:2rem 0 .5rem; }
  p { margin:.5rem 0; }
  strong { color:var(--accent); }
  form { margin:1.5rem 0; }
  button { font:inherit; font-weight:650; border:1px solid transparent; border-radius:.5rem;
    cursor:pointer; background:var(--accent); color:var(--paper); padding:.875rem; width:100%; }
  button:hover { text-decoration:underline; }
  button:focus-visible { outline:3px solid var(--ink); outline-offset:4px; }
  div { padding:.7rem 0; border-bottom:1px solid var(--line); }
  dd { margin:0; font-variant-numeric:tabular-nums; }
  dt,footer,small { color:var(--note); }
  footer,small { font-size:.9rem; }
  footer { margin-top:1.5rem; }`;

function page({status, schedule}, end, nonce) {
  // Only enums, constrained counts and UTC dates enter the document. Never
  // include paths, job data, criteria, client identifiers or the access URL.
  const {remaining, limit, expiresAt} = schedule;
  if (!Object.hasOwn(labels, status) ||
      ![remaining, limit].every(n => Number.isInteger(n) && n >= 0 && n <= 30)) {
    throw new Error("Unavailable");
  }
  const paused = status === "paused";
  const action = status === "active" || status === "exhausted";
  const detail = {
    active:"Your assistant can check for jobs once per UTC day.",
    paused:"Scheduled reviews have stopped. To resume, give your assistant fresh permission.",
    expired:"Permission to run scheduled reviews has expired.",
    exhausted:"No new runs remain. You can still pause a review in progress.",
  }[status];
  return `<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Daily reviews · ${labels[status]} · Hireex</title>
<style nonce="${nonce}">${styles}</style></head>
<body><header><span>Hireex</span><small>On this computer</small></header>
<main><h1>Daily job reviews</h1>
<p role="status"><strong>${labels[status]}</strong></p><p>${detail}</p>
${action ? `<form method="post" action="pause">
  <input type="hidden" name="confirm" value="pause">
  <button type="submit" aria-describedby="effect">Pause daily reviews</button>
</form>` : ""}
<p id="effect">${action ? "Pausing stops scheduled checks and keeps any saved report." :
    "Any saved report stays available."}
A request already sent may finish. Turn off the automation in your assistant separately to stop daily reminders or runs.</p>
<dl><div><dt>${paused || status === "expired" ? "Unused runs" : "Runs left"}</dt><dd>${remaining}</dd></div>
<div><dt>Jobs per run</dt><dd>Up to ${limit}</dd></div>
<div><dt>Permission expires</dt><dd>${utc.format(new Date(expiresAt))} UTC</dd></div></dl>
</main><footer>This private link closes at ${utc.format(end)} UTC. You can always ask your assistant to pause daily reviews.</footer>
</body></html>`;
}

const confirmation = "confirm=pause";
async function confirmed(req, origin) {
  if (req.headers.origin !== origin || req.headersDistinct.origin?.length !== 1 ||
      (req.headers["sec-fetch-site"] && req.headers["sec-fetch-site"] !== "same-origin") ||
      req.headers["content-type"] !== "application/x-www-form-urlencoded" ||
      req.headers["content-length"] !== String(confirmation.length) || req.headers["transfer-encoding"]) return false;
  let body = "";
  for await (const chunk of req) body += chunk;
  return body === confirmation;
}

export async function startControls(dir) {
  const control = (command, expectedGrant) => run([command, "--dir", dir], {expectedGrant});
  const initial = await control("status");
  if (!initial.schedule?.grantId) throw new Error("No daily review permission found.");
  const route = "/" + token() + "/";
  const end = Date.now() + 10 * 60 * 1000;
  const server = createServer({maxHeaderSize:8192, headersTimeout:5000, requestTimeout:5000}, async (req, res) => {
    const nonce = token();
    function send(status, content) {
      res.writeHead(status, {
        "Content-Type":status === 200 ? "text/html; charset=utf-8" : "text/plain; charset=utf-8",
        "Cache-Control":"no-store", "Referrer-Policy":"strict-origin", "Connection":"close",
        "X-Content-Type-Options":"nosniff", "Cross-Origin-Resource-Policy":"same-origin",
        "Content-Security-Policy":`default-src 'none'; style-src 'nonce-${nonce}'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'`,
      });
      res.end(content);
    }
    try {
      if (req.headers.host !== host || req.headersDistinct.host?.length !== 1 ||
          (req.headers.origin !== undefined && req.headers.origin !== origin)) return send(403, "Forbidden");
      if (req.url !== route && req.url !== route + "pause") return send(404, "Not found");
      const pause = req.url === route + "pause";
      if (req.method !== (pause ? "POST" : "GET")) return send(405, "Method not allowed");
      if (pause && !await confirmed(req, origin)) return send(403, "Forbidden");
      const expired = "This control link has expired. Ask your assistant for a fresh link.";
      if (Date.now() >= end) return send(410, expired);
      const result = await control(pause ? "pause" : "status", initial.schedule.grantId);
      if (result.status === "replaced") return send(410, expired);
      send(200, page(result, end, nonce));
    } catch {
      send(503, "Could not confirm the review status. Refresh or ask your assistant to pause.");
    }
  });
  const listening = once(server, "listening");
  server.listen(0, "127.0.0.1");
  await listening;
  const host = "127.0.0.1:" + server.address().port;
  const origin = "http://" + host;
  function close() {
    clearTimeout(timer);
    server.close();
    server.closeAllConnections();
  }
  const timer = setTimeout(close, end - Date.now());
  return {url:origin + route, expiresAt:new Date(end).toISOString(), close};
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  try {
    if (process.argv.length !== 4 || process.argv[2] !== "--dir") throw new Error("Invalid options");
    const {url, expiresAt} = await startControls(process.argv[3]);
    process.stdout.write(JSON.stringify({status:"ready", url, expiresAt}) + "\n");
  } catch {
    process.stderr.write("Use --dir with the absolute private directory for an existing daily review grant.\n");
    process.exitCode = 1;
  }
}
