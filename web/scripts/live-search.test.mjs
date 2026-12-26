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
    row(20,"Backend Engineer, API","London",{first_published:daysAgo(90),content:""}),
    row(21,"Backend Engineer, Data","London",{first_published:daysAgo(89),content:""}),
  ];
  const run=await search(candidate,{fetch:transport(rows,calls)});
  assert.deepEqual(run.jobs.map(job=>job.id),["monzo-21","monzo-20","monzo-10","monzo-11","monzo-12"]);
  assert.deepEqual(run.other.map(job=>job.id),["monzo-13","monzo-14","monzo-15"]);
  assert.equal(calls.length,11);
});

test("remote-only and country-wide searches still prioritize stronger remote matches",async()=>{
  const rows=[
    row(10,"Backend Engineer","London, UK (remote)",{content:""}),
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
    return Response.json(url.endsWith("/30")?{...job,content:""}:{jobs:[job]});
  }});
  assert.deepEqual(run.jobs.slice(0,2).map(job=>job.id),["monzo-10","figma-30"]);
  assert.equal(calls.length,11);
});
