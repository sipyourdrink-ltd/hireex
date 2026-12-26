import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";
import { JSDOM } from "jsdom";
import "../public/find/engine.js";

const {profile,search,stillOpen,validProfile,locationGap,refusedPlaces,statedYears,fitsLocation} = globalThis.HireexSearch;
const candidate = profile("Casey Example, backend engineer in London, UK. Python AWS Kubernetes. Remote UK or London.");
const row = (id,title,location,extra={})=>({
  id, title, location:{name:location}, absolute_url:"https://job-boards.greenhouse.io/monzo/jobs/"+id,
  first_published:"2026-01-01T00:00:00Z", ...extra
});
function transport(jobs,requests) {
  return async (url,options)=>{
    requests.push([url,options]);
    if(url.includes("/monzo/jobs/")) return Response.json({content:"Python and Kubernetes",...jobs.find(job=>url.endsWith("/"+job.id))});
    if(url.includes("/monzo/")) return Response.json({jobs});
    if(url.includes("/stripe/")) return new Response(null,{status:503});
    return Response.json({jobs:[]});
  };
}

test("only closed-vocabulary criteria survive extraction, including JSON Resume",()=>{
  assert.equal(validProfile(candidate),true);
  assert.ok(!JSON.stringify(candidate).includes("Casey"));
  assert.deepEqual(profile(JSON.stringify({basics:{label:"Product Designer",location:{city:"New York", countryCode:"US"}}})).roles,["Product designer"]);
  assert.equal(validProfile({...candidate,skills:["private"]}),false);
  assert.equal(validProfile(profile("unknown veterinarian")),false);
});

test("an employer that asked to be left out is neither requested nor shown",async()=>{
  const source=readFileSync(new URL("../public/find/engine.js",import.meta.url),"utf8");
  const listed=source.replace("const removed = [];",'const removed = ["monzo"];');
  assert.notEqual(listed,source);
  const context=vm.createContext({URL,Response,AbortController,AbortSignal,DOMException,TextDecoder,crypto,setTimeout,clearTimeout,Intl});
  vm.runInContext(listed,context);
  const calls=[];
  const run=await context.HireexSearch.search(
    context.HireexSearch.profile("Backend engineer, London"),
    {fetch:transport([row(11,"Backend Engineer","London")],calls)});
  assert.ok(calls.length>0);
  assert.ok(!calls.some(([url])=>url.includes("monzo")));
  assert.equal(run.jobs.length,0);
  assert.equal(context.HireexSearch.boards.monzo,undefined);
});

test("no recognized role means no network",async()=>{
  const calls=[];
  await assert.rejects(search(profile("Private name only"),{fetch:transport([],calls)}));
  assert.equal(calls.length,0);
});

test("keeps only current relevant jobs, explains evidence, reports partial failures, sends no CV",async()=>{
  const calls=[];
  const jobs=[
    row(11,"Backend Engineer","London"),row(11,"Backend Engineer","London"),
    row(12,"Product Designer","London"), row(13,"Backend Engineer","Toronto"),
    row(14,"Backend Engineer","London",{absolute_url:"javascript:alert(1)"}),
    row(15,"Backend Engineer","London",{application_deadline:"2020-01-01T00:00:00Z"}),
    row(16,"Backend Engineer","London",{first_published:"2099-01-01T00:00:00Z"}),
    row(17,"Backend Engineer","London",{absolute_url:"https://job-boards.greenhouse.io.evil.example/monzo/jobs/17"})
  ];
  const run=await search(candidate,{fetch:transport(jobs,calls)});
  assert.deepEqual(run.jobs.map(job=>job.title),["Backend Engineer"]);
  assert.match(run.jobs[0].reasons.join(" "),/Python/);
  assert.equal(run.sources.filter(source=>source.error).length,1);
  assert.equal(calls.length,6);
  for(const [url,options] of calls){
    assert.match(url,/^https:\/\/boards-api\.greenhouse\.io\/v1\/boards\/[a-z]+\/jobs(\/\d+)?$/);
    assert.equal(options.credentials,"omit");
    assert.equal(options.redirect,"error");
    assert.equal(options.body,undefined);
  }
  const next=await search(candidate,{fetch:transport([],[])});
  assert.deepEqual(next.jobs,[]);
  assert.notEqual(run.runId,next.runId);
});

test("an unavailable board or removed opening is never a zero-result success",async()=>{
  let run=await search(candidate,{fetch:async()=>Response.json({unexpected:true})});
  assert.equal(run.sources.filter(source=>source.error).length,5);
  assert.deepEqual(run.jobs,[]);
  const fake=transport([row(11,"Backend Engineer","London")],[]);
  run=await search(candidate,{fetch:(url,o)=>url.endsWith("/11")?new Response(null,{status:404}):fake(url,o)});
  assert.deepEqual(run.jobs,[]);
});

test("rate limits stop requests across the whole provider", async()=>{
  const calls=[];
  const run=await search(candidate,{fetch:async url=>{
    calls.push(url);
    if(calls.length===1) return Response.json({jobs:[row(11,"Backend Engineer","London")]});
    return new Response(null,{status:429});
  }});
  assert.equal(calls.length,2);
  assert.match(run.sources[1].error,/limiting/);
  assert.deepEqual(run.jobs,[]);
});

test("a delayed refusal starts a full pause and blocked attempts do not extend it", async t=>{
  let now = Date.parse("2026-02-01T00:00:00Z");
  t.mock.method(Date, "now", () => now);
  const calls = [];
  const fetch = async url=>{
    calls.push(url);
    if (calls.length === 1) {
      now += 8000;
      return new Response(null,{status:429});
    }
    return Response.json({id:11,content:"Build web services."});
  };
  await search(candidate,{fetch});
  now += 599999;
  await search(candidate,{fetch});
  assert.equal(await stillOpen("monzo-11",{fetch}),"unknown");
  assert.equal(calls.length,1);
  const independent = [];
  await search(candidate,{fetch:transport([],independent)});
  assert.equal(independent.length,5);
  now++;
  assert.equal(await stillOpen("monzo-11",{fetch}),"open");
  assert.equal(calls.length,2);
});

test("a saved job refusal stops an active search before its next list or detail", async()=>{
  for (const [status, stopAt] of [[401,1],[403,5],[429,6]]) {
    const calls = [];
    const {promise,resolve} = Promise.withResolvers();
    const list = transport([row(11,"Backend Engineer","London"),row(12,"Backend Engineer","London")],[]);
    const fetch = async (url, options)=>{
      calls.push(url);
      if (url.endsWith("/99")) return new Response(null,{status});
      if (calls.length === stopAt) {
        resolve();
        await resume.promise;
      }
      return list(url,options);
    };
    const resume = Promise.withResolvers();
    const running = search(candidate,{fetch});
    await promise;
    assert.equal(await stillOpen("monzo-99",{fetch}),"unknown");
    resume.resolve();
    const result = await running;
    assert.equal(calls.length,stopAt+1);
    assert.ok(result.sources.some(source=>source.error));
  }
});

test("remote only is a requirement, and channel sales is not account executive", async()=>{
  const p = profile("Account executive in New York, US. Remote only. B2B enterprise sales.");
  const rows = [
    row(31,"Channel Sales Executive, AWS","Remote US"),
    row(32,"Account Executive","New York"),
    row(33,"Account Executive","Remote US"),
    row(34,"Account Executive","Remote UK"),
  ];
  const run = await search(p,{fetch:transport(rows,[])});
  assert.deepEqual(run.jobs.map(job=>job.id),["monzo-33"]);
  assert.equal(validProfile(profile("Product designer, New York or remote US")),true);
});

test("country codes from English JSON Resume exports keep the right geography",()=>{
  assert.deepEqual(profile("Backend engineer, GB").places,["UK"]);
  assert.deepEqual(profile("Product designer, United States").places,["US"]);
  assert.deepEqual(profile("Customer support, contact us").places,[]);
});

test("recruiting operations is not a recruiter and experience is evidence, not a verdict", async()=>{
  const rows = [row(41,"Recruiting Biz Ops - Business Analyst","London"),row(42,"Recruiter","London")];
  const fake = transport(rows,[]);
  const run = await search(profile("Recruiter, London"),{fetch:(url,o)=>url.endsWith("/42") ?
    Response.json({...rows[1],content:"8+ years of experience preferred"}) : fake(url,o)});
  assert.deepEqual(run.jobs.map(job=>job.id),["monzo-42"]);
  assert.match(run.jobs[0].check,/Posting mentions 8\+ years/);
});

test("additional titles stay separate and never trigger extra detail requests",async()=>{
  const calls=[];
  const rows=Array.from({length:9},(_,i)=>row(11+i,"Backend Engineer","London"));
  const run=await search(candidate,{fetch:transport(rows,calls)});
  assert.equal(run.jobs.length,5);
  assert.equal(run.other.length,4);
  assert.equal(new Set([...run.jobs,...run.other].map(job=>job.id)).size,9);
  assert.ok(run.other.every(job=>!job.reasons && !job.score));
  assert.equal(calls.length,11);
});

test("city matches survive both the six detail checks and skill scoring when remote is optional",async()=>{
  const calls=[];
  const p=profile("Account executive in New York, US. Hybrid in NYC or remote. B2B SaaS CRM Salesforce.");
  const rows=[
    ...Array.from({length:7},(_,i)=>row(10+i,"Account Executive, territory "+i,"United States (Remote)",
      {first_published:new Date(Date.now()-86400000).toISOString(),content:"B2B SaaS CRM Salesforce"})),
    row(20,"Account Executive, Commercial","New York, NY"),
    row(21,"Account Executive, Mid-Market","Chicago, NYC, San Francisco"),
  ];
  const run=await search(p,{fetch:transport(rows,calls)});
  assert.deepEqual(run.jobs.slice(0,2).map(job=>job.id),["monzo-20","monzo-21"]);
  assert.equal(run.jobs.length,5);
  assert.match(run.jobs[2].reasons.join(" "),/Salesforce/);
  assert.equal(calls.length,11);
});

test("postings through day 90 beat older or undated matches before and after detail scoring",async t=>{
  const now=Date.parse("2026-12-26T12:00:00Z");
  t.mock.method(Date,"now",()=>now);
  const daysAgo=days=>new Date(now-days*86400000).toISOString();
  const calls=[];
  const rows=[
    ...[91,100,200,300,379,null].map((age,i)=>row(10+i,"Backend Engineer, team "+i,"London (remote)",{
      first_published:age===null?null:daysAgo(age),updated_at:daysAgo(1),
    })),
    row(20,"Backend Engineer, API","London",{first_published:daysAgo(90),content:"Build web services."}),
    row(21,"Backend Engineer, Data","London",{first_published:daysAgo(89),content:"Build web services."}),
  ];
  const run=await search(candidate,{fetch:transport(rows,calls)});
  assert.deepEqual(run.jobs.map(job=>job.id),["monzo-21","monzo-20","monzo-10","monzo-11","monzo-12"]);
  assert.deepEqual(run.other.map(job=>job.id),["monzo-13","monzo-14","monzo-15"]);
  assert.equal(calls.length,11);
});

test("remote-only and country-wide searches still prioritize stronger remote matches",async()=>{
  const rows=[
    row(10,"Backend Engineer","London, UK (remote)",{content:"Build web services."}),
    row(11,"Backend Engineer","Remote UK"),
    row(12,"Backend Engineer","London, UK"),
  ];
  for (const text of ["Remote only, London UK","Remote UK"]) {
    const p=profile("Backend engineer, Python. "+text);
    const run=await search(p,{fetch:transport(rows,[])});
    assert.deepEqual(run.jobs.map(job=>job.id),p.remoteOnly ?
      ["monzo-11","monzo-10"] : ["monzo-11","monzo-10","monzo-12"]);
  }
});

test("one opening per title, employer and location comes first, with repeated postings still available",async()=>{
  const calls=[];
  const rows=[
    ...Array.from({length:7},(_,i)=>row(10+i,"Backend Engineer","London")),
    row(20,"Backend Engineer, Payments","London"),
    row(21,"Backend Engineer, Data","London"),
    row(22,"Backend Engineer","Remote UK"),
    row(23,"Backend Engineer, Infrastructure","Remote UK"),
  ];
  const run=await search(candidate,{fetch:transport(rows,calls)});
  assert.deepEqual(run.jobs.map(job=>job.id),["monzo-10","monzo-20","monzo-21","monzo-22","monzo-23"]);
  assert.deepEqual(run.other.map(job=>job.id),rows.slice(1,7).map(job=>"monzo-"+job.id));
  assert.equal(calls.length,11);
});

test("the same title and location at a different employer is a distinct opportunity",async()=>{
  const calls=[];
  const rows=Array.from({length:7},(_,i)=>row(10+i,"Backend Engineer","London"));
  const fake=transport(rows,calls);
  const job=row(30,"Backend Engineer","London",{
    absolute_url:"https://job-boards.greenhouse.io/figma/jobs/30",
  });
  const run=await search(candidate,{fetch:async(url,options)=>{
    if(!url.includes("/figma/")) return fake(url,options);
    calls.push([url,options]);
    return Response.json(url.endsWith("/30")?{...job,content:"Build web services."}:{jobs:[job]});
  }});
  assert.deepEqual(run.jobs.slice(0,2).map(job=>job.id),["monzo-10","figma-30"]);
  assert.equal(calls.length,11);
});

// Defects reproduced on 0.7 with real location strings from the five boards.
const recent = days => new Date(Date.now() - days * 86400000).toISOString();
const post = (id, title, location, content = "Build web services.") =>
  row(id, title, location, {first_published: recent(5), content});
const find = async (text, rows) => (await search(profile(text), {fetch: transport(rows, [])})).jobs;

function finder(t, engine, saved = []) {
  const file = name => readFileSync(new URL("../public/find/" + name, import.meta.url), "utf8");
  const {window} = new JSDOM(file("index.html"), {url: "https://example.test/find/", runScripts: "outside-only"});
  t.after(() => window.close());
  window.scrollTo = () => {};
  window.HTMLElement.prototype.scrollIntoView = () => {};
  window.HireexSearch = {...globalThis.HireexSearch, ...engine};
  window.localStorage.setItem("hireex.find.saved.v1", JSON.stringify(saved));
  window.eval(file("find.js"));
  const byId = id => window.document.getElementById(id);
  const enter = text => {
    byId("profile").value = text;
    byId("profile").dispatchEvent(new window.Event("input"));
  };
  return {byId, enter};
}

test("unknown locations stop the browser search until the target is edited", async t => {
  let calls = 0;
  const {byId, enter} = finder(t, {search: async () => { calls++; }});
  for (const city of ["Springfield", "springfield"]) {
    enter("Backend engineer, " + city + " only");
    assert.ok(byId("places").textContent.includes(city));
    await byId("search").onclick();
    await byId("search").onclick();
    assert.equal(calls, 0);
    assert.match(byId("inputError").textContent, /city|country/);
  }
});

test("saved checks cover each eligible job before repeating and keep the actual check time", async t => {
  const saved = Array.from({length: 12}, (_, index) => ({
    id: "monzo-" + (index + 1), company: "Monzo", title: "Backend Engineer", location: "London",
    url: "https://job-boards.greenhouse.io/monzo/jobs/" + (index + 1), savedAt: recent(1),
  }));
  const calls = [];
  const {byId} = finder(t, {stillOpen: async id => {
    calls.push(id);
    return id === "monzo-1" ? "closed" : id === "monzo-2" ? "unknown" : "open";
  }}, saved);
  byId("savedNav").click();
  await byId("recheck").onclick();
  assert.deepEqual(calls, saved.slice(0, 10).map(job => job.id));
  await byId("recheck").onclick();
  assert.deepEqual(calls, saved.map(job => job.id));
  const status = byId("jobs").querySelector(".fact").textContent;
  assert.match(status, /Still listed.*\d/);
  byId("searchNav").click();
  byId("savedNav").click();
  assert.equal(byId("jobs").querySelector(".fact").textContent, status);
  assert.equal(calls.length, 12);
  await byId("recheck").onclick();
  assert.deepEqual(calls.slice(12), saved.slice(1, 11).map(job => job.id));
  for (const button of byId("jobs").querySelectorAll("button")) button.click();
  assert.equal(byId("recheck").hidden, true);
  byId("feedback").querySelector("button").click();
  assert.equal(byId("recheck").hidden, false);
});

test("a recognized city or country outside the old list stays a constraint", async () => {
  const rows = [post(1, "Backend Engineer", "Tokyo"), post(2, "Backend Engineer", "New York, NY"),
    post(3, "Backend Engineer", "Warsaw, Poland")];
  const jobs = await find("Backend engineer in Warsaw, Python. Warsaw only.", rows);
  assert.deepEqual(jobs.map(job => job.id), ["monzo-3"]);
  assert.deepEqual(await find("Backend engineer, Haifa, Israel", [post(1, "Backend Engineer", "Tel Aviv, Israel")]), []);
});

test("a stated place that is not recognized is reported, never widened in silence", () => {
  assert.equal(locationGap("Backend engineer, Boise"), "Boise");
  assert.equal(locationGap("Product designer, Reykjavík, Figma"), "Reykjavík");
  assert.deepEqual(profile("Product designer, Reykjavík, Figma").skills, ["Figma"]);
  for (const text of ["Backend engineer, London, Python", "Backend engineer, Austin", "Product designer, Figma",
    "Backend engineer, Fintech", "Backend engineer, Machine Learning", "Backend engineer, Hybrid",
    "Jane Doe, Backend engineer, Go", "Backend engineer, Jane Doe", "Formerly a backend engineer, Boise"]) {
    assert.equal(locationGap(text), null, text);
  }
  assert.equal(locationGap("Backend engineer based in Springfield. Python."), "Springfield");
  assert.equal(locationGap("Backend engineer, Zakopane only"), "Zakopane");
  assert.equal(locationGap("Product designer in Little Rock"), "Little Rock");
  for (const text of ["Backend engineer, London", "Backend engineer. Remote only.", "Backend engineer, Python",
    "Product designer with experience in Figma", "Backend engineer in Python", "Backend engineer in Fintech",
    "Backend engineer. Experience in Machine Learning", "Backend engineer, interested in Climate",
    "Product manager, 5 years in Robotics"]) {
    assert.equal(locationGap(text), null, text);
  }
  assert.equal(locationGap("Backend engineer. Location: Ramallah"), "Ramallah");
  assert.equal(locationGap(["Backend engineer", "Location: Ramallah, PS", "Payment services. ".repeat(20)].join("\n")), "Ramallah");
  assert.equal(locationGap("Previously based in Springfield. Backend engineer."), null);
});

test("a place written in another alphabet is reported too", () => {
  assert.equal(locationGap("Backend engineer, Москва"), "Москва");
  assert.equal(locationGap("Backend engineer. Нижний Новгород"), "Нижний Новгород");
  assert.equal(locationGap("Backend engineer בתל אביב"), "בתל אביב");
  assert.equal(locationGap("Backend engineer 東京"), "東京");
  assert.equal(locationGap("Backend engineer in दिल्ली"), "दिल्ली");
  // Nothing to report: the place is known, or no job title was read at all.
  assert.equal(locationGap("Иван. Backend engineer in London"), null);
  assert.equal(locationGap("מהנדס תוכנה בתל אביב"), null);
  assert.equal(locationGap("Backend engineer, 5 µs latency, Zürich"), null);
});

test("explicit location constraints work in lowercase without treating work preferences as places", () => {
  for (const phrase of ["springfield only", "only in springfield", "based in springfield", "location: springfield",
    "relocating to springfield", "in springfield"]) {
    assert.equal(locationGap("Backend engineer, " + phrase), "springfield", phrase);
  }
  assert.equal(locationGap("Backend engineer, little rock only"), "little rock");
  assert.equal(locationGap("Backend engineer, London or remote, springfield only"), "springfield");
  assert.equal(locationGap("Backend engineer springfield only"), "springfield");
  assert.equal(locationGap("Backend engineer Springfield only"), "Springfield");
  assert.equal(locationGap("Backend engineer in springfield only"), "springfield");
  assert.equal(locationGap("Backend engineer based in springfield with Python"), "springfield");
  assert.equal(locationGap("Backend engineer, remote or springfield only"), "springfield");
  for (const phrase of ["remote only", "hybrid only", "full time only", "python only", "in fintech", "in london"]) {
    assert.equal(locationGap("Backend engineer, " + phrase), null, phrase);
  }
});

// Defects an independent review found before 0.8, with the strings it used.
const fits = (text, location) => fitsLocation(profile(text), location);

test("only affirmative remote options qualify both before and after the posting is read", async () => {
  const london = "Backend engineer, remote only, London";
  const negative = ["London (not remote)", "London (no remote work)", "London (non-remote)",
    "London (remote work is not available)", "London (no WFH)", "London (not remote); Remote - US"];
  const rows = negative.map((place, index) => post(index + 1, "Backend Engineer", place));
  const calls = [];
  const result = await search(profile(london), {fetch: transport(rows, calls)});
  assert.deepEqual(result.jobs, []);
  assert.equal(calls.length, Object.keys(globalThis.HireexSearch.boards).length);
  assert.equal(fits(london, "London (remote)"), true);
  assert.equal(fits(london, "London (not remote); Remote - UK"), true);
  assert.equal(fits("Backend engineer, remote only, US", "London (not remote); Remote - US"), true);
  const [local] = await find("Backend engineer, London or remote", [rows[0]]);
  assert.doesNotMatch(local.reasons.join(" "), /Remote option listed/);
  const [conflict] = await find("Backend engineer, London or remote", [
    post(9, "Backend Engineer", "London (not remote)", "This role will be based remotely in the EMEA region."),
  ]);
  assert.doesNotMatch(conflict.reasons.join(" "), /Remote option listed/);
  const list = post(10, "Backend Engineer", "London (remote)");
  const detail = post(10, "Backend Engineer", "London (no remote work)");
  const changed = await search(profile(london), {fetch: async (url, options) =>
    url.endsWith("/monzo/jobs/10") ? Response.json(detail) : transport([list], [])(url, options)});
  assert.deepEqual(changed.jobs, []);
});

test("a remote listing for one country or with an exclusion is not worldwide", async () => {
  const london = "Backend engineer in London, remote", us = "Backend engineer in the US, remote only";
  for (const place of ["Anywhere in the US", "Global - US only", "Remote - Europe (excluding UK)", "Remote, CA", "Remote - TX",
    "Remote (US or Canada)", "United States or Canada (Remote)"]) assert.equal(fits(london, place), false, place);
  for (const place of ["Remote", "Remote, Global", "Home based - Worldwide", "Remote, outside the US", "Remote - Non-US", "US-Remote; UK"]) {
    assert.equal(fits(london, place), true, place);
  }
  for (const place of ["Remote, outside the US", "Remote - Non-US", "Remote, except the US"]) assert.equal(fits(us, place), false, place);
  for (const place of ["Anywhere in the US", "Global - US only", "Remote, CA", "Remote (US or Canada)", "United States or Canada (Remote)"]) {
    assert.equal(fits(us, place), true, place);
  }
  assert.equal(fits("Backend engineer in Toronto", "Remote (US or Canada)"), false);
  assert.equal(fits("Backend engineer, remote in Ireland", "Remote - Europe (excluding UK)"), true);
  assert.equal(fits("Backend engineer, Berlin or remote", "Paris or remote in France"), false);
  const [job] = await find(us, [post(1, "Backend Engineer", "Anywhere in the US")]);
  assert.match(job.reasons.join(" "), /Remote option listed for US/);
});

test("London in Ontario and Austin the name are told apart from the cities", () => {
  assert.equal(fits("Backend engineer, London", "London, ON"), false);
  assert.equal(fits("Backend engineer, London", "London, on site"), true);
  for (const text of ["Backend engineer based in Austin", "Backend engineer, Austin", "Location: Austin\nBackend engineer", "Austin backend engineer"]) {
    assert.deepEqual(profile(text).places, ["Austin"], text);
    for (const place of ["US - Austin, TX", "Hybrid - Austin", "SF, NYC, Austin", "New York, Austin"]) assert.equal(fits(text, place), true, place);
  }
  assert.deepEqual(profile("Austin Example\nBackend engineer\nBerlin").places, ["Berlin"]);
});

test("refusals and job history never set a location or remote work", () => {
  for (const text of ["Backend engineer. I don't want remote. London", "Backend engineer. Not looking for remote. London"]) {
    assert.deepEqual([profile(text).remote, profile(text).places], [false, ["London"]], text);
  }
  assert.deepEqual(profile("Backend engineer based in Berlin. Not willing to relocate to London.").places, ["Berlin"]);
  assert.deepEqual(profile("Backend engineer. Not willing to relocate from London.").places, ["London"]);
  assert.equal(profile("Backend engineer. I cannot relocate, so remote only.").remoteOnly, true);
  assert.deepEqual(profile("Backend engineer, US citizen living in Berlin").places, ["Berlin"]);
  const cv = profile(["Jordan Example", "Backend Engineer", "Python and Go", "Payments", "Acme, London (2019-2022)",
    "Backend Engineer, Sample Shop, Dublin, 2021 - Present", "Built services for card payments. ".repeat(14)].join("\n"));
  assert.deepEqual([cv.roles, cv.places], [["Backend engineer"], []]);
});

test("a refused place never becomes the target", () => {
  const places = text => profile("Backend engineer. "+text).places.toSorted().join();
  for (const text of ["No US-only roles.", "No U.S.-only roles.", "Not US only.", "No US-based roles.", "No roles in the US.", "Exclude US jobs.",
    "Avoid London.", "Not interested in US roles.", "I don't want to work in Germany.", "Anywhere except the US.", "Remote, but not in the US.",
    "No US-only or Canada-only roles.", "No US, UK or Canada roles.", "Excluding US, UK, Canada.", "No longer based in London."]) {
    assert.equal(places("Based in Warsaw, Poland. "+text), "Poland,Warsaw", text);
  }
  for (const [text, expected] of [["Not only London jobs.", "London"], ["No relocation, London only.", "London"], ["No visa needed in the UK.", "UK"],
    ["No US-only roles, London or Berlin.", "Berlin,London"], ["Not the US, Berlin only.", "Berlin"], ["Nothing outside London.", "London"],
    ["No jobs outside the UK.", "UK"], ["Outside London, UK.", "UK"], ["If not London, then Berlin.", "Berlin,London"],
    ["Not based in London but open to London.", "London"], ["Relocation: No\nLondon", "London"], ["No remote. Berlin.", "Berlin"]]) {
    assert.equal(places(text), expected, text);
  }
});

test("a refused job or skill is not searched for", () => {
  const read = text => { const p = profile(text); return [p.roles.join(), p.skills.join()]; };
  assert.deepEqual(read("Backend engineer, London. No frontend or data engineer roles."), ["Backend engineer", ""]);
  assert.deepEqual(read("Product designer, London. Not a product manager."), ["Product designer", ""]);
  assert.deepEqual(read("Backend engineer, London. Python, Kafka, no Java or Go."), ["Backend engineer", "Python,Kafka"]);
  assert.deepEqual(read("Backend engineer, London. Not only Python, also Go."), ["Backend engineer", "Python,Go"]);
  assert.deepEqual(read("Backend engineer, London. Other than Python, I use Java."), ["Backend engineer", "Python,Java"]);
});

test("the page can say which refused place the search does not filter", () => {
  assert.deepEqual(refusedPlaces("Backend engineer, remote. No US-only roles."), ["US"]);
  assert.deepEqual(refusedPlaces("Backend engineer, remote in Europe, not the UK."), ["UK"]);
  assert.deepEqual(refusedPlaces("Backend engineer in Warsaw, Poland. No US-only roles."), []);
  assert.deepEqual(refusedPlaces("Backend engineer in London"), []);
});

test("a large file with long blank runs is read without freezing the page", () => {
  const started = Date.now();
  for (const text of ["Backend engineer" + "\n".repeat(100000) + "London", "Backend engineer 5" + " ".repeat(100000) + "x",
    "Backend engineer in " + " ".repeat(100000) + "x"]) { profile(text); locationGap(text); statedYears(text); }
  assert.ok(Date.now() - started < 2000);
});

test("a city with a remote option accepts remote work in that city's country or region", async () => {
  const rows = [
    post(1, "Product Designer", "Remote - US"), post(2, "Product Designer", "US-Remote; US-Chicago; CA-Toronto"),
    post(3, "Product Designer", "Canada (Remote)"), post(4, "Product Designer", "Home based - EMEA"),
    post(5, "Product Designer", "Home Based - Americas"), post(6, "Product Designer", "SF, SEA, Remote"),
  ];
  const us = await find("Product designer, New York or remote", rows);
  assert.deepEqual(new Set(us.map(job => job.id)), new Set(["monzo-1", "monzo-2", "monzo-5", "monzo-6"]));
  const uk = await find("Product designer, London or remote", rows);
  assert.deepEqual(uk.map(job => job.id), ["monzo-4"]);
  assert.match(uk[0].reasons.join(" "), /Remote option listed for EMEA/);
  const canada = await find("Product designer, remote only, Canada", rows);
  assert.deepEqual(new Set(canada.map(job => job.id)), new Set(["monzo-3", "monzo-5"]));
});

test("remote work listed for another country is not a remote option for this person", async () => {
  const [job] = await find("Backend engineer, London or remote", [post(1, "Backend Engineer", "Remote in Ireland; London")]);
  assert.doesNotMatch(job.reasons.join(" "), /Remote option/);
  assert.match(job.check, /work remotely/);
  assert.deepEqual(await find("Backend engineer, remote only, London", [post(1, "Backend Engineer", "Remote in Ireland; London")]), []);
});

test("the same city name in another country does not match", async () => {
  assert.deepEqual(await find("Backend engineer, London", [post(1, "Backend Engineer", "London, Ontario, Canada")]), []);
});

test("office abbreviations used by employers are understood", async () => {
  for (const location of ["SF, SEA, NYC, CHI", "US-NYC", "NYC-Privy", "New-York, Seattle", "SEA, SF, NY, Toronto"]) {
    const jobs = await find("Account executive, New York", [post(1, "Account Executive", location)]);
    assert.equal(jobs.length, 1, location);
  }
});

test("a listing that names only the country says so and ranks below a city match", async () => {
  const jobs = await find("Account executive, New York", [
    post(1, "Account Executive, Startups", "US"), post(2, "Account Executive", "New York, NY"),
    post(3, "Account Executive", "Chicago, US")]);
  assert.deepEqual(jobs.map(job => job.id), ["monzo-2", "monzo-1"]);
  assert.match(jobs[1].check, /names only the country/);
});

test("everyday words are not skills, and an employer's name is not evidence of its tool", async () => {
  assert.deepEqual(profile("Account executive, London. Go-to-market plans. I excel at negotiation and react quickly.").skills, ["Negotiation"]);
  assert.deepEqual(profile("Backend engineer. Python, Go, React and Excel").skills, ["Python", "Go", "React", "Excel"]);
  assert.deepEqual(profile("backend engineer, react, excel, golang").skills, ["Golang", "React", "Excel"]);
  const figma = {...post(9, "Product Designer", "New York, NY", "Figma is growing. Join Figma."),
    absolute_url: "https://job-boards.greenhouse.io/figma/jobs/9"};
  const fetcher = async url => Response.json(url.endsWith("/figma/jobs/9") ? figma :
    {jobs: url.includes("/figma/") ? [figma] : []});
  const p = profile("Product designer, New York, Figma");
  assert.doesNotMatch((await search(p, {fetch: fetcher})).jobs[0].reasons.join(" "), /Figma/);
  figma.content = "You are proficient in Figma.";
  assert.match((await search(p, {fetch: fetcher})).jobs[0].reasons.join(" "), /Figma/);
});

test("experience requirements are surfaced in the wording employers use", async () => {
  for (const [content, expected] of [
    ["At least 8 years of experience required.", /at least 8 years/i],
    ["You have 7-10 years building services.", /7-10 years/],
    ["A company with 10+ years of history. Minimum 3+ years required.", /Minimum 3\+ years/],
    ["Five years of experience in design.", /Five years/],
    ["5&amp;nbsp;years of experience", /5 years/],
    ["You have 1.5+ years of support work. At least 2 years of experience in SQL.", /At least 2 years/],
  ]) {
    const [job] = await find("Backend engineer, London", [post(1, "Backend Engineer", "London", content)]);
    assert.match(job.check, expected);
  }
  const [job] = await find("Backend engineer, London", [post(1, "Backend Engineer", "London", "We grew 10x in the last 5 years. Founded 12 years ago.")]);
  assert.doesNotMatch(job.check, /years/);
});

test("past jobs in a CV do not become the target", () => {
  const cv = profile("Backend engineer. Based in London. Previously a product manager at a startup in Berlin.");
  assert.deepEqual([cv.roles, cv.places], [["Backend engineer"], ["London"]]);
  const long = profile(["Jordan Example", "Senior Backend Engineer", "Warsaw, Poland. Open to remote work.", "",
    "Experience", "Backend Engineer, Example Pay, Warsaw, 2021 - present",
    "Worked with product managers, data analysts and customer support to ship payments.",
    "Mentored a remote team in Berlin and Paris. Reported to the engineering manager.",
    "Software Engineer, Sample Shop, Dublin, 2017 - 2021", "Education: University of London, 2013 - 2017",
    "Skills: Python, Go, PostgreSQL, Kubernetes, AWS. Built services that handle card payments, refunds and ledgers."].join("\n"));
  assert.deepEqual(long.roles, ["Backend engineer"]);
  assert.deepEqual(long.places, ["Warsaw", "Poland"]);
  assert.equal(long.remote, true);
  assert.equal(long.remoteOnly, false);
});

test("remote wording follows what the person wrote", () => {
  assert.equal(profile("Backend engineer in Warsaw or remotely from Poland").remote, true);
  assert.equal(profile("Backend engineer, London, no remote").remote, false);
  assert.equal(profile("Backend engineer, London. Managed a remote team.").remote, false);
});

test("staff roles stay available and are labelled, director titles need a matching target", async () => {
  const staff = await find("Staff backend engineer, 12 years, London", [post(1, "Staff Backend Engineer", "London")]);
  assert.equal(staff.length, 1);
  assert.match(staff[0].check, /staff or principal/i);
  const mixed = await find("Backend engineer, London", [post(1, "Principal Backend Engineer", "London"), post(2, "Backend Engineer", "London")]);
  assert.deepEqual(mixed.map(job => job.id), ["monzo-2", "monzo-1"]);
  assert.deepEqual(await find("Product manager, London", [post(1, "Director, Product Management", "London")]), []);
});

test("operations, people, legal, administration and entry-level sales titles are recognized", async () => {
  for (const [text, title] of [
    ["Project manager, London", "Junior Project Manager"], ["HR generalist, London", "HR Generalist"],
    ["Legal counsel, London", "Legal Counsel - Commercial"], ["Office administrator, London", "Office Administrator"],
    ["Sales development representative, London", "Graduate Sales Development Representative (UK)"],
    ["Engineering manager, London", "Engineering Manager, Commercial Systems"],
    ["Solutions architect, London", "Cloud Solutions Architect - Alliances"],
    ["Marketing specialist, London", "Marketing Manager"], ["Compliance officer, London", "Compliance Manager"],
  ]) assert.equal((await find(text, [post(1, title, "London")])).length, 1, title);
});

test("saved criteria from 0.7 stay valid", () => {
  assert.equal(validProfile({remoteOnly: false, remote: true, roles: ["Product designer"], skills: ["Figma", "Go"], places: ["New York", "US"]}), true);
});

test("customer support and technical support stay separate", async () => {
  const rows = [post(1, "Cloud Support Engineer", "London"), post(2, "Customer Support Specialist, Clerky", "London"),
    post(3, "Customer Support Engineer", "London")];
  assert.deepEqual((await find("Customer support, London", rows)).map(job => job.id), ["monzo-2"]);
  assert.deepEqual(new Set((await find("Technical support, London", rows)).map(job => job.id)), new Set(["monzo-1", "monzo-3"]));
});

test("only years the person states are read, never past dates or ages", () => {
  for (const [text, expected] of [
    ["Product designer, New York. 5 years designing.", 5], ["Backend engineer, 12+ years, London", 12],
    ["Account executive with three years of experience", 3], ["Backend engineer, London", null],
    ["Backend engineer, London, 30 years old", null], ["Previously 9 years in Berlin. Backend engineer.", null],
    ["Backend engineer, Acme, 2015 - 2021", null], ["Backend engineer, 1.5 years", 1], ["Backend engineer, 2,5 years", 2],
    ["Backend engineer. Our company is 20 years strong. I have 3 years of experience.", 3],
  ]) assert.equal(statedYears(text), expected, text);
});

test("a second sentence about moving does not push experience out of the CV header", () => {
  const cv = line => ["Backend engineer", "Warsaw, Poland", "Remote from Poland. No relocation.",
    line, "Skills: " + "Python, SQL, ".repeat(30)].join("\n");
  assert.equal(statedYears(cv("5 years building backend services in Python.")), 5);
  assert.equal(statedYears(cv("Previously 7 years in Milan.")), null);
  assert.equal(statedYears(cv("I do not have 8 years in sales.")), null);
  assert.equal(statedYears(cv("2020–present: 6 years at Acme.")), null);
  assert.equal(statedYears(cv("Skills") + "\n9 years at Acme."), null);
  assert.equal(statedYears(cv("Skills") + "\nLooking for a role using my 3 years in design."), 3);
  assert.equal(statedYears("We have 20+ years in the industry. I have 3 years of experience."), 3);
  assert.equal(statedYears("Minimum 8 years required. I have 3 years of experience."), 3);
});

test("a posting that asks for three more years than stated moves down and stays visible", async () => {
  const rows = [post(1, "Product Designer", "London", "You have 8+ years of experience."),
    post(2, "Product Designer, Growth", "London", "You have 3+ years of experience.")];
  rows[0].first_published = recent(1);
  rows[1].first_published = recent(20);
  const p = profile("Product designer, London");
  const run = years => search(p, {fetch: transport(rows, []), years});
  assert.deepEqual((await run(null)).jobs.map(job => job.id), ["monzo-1", "monzo-2"]);
  const {jobs} = await run(5);
  assert.deepEqual(jobs.map(job => job.id), ["monzo-2", "monzo-1"]);
  assert.match(jobs[1].check, /^Posting mentions 8\+ years\. Your text says 5 years\. /);
  assert.doesNotMatch(jobs[0].check, /Your text says/);
});

test("an optional or explicitly waived threshold does not outrank the actual minimum", async () => {
  for (const excerpt of ["8+ years preferred", "8 years of experience are not required",
    "Ideally 8 years of experience", "We do not require 8 years of experience"]) {
    const rows = [post(1, "Product Designer", "London", excerpt + ", minimum 2 years of experience.")];
    const {jobs} = await search(profile("Product designer, London"), {fetch: transport(rows, []), years: 3});
    assert.match(jobs[0].check, /^Posting mentions minimum 2 years/, excerpt);
    assert.doesNotMatch(jobs[0].check, /Your text says/);
    const justOptional = [post(1, "Product Designer", "London", excerpt)];
    const optional = await search(profile("Product designer, London"), {fetch: transport(justOptional, []), years: 3});
    assert.match(optional.jobs[0].check, /^Posting mentions 8/);
    assert.doesNotMatch(optional.jobs[0].check, /Your text says/);
  }
});

test("stated years change the order here and never enter a request", async () => {
  const requests = [];
  const rows = [post(1, "Product Designer", "London", "You have 20+ years of experience.")];
  const {jobs} = await search(profile("Product designer, London"), {fetch: transport(rows, requests), years: 17});
  assert.match(jobs[0].check, /Your text says 17 years/);
  assert.ok(requests.length > 5);
  assert.ok(!JSON.stringify(requests).includes("17"));
});

test("a title naming another technology ranks lower and says why", async () => {
  const jobs = await find("Backend engineer, London, Python", [post(1, "Golang Engineer", "London"), post(2, "Python Engineer", "London")]);
  assert.deepEqual(jobs.map(job => job.id), ["monzo-2", "monzo-1"]);
  assert.match(jobs[1].check, /The title names Golang, which is not in your search/);
  const [go] = await find("Backend engineer, London, Go", [post(1, "Golang Engineer", "London")]);
  assert.doesNotMatch(go.check, /title names/);
});

test("an old posting is flagged with its year", async () => {
  const [job] = await find("Backend engineer, London", [row(1, "Backend Engineer", "London", {first_published: "2022-03-28T00:00:00Z", content: "x"})]);
  assert.match(job.check, /First posted in 2022/);
});

test("a zero result counts the same titles in other places", async () => {
  const rows = [post(1, "Backend Engineer", "Tokyo"), post(2, "Backend Engineer", "Remote - US"), post(3, "Recruiter", "Haifa")];
  const run = await search(profile("Backend engineer, Haifa"), {fetch: transport(rows, [])});
  assert.deepEqual([run.jobs.length, run.elsewhere], [0, 2]);
});

test("regions, unknown cities and remote exclusions never widen an explicit target", () => {
  assert.deepEqual(profile("Backend engineer in Europe").places, ["Europe"]);
  assert.equal(fits("Backend engineer in Europe", "Seattle"), false);
  assert.equal(fits("Backend engineer, remote only, EU", "Remote - UK"), false);
  assert.equal(fits("Backend engineer, remote only, EU", "Remote - Germany"), true);
  assert.equal(fits("Backend engineer, remote only, EMEA", "Remote - Israel"), true);
  assert.equal(fits("Backend engineer, EEA", "Oslo"), true);
  assert.equal(fits("Backend engineer, EU", "Oslo"), false);
  assert.equal(locationGap("Backend engineer in Zakopane, Poland only"), "Zakopane");
  assert.equal(locationGap("Backend engineer based in Warsaw. Relocating to Zakopane."), "Zakopane");
  const london = "Backend engineer in London, remote only";
  for (const place of ["Remote - Europe excluding London", "Remote - California only", "Remote - Europe excluding Europe"]) {
    assert.equal(fits(london, place), false, place);
  }
  assert.equal(fits(london, "Remote - Europe excluding Paris"), true);
});

test("empty or closed detail and incompatible residence requirements do not make the shortlist", async () => {
  const opening = (id, content) => post(id, "Backend Engineer", "Remote", content);
  const rows = [opening(1, "<p> </p>"), opening(2, "Applications are now closed."),
    opening(3, "Only candidates currently based in the United States are eligible."),
    opening(4, "We have 20+ years in the industry. We expect 3+ years of experience.")];
  const jobs = await find("Backend engineer, remote only, London", rows);
  assert.deepEqual(jobs.map(j=>j.id), ["monzo-4"]);
  assert.match(jobs[0].check, /^Posting mentions 3\+ years/);
  assert.equal(statedYears("I don't have 8 years. 3 years of experience."), 3);
  for (const [i, expected] of ["unknown", "closed", "open"].entries()) {
    assert.equal(await globalThis.HireexSearch.stillOpen("monzo-"+(i+1), {fetch:transport(rows,[])}), expected);
  }
});

test("the posting's explicit remote region narrows a worldwide header", async () => {
  const rows = [post(1, "Backend Engineer", "Home based - Worldwide",
    "<p>Location: This role will be based remotely in the EMEA region.</p>")];
  assert.deepEqual(await find("Backend engineer, remote only, Canada", rows), []);
  const [job] = await find("Backend engineer, remote only, Warsaw", rows);
  assert.match(job.location, /EMEA/);
  assert.doesNotMatch(JSON.stringify(job.reasons), /worldwide/i);
});
