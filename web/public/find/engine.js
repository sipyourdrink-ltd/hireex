// Shared by the browser and the local agent. Only the fixed board and numeric
// listing identifiers enter a request. No profile text, cookies or application API.
(() => {
  "use strict";
  const boards = {
    monzo: "Monzo", figma: "Figma", stripe: "Stripe",
    grafanalabs: "Grafana Labs", canonical: "Canonical",
  };
  const roles = {
    "Backend engineer": /\b(back[ -]?end|api engineer|server[ -]side|python (developer|engineer))\b/i,
    "Frontend engineer": /\b(front[ -]?end|web developer|ui engineer)\b/i,
    "Full stack engineer": /\bfull[ -]?stack\b/i,
    "Platform engineer": /\b(platform engineer|devops|sre|site reliability|infrastructure engineer)\b/i,
    "Software engineer": /\b(software (developer|engineer)|programmer)\b/i,
    "Product designer": /\b(product design(er)?|ux[ /-]*(ui )?design(er)?|ui[ /-]*ux design(er)?)\b/i,
    "Product manager": /\b(product manager|product management|product owner)\b/i,
    "Data analyst": /\b(data analyst|analytics engineer|business intelligence analyst)\b/i,
    "Data scientist": /\b(data scien(ce|tist)|machine learning engineer)\b/i,
    "Data engineer": /\bdata engineer(ing)?\b/i,
    "Account executive": /\b(account executive|enterprise sales|sales executive)\b/i,
    "Customer success": /\b(customer success|account manager)\b/i,
    "Customer support": /\b(customer (service|support)|support (engineer|specialist))\b/i,
    "Product marketing": /\bproduct marketing\b/i,
    "Recruiter": /\b(recruiter|recruiting|talent acquisition)\b/i,
    "Finance": /\b(accountant|accounting|financial analyst|finance)\b/i,
    "Technical writer": /\b(technical writ(er|ing)|documentation engineer)\b/i,
    "Security engineer": /\bsecurity engineer(ing)?\b/i,
  };
  const cities = {
    "London": /\blondon\b/i, "New York": /\b(new york|nyc)\b/i,
    "San Francisco": /\b(san francisco|bay area)\b/i, "Toronto": /\btoronto\b/i,
    "Seattle": /\bseattle\b/i, "Dublin": /\bdublin\b/i, "Tel Aviv": /\btel[ -]aviv\b/i,
    "Berlin": /\bberlin\b/i, "Paris": /\bparis\b/i, "Sydney": /\bsydney\b/i,
    "Singapore": /\bsingapore\b/i, "Bengaluru": /\b(bengaluru|bangalore)\b/i,
  };
  const places = {
    ...cities,
    "UK": /\b(uk|gb|united kingdom|great britain|england|scotland|wales)\b/i,
    "US": /\b(U\.?S\.?A?|[Uu]nited [Ss]tates|[Uu]sa)\b/,
    "Canada": /\bcanada\b/i, "Israel": /\bisrael\b/i, "India": /\bindia\b/i,
    "Germany": /\bgermany\b/i, "Ireland": /\bireland\b/i, "France": /\bfrance\b/i,
    "Australia": /\baustralia\b/i, "Spain": /\bspain\b/i, "Netherlands": /\bnetherlands\b/i,
  };
  const skillNames = [
    "Python","Go","Golang","Java","Kotlin","Rust","TypeScript","JavaScript","React","Node.js",
    "FastAPI","Django","AWS","Azure","GCP","Kubernetes","Docker","PostgreSQL","SQL","Linux",
    "Figma","Prototyping","Usability testing","Accessibility","Design systems","User research",
    "Experimentation","A/B testing","Tableau","Power BI","Salesforce","SaaS","CRM","B2B",
    "Prospecting","Negotiation","Enterprise sales","Customer support","Excel","Accounting",
  ];
  const skills = Object.fromEntries(skillNames.map(name => [
    name, name === "Go" ? /\bGo\b/ : new RegExp("\\b"+name.replace(".", "\\.")+"\\b","i"),
  ]));
  const fields = {roles, skills, places};
  const matches = (text, dictionary) => Object.keys(dictionary).filter(k => dictionary[k].test(text));

  function profile(text) {
    const remoteOnly = /\b(remote[ -]only|only remote|fully remote|100% remote)\b/i.test(text);
    const criteria = {remoteOnly, remote:/\b(remote|home[ -]based|work from home)\b/i.test(text)};
    for (const [key, dictionary] of Object.entries(fields)) criteria[key] = matches(text, dictionary);
    // Prefer a specific engineering role over the generic title within a CV.
    if (criteria.roles.some(r=>r !== "Software engineer" && r.endsWith("engineer"))) {
      criteria.roles = criteria.roles.filter(r=>r !== "Software engineer");
    }
    return criteria;
  }
  function validProfile(p) {
    return !!p && typeof p.remote === "boolean" && typeof p.remoteOnly === "boolean" &&
      (!p.remoteOnly || p.remote) && Object.keys(p).length === 5 &&
      Object.entries(fields).every(([key,d]) => Array.isArray(p[key]) &&
        new Set(p[key]).size === p[key].length && p[key].every(x=>typeof x === "string" && Object.hasOwn(d,x))) &&
      p.roles.length > 0;
  }
  function placeMatch(p, location) {
    const exact = p.places.filter(place=>places[place].test(location));
    if (exact.length) {
      const wanted = p.places.filter(place=>Object.hasOwn(cities,place));
      if (wanted.length && !wanted.some(place=>exact.includes(place)) &&
        !(/\b(remote|home[ -]based)\b/i.test(location) && p.remote)) return null;
      return exact;
    }
    if (/\bworldwide\b/i.test(location) && p.remote) return ["Worldwide"];
    if (p.places.length || (p.remote && !/\b(remote|home[ -]based)\b/i.test(location))) return null;
    return [];
  }
  const iso = x => typeof x === "string" && Number.isFinite(Date.parse(x)) ? new Date(x).toISOString() : null;
  function candidate(board, row, p, now) {
    if (!Number.isSafeInteger(row?.id) || row.id <= 0 || typeof row.title !== "string" ||
        typeof row.absolute_url !== "string" || typeof row.location?.name !== "string") return null;
    const id = String(row.id);
    let link;
    try { link = new URL(row.absolute_url); } catch { return null; }
    const greenhouse = ["job-boards.greenhouse.io","boards.greenhouse.io"].includes(link.host) &&
      link.pathname === "/"+board+"/jobs/"+id;
    const stripe = board === "stripe" && link.host === "stripe.com" &&
      link.pathname === "/jobs/search" && link.searchParams.get("gh_jid") === id;
    if (link.protocol !== "https:" || link.username || link.password || !(greenhouse || stripe)) return null;
    const published = iso(row.first_published);
    const updated = iso(row.updated_at);
    if ((published && Date.parse(published)>now) ||
        (row.application_deadline && !(Date.parse(row.application_deadline)>now))) return null;
    const title = row.title.trim();
    const role = p.roles.find(key=>roles[key].test(title));
    if (!role || /\b(manager|director|head of|intern(ship)?|vice president)\b/i.test(title) &&
        !/manager|success|finance|marketing/i.test(role)) return null;
    if (role === "Recruiter" && !/\b(recruiter|talent acquisition (partner|specialist|consultant))\b/i.test(title)) return null;
    if (role === "Account executive" && !/\baccount executive\b/i.test(title)) return null;
    const location = row.location.name.trim();
    if (p.remoteOnly && !/\b(remote|home[ -]based|worldwide)\b/i.test(location)) return null;
    if (/\b(staff|principal|distinguished)\b/i.test(title)) return null;
    const place = placeMatch(p, location);
    if (!place) return null;
    const reasons = ["Title matches "+role.toLowerCase()];
    if (place.length) reasons.push("Listed location: "+place.join(", "));
    const remote = p.remote && /\b(remote|home[ -]based|worldwide)\b/i.test(location);
    if (remote) reasons.push("Remote option listed");
    const age = published ? Math.floor((now-Date.parse(published))/86400000) : Infinity;
    const freshness = age<=14 ? 3 : age<=30 ? 2 : age<=90 ? 1 : 0;
    const score = (place.length ? 4 : 0) + (remote ? 3 : 0) + freshness;
    const check = p.remote && !remote ? "Confirm whether you can work remotely from your location." :
      "Check seniority, work location and eligibility on the employer’s page.";
    const job = {id:board+"-"+id,company:boards[board],title,location,url:link.href,published,updated,reasons,check,score};
    return {job,recent:freshness>0};
  }
  // A recent edit cannot move an old posting into the first 90 days.
  const order = (a,b) => Number(b.recent)-Number(a.recent) || b.job.score-a.job.score ||
    (b.job.published||"").localeCompare(a.job.published||"") || a.job.id.localeCompare(b.job.id);
  function rank(p,entries) {
    // Honor an explicit city before remote fallbacks, both before the detail
    // request limit and after scoring the skills in the verified postings.
    const wanted = p.remoteOnly ? [] : p.places.filter(place=>Object.hasOwn(cities,place));
    const local = [], rest = [];
    for (const entry of entries) {
      if (wanted.some(place=>cities[place].test(entry.job.location))) local.push(entry);
      else rest.push(entry);
    }
    // Separate requisitions can look identical. Keep their IDs and links,
    // but fill the limited slots with distinct options first.
    const seen = new Set();
    const distinct = [], repeated = [];
    for (const entry of local.sort(order).concat(rest.sort(order))) {
      const {job} = entry;
      const key = JSON.stringify([job.company,job.title,job.location].map(s=>s.toLowerCase().replace(/\s+/g," ")));
      if (seen.has(key)) repeated.push(entry);
      else distinct.push(entry);
      seen.add(key);
    }
    return distinct.concat(repeated);
  }
  const api = "https://boards-api.greenhouse.io/v1/boards/";
  async function read(fetcher, path) {
    const response = await fetcher(api+path, {credentials:"omit",redirect:"error",cache:"no-store",
      referrerPolicy:"no-referrer",signal:AbortSignal.timeout(9000)});
    if (!response.ok) throw new Error(String(response.status));
    const limit = 4*1024*1024;
    let size = 0;
    const chunks = [];
    const reader = response.body.getReader();
    while (true) {
      const {value,done} = await reader.read();
      if (done) break;
      size += value.length;
      if (size > limit) { await reader.cancel(); throw new Error("size"); }
      chunks.push(value);
    }
    return JSON.parse(await new Blob(chunks).text());
  }
  function reason(err) {
    if (err.message === "429") return "The board is limiting requests. Please try later.";
    if (err.message === "404") return "The posting or board is no longer available.";
    if (err.name === "TimeoutError") return "The board took too long to reply. Try later.";
    if (err instanceof SyntaxError || ["shape","size"].includes(err.message)) return "The board sent data Hireex could not read.";
    return "Could not reach this board. Check your connection or visit the employer directly.";
  }
  async function search(p,{onProgress=()=>{},fetch:fetcher=globalThis.fetch}={}) {
    if (!validProfile(p)) throw new Error("Add a supported job title before searching.");
    const now = Date.now();
    const sources = [];
    const pool = new Map();
    let total = 0;
    for (const [board,name] of Object.entries(boards)) {
      onProgress("Checking "+name+" ("+(sources.length+1)+" of "+Object.keys(boards).length+")");
      const source = {name,count:0,error:null,url:"https://job-boards.greenhouse.io/"+board};
      sources.push(source);
      try {
        const {jobs} = await read(fetcher,board+"/jobs");
        if (!Array.isArray(jobs) || jobs.some(row=>!Number.isSafeInteger(row?.id) ||
          !row.title || !row.absolute_url || typeof row.location?.name!=="string")) throw new Error("shape");
        source.count = jobs.length;
        total += jobs.length;
        for (const row of jobs) {
          const entry = candidate(board,row,p,now);
          if (entry) pool.set(entry.job.id,{...entry,board,source,rowId:row.id});
        }
      } catch (e) {
        source.error = reason(e);
        if (e.message === "429") {
          return {jobs:[],sources,checkedAt:new Date().toISOString(),runId:crypto.randomUUID(),total};
        }
      }
    }
    const checked = [];
    const ranked = rank(p,pool.values());
    const finalists = ranked.slice(0,6);
    for (const {board,source,rowId} of finalists) {
      onProgress("Checking the full posting at "+source.name);
      try {
        const row = await read(fetcher,board+"/jobs/"+rowId);
        if (row?.id !== rowId || typeof row.content !== "string") throw new Error("shape");
        const entry = candidate(board,row,p,now);
        if (!entry) continue;
        const {job} = entry;
        const plain = row.content.replace(/&lt;.*?&gt;|<[^>]*>/gi," ").replace(/\s+/g," ");
        // Surface experience wording without inferring a candidate's total years
        // from unrelated CV entries or calling a preferred qualification mandatory.
        const years = plain.match(/\b(?:[1-9]|[12]\d)\+\s+years?\b/i);
        if (years) job.check = "Posting mentions " + years[0] + ". Check which experience counts. " + job.check;
        const overlap = p.skills.filter(key=>skills[key].test(plain));
        if (overlap.length) job.reasons.push("Also in the posting: "+overlap.join(", "));
        job.score += Math.min(4,overlap.length);
        checked.push(entry);
      } catch (e) {
        source.error = reason(e);
        if (e.message === "429") break;
      }
    }
    // Exclude failed detail checks. Additional titles never enter the shortlist.
    const jobs = rank(p,checked).map(entry=>entry.job);
    const other = [...jobs.slice(5), ...ranked.slice(6).map(entry=>entry.job)]
      .map(({id, title, company, location, url}) => ({id, title, company, location, url}));
    return {jobs:jobs.slice(0,5),other,sources,checkedAt:new Date().toISOString(),
      runId:crypto.randomUUID(),total};
  }
  globalThis.HireexSearch=Object.freeze({profile,validProfile,search,roleNames:Object.keys(roles),placeNames:Object.keys(places),skillNames});
})();
