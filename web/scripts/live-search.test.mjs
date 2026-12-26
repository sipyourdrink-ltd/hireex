import test from "node:test";
import assert from "node:assert/strict";
import "../public/find/engine.js";

const {profile,search,validProfile} = globalThis.HireexSearch;
const candidate = profile("Casey Example, backend engineer in London, UK. Python AWS Kubernetes. Remote UK or London.");
const row = (id,title,location,extra={})=>({
  id, title, location:{name:location}, absolute_url:"https://job-boards.greenhouse.io/monzo/jobs/"+id,
  first_published:"2026-01-01T00:00:00Z", ...extra
});
function transport(jobs,requests) {
  return async (url,options)=>{
    requests.push([url,options]);
    if(url.includes("/monzo/jobs/")) return Response.json({...jobs.find(job=>url.endsWith("/"+job.id)),content:"Python and Kubernetes"});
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
