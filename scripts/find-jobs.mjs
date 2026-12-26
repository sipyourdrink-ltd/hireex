#!/usr/bin/env node
// A no-install client for the same read-only search that the browser uses.
// Pass a short, non-identifying English target through stdin, never argv.
import { identified } from "./assistant-postings.mjs";
import { stdin, stdout, stderr } from "node:process";

async function run() {
  const engine = globalThis.HireexSearch;
  if (process.argv.slice(2).join(" ") !== "--search" || stdin.isTTY) {
    stderr.write("Provide an English role, location and skills on stdin. Use --search to check five public Greenhouse boards. No application or profile is sent.\n");
    return 2;
  }
  let text = "";
  stdin.setEncoding("utf8");
  for await (const chunk of stdin) {
    text += chunk;
    if (text.length > 100000) {
      stderr.write("Send a shorter summary with only target role, location and skills.\n");
      return 2;
    }
  }
  const criteria = engine.profile(text);
  if (!engine.validProfile(criteria)) {
    stderr.write("No supported role found. Choose one of: "+engine.roleNames.join(", ")+".\n");
    return 2;
  }
  const gap = engine.locationGap(text);
  if (gap !== null) {
    stderr.write("Hireex cannot filter by \""+gap+"\" yet. Name a supported city, country or region, or leave the place out.\n");
    return 2;
  }
  const excluded = engine.refusedPlaces(text);
  if (excluded.length) {
    stderr.write("Hireex cannot exclude "+excluded.join(", ")+". Name the places you can work in instead.\n");
    return 2;
  }
  let fetcher;
  try { fetcher = identified(globalThis.fetch); }
  catch (error) { stderr.write(error.message+"\n"); return 2; }
  const result = await engine.search(criteria, {fetch:fetcher, years:engine.statedYears(text)});
  stdout.write(JSON.stringify({criteria,...result},null,2)+"\n");
  return result.sources.some(source=>source.error) ? 1 : 0;
}
process.exitCode = await run().catch(()=>{
  stderr.write("Search interrupted. Check your connection and try again.\n");
  return 1;
});
