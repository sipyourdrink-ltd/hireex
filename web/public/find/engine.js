// Shared by the browser and the local agent. Only the fixed board and numeric
// listing identifiers enter a request. No profile text, cookies or application API.
(() => {
  "use strict";
  // Employers that asked to be left out. A slug listed here is never requested,
  // shown or restored from saved jobs. Keep it equal to the greenhouse entries in
  // domain/sources/removed.json; a test compares them. See docs/employer-requests.md.
  const removed = [];
  const boards = Object.fromEntries(Object.entries({
    monzo: "Monzo", figma: "Figma", stripe: "Stripe",
    grafanalabs: "Grafana Labs", canonical: "Canonical",
  }).filter(([slug]) => !removed.includes(slug)));
  const roles = {
    "Backend engineer": /\b(back[ -]?end|api engineer|server[ -]side|(python|golang|microservices|distributed systems)( software)? (developer|engineer))\b/i,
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
    "Customer support": /\b(customer (service|support|care)(?! engineer)|(support|help ?desk) (specialist|associate|agent|representative|advis[eo]r))\b/i,
    "Technical support": /\b(support engineer|(technical|application|product|software|cloud|linux|it|desktop) support|help ?desk|service desk)\b/i,
    "Product marketing": /\bproduct marketing\b/i,
    "Recruiter": /\b(recruiter|recruiting|talent acquisition)\b/i,
    "Finance": /\b(accountant|accounting|financial analyst|finance)\b/i,
    "Technical writer": /\b(technical writ(er|ing)|documentation engineer)\b/i,
    "Security engineer": /\bsecurity engineer(ing)?\b/i,
    "Engineering manager": /\b(engineering manager|software development manager)\b/i,
    "Solutions architect": /\b(solutions? (architect|engineer)|sales engineer|pre[ -]?sales engineer)\b/i,
    "AI engineer": /\b(ai|ml|mlops) engineer\b/i,
    "QA engineer": /\b(qa|quality assurance|test automation) (software )?(engineer|analyst|tester)\b/i,
    "Systems engineer": /\b(systems|kernel|embedded( linux| software)?|linux) engineer\b/i,
    "Sales development": /\b((sales|business) development representative|sdr|bdr)\b/i,
    "Sales manager": /\bsales (team )?manager\b/i,
    "Project manager": /\b(project|program|programme|delivery) manager\b/i,
    "Operations": /\boperations (manager|analyst|specialist|associate|coordinator)\b/i,
    "Marketing": /\bmarketing (manager|specialist|associate|coordinator|executive|lead)\b/i,
    "People and HR": /\b(hr|human resources|people) (generalist|manager|specialist|business partner|partner|consultant|coordinator)\b/i,
    "Legal counsel": /\b((legal|general|corporate|commercial) counsel|lawyer|solicitor|attorney|paralegal)\b/i,
    "Compliance and risk": /\b((compliance|risk|fraud|financial crime|aml) (officer|manager|analyst|specialist|associate|strategist|investigator)|internal auditor)\b/i,
    "Administrator": /\b(office (administrator|manager)|administrative (assistant|coordinator)|executive assistant|receptionist)\b/i,
    "Brand designer": /\b(brand|graphic|visual|communication) designer\b/i,
    "User researcher": /\b(ux|user|design) researcher\b/i,
  };
  // Letters outside ASCII are not word characters to \b, so São and Poznań
  // need explicit boundaries.
  const word = source => new RegExp("(?:^|[^\\p{L}\\p{N}])(?:"+source+")(?![\\p{L}\\p{N}])", "iu");
  // Country, the regions an employer may name instead, and its cities.
  const atlas = {
    "UK": ["EMEA Europe", "London, Manchester, Birmingham, Leeds, Bristol, Edinburgh, Glasgow, Cardiff, Belfast, Liverpool, Sheffield, Newcastle, Nottingham, Brighton"],
    "US": ["Americas North-America", "New York, San Francisco, Seattle, Chicago, Boston, Austin, Denver, Los Angeles, Atlanta, Washington DC, Miami, Dallas, Houston, Philadelphia, Portland, San Diego, San Jose, Minneapolis, Detroit, Salt Lake City, Raleigh, Nashville, Pittsburgh"],
    "Canada": ["Americas North-America", "Toronto, Vancouver, Montreal, Ottawa, Calgary, Edmonton"],
    "Israel": ["EMEA", "Tel Aviv, Jerusalem, Haifa, Herzliya, Ramat Gan, Petah Tikva, Beer Sheva, Netanya"],
    "India": ["APAC", "Bengaluru, Mumbai, Delhi, Hyderabad, Chennai, Pune, Gurugram, Noida, Kolkata"],
    "Germany": ["EMEA Europe EU", "Berlin, Munich, Hamburg, Frankfurt, Cologne, Stuttgart, Düsseldorf, Leipzig"],
    "Ireland": ["EMEA Europe EU", "Dublin, Cork, Galway, Limerick"],
    "France": ["EMEA Europe EU", "Paris, Lyon, Marseille, Toulouse, Bordeaux, Lille, Nantes"],
    "Australia": ["APAC", "Sydney, Melbourne, Brisbane, Perth, Adelaide, Canberra"],
    "Spain": ["EMEA Europe EU", "Madrid, Barcelona, Valencia, Seville, Malaga"],
    "Netherlands": ["EMEA Europe EU", "Amsterdam, Rotterdam, Utrecht, The Hague, Eindhoven"],
    "Poland": ["EMEA Europe EU", "Warsaw, Krakow, Wroclaw, Gdansk, Poznan"],
    "Portugal": ["EMEA Europe EU", "Lisbon, Porto"], "Italy": ["EMEA Europe EU", "Milan, Rome, Turin"],
    "Sweden": ["EMEA Europe EU", "Stockholm, Gothenburg, Malmo"], "Norway": ["EMEA Europe", "Oslo"],
    "Denmark": ["EMEA Europe EU", "Copenhagen"], "Finland": ["EMEA Europe EU", "Helsinki"],
    "Switzerland": ["EMEA Europe", "Zurich, Geneva"], "Austria": ["EMEA Europe EU", "Vienna"],
    "Belgium": ["EMEA Europe EU", "Brussels, Antwerp, Ghent"], "Czechia": ["EMEA Europe EU", "Prague, Brno"],
    "Romania": ["EMEA Europe EU", "Bucharest, Cluj"], "Ukraine": ["EMEA Europe", "Kyiv, Lviv"],
    "Greece": ["EMEA Europe EU", "Athens"], "Hungary": ["EMEA Europe EU", "Budapest"],
    "Bulgaria": ["EMEA Europe EU", ""], "Estonia": ["EMEA Europe EU", "Tallinn"], "Latvia": ["EMEA Europe EU", "Riga"],
    "Lithuania": ["EMEA Europe EU", "Vilnius"], "Luxembourg": ["EMEA Europe EU", ""], "Croatia": ["EMEA Europe EU", "Zagreb"],
    "Serbia": ["EMEA Europe", "Belgrade"], "Slovakia": ["EMEA Europe EU", "Bratislava"], "Slovenia": ["EMEA Europe EU", "Ljubljana"],
    "Cyprus": ["EMEA Europe EU", ""], "Malta": ["EMEA Europe EU", ""], "Iceland": ["EMEA Europe", ""], "Liechtenstein": ["EMEA Europe", ""],
    "Turkey": ["EMEA", "Istanbul, Ankara"], "UAE": ["EMEA", "Dubai, Abu Dhabi"], "Saudi Arabia": ["EMEA", "Riyadh"],
    "Egypt": ["EMEA", "Cairo"], "South Africa": ["EMEA", "Cape Town, Johannesburg"], "Nigeria": ["EMEA", "Lagos"],
    "Kenya": ["EMEA", "Nairobi"], "Singapore": ["APAC", "Singapore"], "Japan": ["APAC", "Tokyo, Osaka"],
    "South Korea": ["APAC", "Seoul"], "China": ["APAC", "Shanghai, Beijing, Shenzhen"], "Taiwan": ["APAC", "Taipei"],
    "Hong Kong": ["APAC", "Hong Kong"], "Malaysia": ["APAC", "Kuala Lumpur"], "Thailand": ["APAC", "Bangkok"],
    "Vietnam": ["APAC", "Hanoi, Ho Chi Minh City"], "Philippines": ["APAC", "Manila"], "Indonesia": ["APAC", "Jakarta"],
    "Pakistan": ["APAC", ""], "Bangladesh": ["APAC", ""], "New Zealand": ["APAC", "Auckland, Wellington"],
    "Mexico": ["Americas North-America LATAM", "Mexico City, Guadalajara, Monterrey"],
    "Brazil": ["Americas LATAM", "São Paulo, Rio de Janeiro"], "Argentina": ["Americas LATAM", "Buenos Aires"],
    "Chile": ["Americas LATAM", ""], "Colombia": ["Americas LATAM", "Bogota, Medellin"], "Peru": ["Americas LATAM", ""],
  };
  // Spellings, abbreviations and namesakes that a plain name cannot cover.
  const austin = "(?:[Aa]ustin|AUSTIN)";
  const spelling = {
    "UK": /\b(uk|gb|united kingdom|great britain|england|scotland|wales)\b/i,
    "US": /\b(U\.?S\.?A?|[Uu]nited [Ss]tates|[Uu]sa)\b/,
    "UAE": word("uae|united arab emirates"), "Czechia": word("czechia|czech republic"),
    "Turkey": word("turkey|türkiye"), "South Korea": word("(?:south )?korea"),
    "Netherlands": word("(?:the )?netherlands|holland"),
    "London": /\b(?:[Ll]ondon|LONDON)\b(?!,?\s*(?:[Oo]ntario|ONTARIO|ON\b(?![ -]?SITE)|[Cc]anada|CANADA))/, "New York": /\b(new[ -]york|nyc|NY)\b/i,
    "San Francisco": /\b(san francisco|bay area|SF)\b/i, "Dublin": /\bdublin\b(?!,?\s*(?:ohio|OH\b|CA\b))/i,
    "Paris": /\bparis\b(?!,?\s*(?:texas|TX\b))/i, "Birmingham": /\bbirmingham\b(?!,?\s*(?:alabama|AL\b))/i,
    "Vancouver": /\bvancouver\b(?!,?\s*(?:washington|WA\b))/i, "Melbourne": /\bmelbourne\b(?!,?\s*(?:florida|FL\b))/i,
    // Also a given name. Read it only where people write a place.
    "Austin": new RegExp("(?:"+[austin+",?\\s+(?:TX|Tx|tx|[Tt]exas|TEXAS)\\b", "\\b(?:[Ii]n|[Tt]o|[Nn]ear|[Ff]rom|[Aa]t) "+austin+"\\b",
      "^"+austin+"\\b(?! (?:[A-Z]\\.? )?[A-Z][\\w'’-]+ ?(?:$|[,|\\n]))",
      "[,;:|/(•·–—-] ?"+austin+" ?(?=$|[,;|/)•·.\\n])"].join("|")+")", "m"),
    "Washington DC": /\bwashington,?\s+d\.?c\b|\bDC\b/, "Tel Aviv": /\btel[ -]aviv\b/i,
    "Bengaluru": /\b(bengaluru|bangalore)\b/i, "Gurugram": /\b(gurugram|gurgaon)\b/i, "Montreal": word("montr[eé]al"),
    "Munich": word("munich|münchen"), "Cologne": word("cologne|köln"), "Düsseldorf": word("d(?:ü|ue?)sseldorf"),
    "Krakow": word("krak[oó]w|cracow"), "Wroclaw": word("wroc[lł]aw"), "Gdansk": word("gda[nń]sk"),
    "Poznan": word("pozna[nń]"), "Zurich": word("z(?:ü|ue?)rich"), "Malmo": word("malm[oö]"),
    "Malaga": word("m[aá]laga"), "Seville": word("seville|sevilla"), "Lisbon": word("lisbon|lisboa"),
    "Kyiv": word("kyiv|kiev"), "Beer Sheva": word("be['’]?er[ -]she(?:v|ba?)a?"), "Petah Tikva": word("peta[ck]?h[ -]ti[kq]va"),
    "São Paulo": word("s[aã]o paulo"), "Bogota": word("bogot[aá]"), "Medellin": word("medell[ií]n"),
    "Mexico City": word("mexico city|cdmx|ciudad de m[eé]xico"), "Delhi": word("(?:new )?delhi"),
  };
  const cities = {}, cityCountry = {}, countries = {}, regions = {};
  for (const [country, [areas, names]] of Object.entries(atlas)) {
    countries[country] = spelling[country] || word(country.toLowerCase());
    for (const area of areas.split(" ")) (regions[area.replace("-"," ")] ||= []).push(country);
    for (const city of names.split(", ").filter(Boolean)) {
      cities[city] = spelling[city] || word(city.toLowerCase());
      cityCountry[city] = country;
    }
  }
  const regionNames = {
    "EMEA": /\bemea\b/i, "Europe": /\beurope(an)?\b(?! union)/i, "EU": /\b(EU|european union)\b/i, "EEA": /\bEEA\b/i,
    "Americas": /\b(americas|amer)\b/i, "North America": /\b(north america|noram)\b/i,
    "LATAM": /\b(latam|latin america)\b/i, "APAC": /\b(apac|asia[ -]pacific)\b/i,
  };
  regions.EEA = [...regions.EU, "Norway", "Iceland", "Liechtenstein"];
  const places = {...cities, ...countries, ...regionNames};
  const countriesOf = place => regions[place] || [cityCountry[place] || place];
  const skillNames = [
    "Python","Go","Golang","Java","Kotlin","Rust","TypeScript","JavaScript","React","Node.js",
    "FastAPI","Django","AWS","Azure","GCP","Kubernetes","Docker","PostgreSQL","SQL","Linux",
    "Figma","Prototyping","Usability testing","Accessibility","Design systems","User research",
    "Experimentation","A/B testing","Tableau","Power BI","Salesforce","SaaS","CRM","B2B",
    "Prospecting","Negotiation","Enterprise sales","Customer support","Excel","Accounting",
    "Kafka","Terraform","GraphQL","Redis","MongoDB","MySQL","Snowflake","Airflow","Zendesk","Intercom","HubSpot","Jira",
  ];
  // "Go above", "react to" and "excel at" are ordinary English. Require a
  // capital letter without a following verb phrase, or a place in a list.
  const listed = name => "(?:^|[,;:./(|•·]|\\n)\\s*"+name+"(?=\\s*(?:$|[,;/)|•·\\n]))|\\b"+name+"(?=\\s*[,;/]\\s*\\w)";
  const everyday = {
    "Go": /(?:^|[,;:./(|•·\n]\s*|\b(?:in|with|using|and|or|of|like|also|plus|including)\s+)Go(?=\s*(?:$|[,;/)|.•·\n]|(?:and|or|developer|engineer|programming|services|microservices)\b))/m,
    "React": new RegExp("\\bReact(?:\\.?js)?\\b(?!\\s+(?:to|quickly|fast|well|with speed)\\b)|"+listed("react(?:\\.?js)?"), "m"),
    "Excel": new RegExp("\\b(?:Excel|EXCEL)\\b(?!\\s+(?:at|in|as|when|with)\\b)|"+listed("excel"), "m"),
  };
  const skills = Object.fromEntries(skillNames.map(name => [
    name, everyday[name] || new RegExp("\\b"+name.replace(".", "\\.")+"\\b","i"),
  ]));
  const fields = {roles, skills, places};
  const matches = (text, dictionary) => Object.keys(dictionary).filter(k => dictionary[k].test(text));

  // A title such as "Golang Engineer" asks for that technology.
  const technologies = ["Python","Go","Golang","Java","Kotlin","Rust","TypeScript","JavaScript","React","Node.js",
    "FastAPI","Django","AWS","Azure","GCP","Kubernetes","Docker","PostgreSQL","Linux"];
  const known = (p, name) => p.skills.includes(name) || (/^Go(lang)?$/.test(name) && p.skills.some(s=>/^Go(lang)?$/.test(s)));

  // A CV also lists past employers, colleagues and schools. Read the target
  // from the opening lines and explicit wishes before trusting the rest.
  const past = /\b(previous(ly)?|former(ly)?|used to|moved from|lived in|relocated from|born|studied|university|college|school|education|degree|(19|20)\d\d\s*(-|–|—|to|until)\s*(19|20)\d\d)\b/i;
  const wish = /\b(based in|located in|living in|live in|lives in|reside|relocat\w+|seeking|looking for|target|open to|interested in|prefer\w*|objective|only)\b/i;
  const long = 400;
  // Long runs of blank space in a pasted file carry nothing and slow every pattern.
  const tidy = text => text.replace(/[^\S\n]+/g, " ").replace(/ ?\n[ \n]*/g, "\n");
  const ongoing = /\b(19|20)\d\d\s*(-|–|—|to)\s*(present|now|current|today)\b/i;
  // "I don't want remote" and "not willing to relocate to London" rule something
  // out. "Not willing to relocate from London" does not.
  const within = "(?:(?!\\b(?:and|but|so|only)\\b)[^.,;\\n]){0,40}?";
  const refusal = "\\b(?:not|never|don['’]?t|can['’]?t|cannot|won['’]?t|unable|no longer)\\b"+within;
  const noRemote = new RegExp(refusal+"\\b(?:want|looking for|seeking|interested in|open to|considering|consider|do|work|working)(?: [\\w-]+){0,2} remote(?:ly)?\\b","gi");
  const noMove = new RegExp(refusal+"\\b(?:relocat\\w*|mov(?:e|ing)|commut\\w*|travel\\w*)\\b(?! (?:from|out|outside|beyond|away))[^.,;\\n]*?(?=[.,;\\n]|\\bbut\\b|$)","gi");
  // "No US-only roles", "not in Germany", "no Java" and "anywhere except London"
  // rule something out. Cut the named place, job or skill together with its
  // list, so it never becomes what the search looks for.
  const filler = "(?:(?:an?|any|the|in|to|for|at|with|be|do|have|want|wish|like|looking|interested|open|available|consider(?:ing)?|"+
    "based|located|living|live|work(?:ing)?|experienced?|roles?|jobs?|positions?|offers?) ){0,7}";
  const ruleOut = new RegExp("\\b(no longer|no|not|never|(?:do|does|ca|wo)n['’]?t|cannot|avoid(?:ing)?|exclud(?:e|ing)|"+
    "except(?: for)?|other than|outside(?: of)?|anywhere but) "+filler,"gi");
  const negated = /\b(?:no|not|never|nothing|nowhere|none|without|cannot|unable|\w+n['’]t)\b/i;
  const tail = new RegExp("(?:[ -](?:only|based|roles?|jobs?|positions?|offers?|companies|employers|offices?|hours|visas?|experience|work|"+
    "engineer(?:s|ing)?|developers?|development|remote(?= (?:roles?|jobs?|positions?)\\b))\\b)+","iy");
  const joint = new RegExp("(,? (?:or|nor|and) | ?[/&] ?|, )"+filler,"iy");
  const loose = {"Austin":new RegExp("\\b"+austin+"\\b"), "Go":/\bGo\b/, "React":/\bReact(?:\.?js)?\b/i, "Excel":/\bExcel\b/i};
  const refusable = Object.entries(fields).flatMap(([key, dictionary]) => Object.entries(dictionary).map(([name, re]) => {
    const from = loose[name] || re;
    return {name, place:key === "places", at:new RegExp(from.source, from.flags+"y")};
  }));
  // Some place patterns include the character before the name.
  function termAt(text, at, placesOnly) {
    let best = null;
    for (const term of refusable) {
      if (placesOnly && !term.place) continue;
      for (const start of [at, at-1]) {
        term.at.lastIndex = start;
        const end = start+(term.at.exec(text)?.[0].length || 0);
        if (end > at && end > (best?.end || 0)) best = {name:term.name, place:term.place, end};
      }
    }
    if (!best) return null;
    tail.lastIndex = best.end;
    best.tail = tail.exec(text)?.[0] || "";
    best.end += best.tail.length;
    return best;
  }
  // One edit reads the same text several times.
  let parsed = {};
  function refuse(text) {
    if (parsed.from === text) return parsed;
    const places = [];
    let rest = "", done = 0;
    for (const found of text.matchAll(ruleOut)) {
      if (found.index < done) continue;
      const clause = text.slice(Math.max(0, found.index-60), found.index).split(/[.;\n]/).pop();
      const narrows = /^(?:except|other|outside|anywhere)/i.test(found[1]), verb = /^(?:avoid|exclud|except)/i.test(found[1]);
      // "Nothing outside London" and "if not London" still ask for London.
      if (narrows || verb ? negated.test(clause) : /\b(?:if|why|whether or) $/i.test(clause)) continue;
      const list = [termAt(text, found.index+found[0].length, narrows)];
      if (!list[0]) continue;
      for (let join; list.length < 20; list.push(join)) {
        joint.lastIndex = list.at(-1).end;
        const by = joint.exec(text);
        join = by && termAt(text, joint.lastIndex, narrows);
        if (!join) break;
        join.comma = by[1] === ", ";
      }
      // "No US, UK or Canada roles" refuses three places. "No US-only roles,
      // London" and "not the US, Berlin only" refuse one.
      let count = 1;
      for (let i = 1; i < list.length; i++) {
        const before = list[i-1], next = list[i];
        if (next.comma ? (verb && !/^ only/i.test(next.tail)) || (before.tail && next.tail) : next.tail || !before.tail) count = i+1;
        else if (!next.comma || before.tail) break;
      }
      for (const term of list.slice(0, count)) if (term.place) places.push(term.name);
      rest += text.slice(done, found.index)+" ";
      done = list[count-1].end;
    }
    return parsed = {from:text, text:rest+text.slice(done), places};
  }
  function sections(text) {
    const lines = text.replace(/([.!?])\s+(?=\p{Lu})/gu, "$1\n").split("\n").filter(line=>line.trim());
    const current = lines.filter(line=>!past.test(line));
    const head = text.length > long ? current.filter((line,i)=>i<4 || wish.test(line)) : current;
    return {lines, current, head};
  }
  const remoteTerm = "(?:remote(?:ly)?|home[ -]based|work(?:ing)? from home|wfh)";
  const remoteWord = new RegExp("\\b"+remoteTerm+"\\b","i");
  // A place counts only where the person states a target. A past or listed job
  // never sets it: the page then shows that no location is applied.
  const stated = (text, head) =>
    (text.length > long ? head.filter(line=>!ongoing.test(line)) : head).join("\n").replace(noMove, " ")
      .replace(/[\p{L}.]+ (?:citizen(?:ship)?s?|passport|nationality)(?!\p{L})/giu, " ");
  function profile(raw) {
    const {text} = refuse(tidy(raw));
    const {current, head} = sections(text);
    const near = head.join("\n"), now = current.join("\n");
    const first = dictionary => [near, now, text].map(part=>matches(part,dictionary)).find(found=>found.length) || [];
    const wants = near.replace(noRemote," ").replace(/\b(no|not|non|never)[ -]+(fully )?remote\b|\bremote(ly)?[ -]+(managed|teams?|desktop|servers?|access|colleagues)\b/gi," ")
      .replace(/\b(managed|led|mentored|supported) (a |the )?remote\b/gi," ");
    const remoteOnly = /\b(remote[ -]only|only remote|fully remote|100% remote)\b/i.test(wants);
    const criteria = {remoteOnly, remote:remoteWord.test(wants)};
    for (const [key, dictionary] of Object.entries(fields)) {
      criteria[key] = key === "skills" ? matches(text, dictionary) :
        key === "places" ? matches(stated(text, head), dictionary) : first(dictionary);
    }
    if (text.length > long) {
      const title = head.map(line=>matches(line,roles)).find(found=>found.length);
      const wished = head.filter(line=>wish.test(line)).flatMap(line=>matches(line,roles));
      if (title) criteria.roles = Object.keys(roles).filter(role=>title.includes(role) || wished.includes(role));
    }
    // Prefer a specific engineering role over the generic title within a CV.
    if (criteria.roles.some(r=>r !== "Software engineer" && r.endsWith("engineer"))) {
      criteria.roles = criteria.roles.filter(r=>r !== "Software engineer");
    }
    return criteria;
  }
  // Refused places the chosen ones do not already keep out. The search has no
  // filter for them, so the page says so.
  function refusedPlaces(raw) {
    const wanted = profile(raw).places, open = new Set(wanted.flatMap(countriesOf));
    return [...new Set(refuse(tidy(raw)).places)].filter(place => !wanted.includes(place) &&
      (!wanted.length || (wanted.some(x=>!cities[x]) && countriesOf(place).some(country=>open.has(country)))));
  }
  // Only a plain statement such as "5 years designing" counts. Dates of past
  // jobs are never added up. The number stays on the device and only orders jobs.
  const units = ["one","two","three","four","five","six","seven","eight","nine","ten"];
  const amount = text => { const n = text.toLowerCase().match(/\d+|[a-z]+/)?.[0] || ""; return units.indexOf(n)+1 || Number(n) || 0; };
  const notDecimal = "(?<!\\d[.,]?)";
  function statedYears(raw) {
    const pattern = new RegExp("\\b"+notDecimal+"(\\d{1,2}(?:[.,]\\d)?|"+units.join("|")+
      ") ?\\+? years?\\b(?! (?:old|ago|contract|degree|strong|of history|in business(?! development)))","i");
    // Count header lines before splitting sentences. "No relocation." on a
    // location line must not displace experience stated on the fourth line.
    const text = tidy(raw);
    const lines = text.includes("\n") ? text.split("\n").flatMap((line,i)=>
      sections(line).current.filter(part=>text.length <= long || i < 4 || wish.test(part))
    ) : sections(text).head;
    for (const line of lines) {
      if (ongoing.test(line) || /\b(our|we have|we['’]ve|company (is|has)|founded|established|minimum|required)\b/i.test(line)) continue;
      for (const match of line.matchAll(new RegExp(pattern, "gi"))) {
        if (/\b(?:don['’]t have|do not have|not|less than)\s*$/i.test(line.slice(0,match.index))) continue;
        const years = amount(match[1]);
        if (years > 0 && years <= 50) return years;
      }
    }
    return null;
  }
  // Name a stated place the vocabulary cannot enforce, so nobody gets
  // worldwide results for a hard local constraint. Stays on the device.
  const field = /^(English|Full|Part|Contract|Permanent|Hybrid|Office|Fintech|Climate|Machine|Deep|Artificial|AI|ML|Data|Cloud|Cyber\w*|Security|Health\w*|Med\w*|Bio\w*|Gam(?:es|ing)|Crypto|Web3|Blockchain|E-?commerce|Edtech|Education|Bank(?:s|ing)|Payments?|Insurance|Finance|Retail|Media|Energy|Logistics|Robotics|Automotive|Marketing|Sales|Design|Engineering|Software|Technology|Tech|Computer|Agile|Scrum|Government|Public|Startups?|B2[BC]|SaaS|Any\w*|January|February|March|April|May|June|July|August|September|October|November|December)\b/i;
  const preference = /^(?:on[ -]?site|freelance|flexible|worldwide|global|senior|junior|lead|consulting|management)\b/i;
  const otherLetter = "(?![\\p{Script=Latin}\\p{Script=Common}])\\p{L}";
  const otherScript = new RegExp(otherLetter+"[\\p{L}\\p{M}'’-]*(?: "+otherLetter+"[\\p{L}\\p{M}'’-]*){0,2}","u");
  const unfamiliarPlace = found => !remoteWord.test(found) && !field.test(found) && !preference.test(found) &&
    !matches(found,listedCities).length && !matches(found,countries).length &&
    !matches(found,regionNames).length && !matches(found,roles).length &&
    !matches(found+",",skills).length;
  function locationGap(raw) {
    const {text} = refuse(tidy(raw));
    const recognized = profile(text).places;
    const near = stated(text, sections(text).head);
    // Explicit location cues work in either case. Keep bare comma fields
    // conservative so an unrecognized skill need not be a city.
    const word = "(?!(?:only|and|or|with|in|for|from|to|remote)\\b)\\p{L}[\\p{L}\\p{M}'’-]+";
    const name = "("+word+"(?: "+word+"){0,2})";
    const start = "(?:^|\\n|[.,;] ?)";
    const suffix = "\\b(?:in|at|or|near|engineers?|developers?|designers?|analysts?|managers?|roles?|jobs?) ";
    const only = name+" only(?!\\p{L})";
    const phrases = [start+"(?:current |preferred )?(?:location|city|based)s? ?[:–—-] ?"+name,
      "\\b(?:based|located|living|lives?|resides?|only) in (?:the )?"+name,
      "\\brelocat\\p{L}* to (?:the )?"+name, suffix+only, start+only];
    // "Experience in Robotics" names a field of work, not a place.
    if (text.length <= 200) phrases.push("(?<!(?:experienced?|interest(?:ed)?|skill(?:s|ed)|background|expertise|expert|degree|speciali[sz]\\p{L}*|train(?:ed|ing)|fluent|years?|work(?:ed|ing)?|focus(?:ed)?) )(?<![\\p{L}])in (?:the )?"+name);
    for (const phrase of phrases) {
      for (const [,found] of near.matchAll(new RegExp(phrase,"giu"))) {
        if (found && unfamiliarPlace(found)) return found;
      }
    }
    if (recognized.length || text.length > 200 || !matches(text,roles).length) return null;
    // In a short "role, city, skills" request, only the first field after
    // the title can be a bare place. Multi-word names need an explicit cue.
    for (const line of near.split("\n")) {
      const [title, city] = line.split(",", 2);
      const found = city?.trim().replace(/[.!?]$/, "");
      if (!found || !matches(title,roles).length || ongoing.test(line)) continue;
      if (/^\p{Lu}[\p{L}\p{M}'’-]+$/u.test(found) && unfamiliarPlace(found)) return found;
    }
    // Places are matched in the Latin alphabet only, so "Backend engineer,
    // Москва" or "… בתל אביב" would otherwise lose its place without a word.
    return otherScript.exec(near)?.[0] || null;
  }
  function validProfile(p) {
    return !!p && typeof p.remote === "boolean" && typeof p.remoteOnly === "boolean" &&
      (!p.remoteOnly || p.remote) && Object.keys(p).length === 5 &&
      Object.entries(fields).every(([key,d]) => Array.isArray(p[key]) &&
        new Set(p[key]).size === p[key].length && p[key].every(x=>typeof x === "string" && Object.hasOwn(d,x))) &&
      p.roles.length > 0;
  }
  // Employers write "US-SF, SEA, Remote", "Home based - EMEA" or "London;
  // Remote (UK)". Keep which part is remote, and where, instead of one flag.
  const short = [[/\bS?SF\b/gi,"San Francisco"],[/\bSEA\b/gi,"Seattle"],[/\bCHI\b/gi,"Chicago"],[/\bATL\b/gi,"Atlanta"],
    [/\bTor(o)?\b/g,"Toronto"],[/\bREM\b/g,"Remote"],[/\bCA-(?=Toronto|Remote)/g,"Canada-"],
    [/\b(London|Dublin|Paris|Birmingham|Vancouver|Melbourne),\s*(?=(?:Ontario|ON|Canada|Ohio|OH|CA|Texas|TX|Alabama|AL|Washington|WA|Florida|FL)\b)/g,"$1 "]];
  // A bare state or province still names a country. Codes that are also country
  // codes of listed countries (IN, DE, IL, CO, AR, ID) stay unread.
  const states = new Set("AL AK AZ CT FL GA HI IA KS KY LA MA MD ME MI MN MO MS NC ND NE NH NJ NM NV NY OH OK OR PA RI SC SD TN TX UT VA VT WA WI WV WY".split(" "));
  const provinces = new Set("ON BC QC AB MB SK NS NB".split(" "));
  const codeCountry = part => {
    const code = /(?:^|[\s(-])([A-Z]{2})\)?$/.exec(part.trim())?.[1];
    return code === "CA" ? ["US","Canada"] : states.has(code) ? ["US"] : provinces.has(code) ? ["Canada"] : [];
  };
  // "Remote - Europe (excluding UK)", "outside the US", "Non-US".
  const except = /\b(?:(?:excluding|excl\.?|except(?: for| in)?|outside(?: of)?|other than|not (?:available )?in)\s+([^;|)\]]+)|non-([^\s,;|)\]]+))/gi;
  const listedCities = {...cities, "Austin": /\baustin\b/i};
  const named = [countries, regionNames].flatMap(Object.values).map(re=>new RegExp(re.source,re.flags+"g"));
  // A refusal belongs to its own option. "London (not remote); Remote - US"
  // still offers remote work in the US.
  const unavailableRemote = new RegExp("\\b(?:(?:no|not|non|never|without)[ -]+(?:a |any |fully )?"+remoteTerm+
    "|"+remoteTerm+"(?:[ -]+(?:work(?:ing)?|options?|roles?))?(?: is| are)?[ :(-]+(?:no|unavailable|not (?:available|allowed|offered|possible|permitted)))\\b","gi");
  function locate(raw) {
    const at = {cities:new Set(), named:new Set(), wide:new Set(), remoteIn:new Set(), areas:new Set(), out:new Set(), remote:false, world:false};
    const text = short.reduce((t,[from,to])=>t.replace(from,to), raw).replace(except, (whole, list, single) => {
      if (single && remoteWord.test(single)) return whole;
      const names = list || single;
      for (const c of [...matches(names,listedCities), ...matches(names,countries), ...matches(names,regionNames).flatMap(x=>regions[x])]) at.out.add(c);
      return " ";
    });
    const near = new Set();
    let vague = false;
    // "Remote (US or Canada)" is one remote option in two countries. With a city
    // in it, "Paris or remote in France" is two options.
    const bare = part => !matches(part,listedCities).length && !/\p{L}/u.test(named.reduce((t,re)=>t.replace(re," "), part)
      .replace(/\b(remote(ly)?|home|based|in|the|only|or|and|from|within)\b/gi," "));
    for (const group of text.split(/[;•|/]/).flatMap(part=>bare(part) ? [part] : part.split(/\s&\s|\bor\b|\band\b/i))) {
      const inGroup = matches(group,listedCities);
      const shared = remoteWord.test(group) && bare(group);
      for (const part of group.split(",")) {
        const city = matches(part,listedCities), country = matches(part,countries), area = matches(part,regionNames);
        // "San Francisco, CA" already has its country from the city.
        const code = inGroup.length || country.length ? [] : codeCountry(part);
        const explicit = [...city.map(x=>cityCountry[x]), ...country, ...(code.length === 1 ? code : [])];
        const all = [...explicit, ...area.flatMap(x=>regions[x]), ...(code.length > 1 ? code : [])];
        city.forEach(x=>at.cities.add(x));
        explicit.forEach(x=>at.named.add(x));
        all.forEach(x=>near.add(x));
        // "Anywhere in the US" and "Global - US only" are not worldwide.
        const option = part.replace(unavailableRemote, " ");
        if (option !== part) at.noRemote = true;
        const world = option === part && /\b(worldwide|anywhere|global(ly)?)\b/i.test(part);
        if (world && !all.length) at.remote = at.world = true;
        else if (world || remoteWord.test(option) || (shared && all.length)) {
          at.remote = true;
          if (all.length) { at.restricted = true; all.forEach(x=>at.remoteIn.add(x)); area.forEach(x=>at.areas.add(x)); }
          else if (/\bonly\b/i.test(group) && !bare(group)) at.restricted = true;
          else vague = true;
        } else if (!inGroup.length && all.length) {
          // Only a bare "US" or "EMEA" is country-wide. "Leeds, UK" is not.
          const rest = named.reduce((t,re)=>t.replace(re," "), group);
          if (!/\p{L}/u.test(rest.replace(/\b(office|based|in|the|only)\b/gi," "))) all.forEach(x=>at.wide.add(x));
        }
      }
    }
    // "Chicago, Remote" means remote within the countries listed beside it.
    if (vague) near.forEach(x=>at.remoteIn.add(x));
    at.out.forEach(x=>{ at.remoteIn.delete(x); at.wide.delete(x); });
    return at;
  }
  function placeMatch(p, location) {
    const at = locate(location);
    const wanted = p.places.filter(place=>Object.hasOwn(cities,place));
    const homes = new Set(wanted.map(city=>cityCountry[city]));
    // "London, UK" asks for London. A country counts by itself only without one of its cities.
    const open = p.places.filter(place=>!Object.hasOwn(cities,place)).flatMap(countriesOf).filter(c=>!homes.has(c));
    const all = new Set([...homes, ...open]);
    const local = wanted.filter(city=>at.cities.has(city) && !at.out.has(city) && !at.out.has(cityCountry[city]));
    const country = open.filter(c=>at.named.has(c) && !at.out.has(c));
    const wide = [...homes].filter(c=>at.wide.has(c));
    const here = [...all].filter(c=>at.remoteIn.has(c));
    const barred = all.size > 0 && open.every(c=>at.out.has(c)) &&
      wanted.every(city=>at.out.has(city) || at.out.has(cityCountry[city]));
    const remote = p.remote && at.remote && !barred && (at.world || !all.size || (!at.restricted && !at.remoteIn.size) || here.length > 0);
    if (p.remoteOnly && !remote) return null;
    if (!all.size) return p.remote && !remote ? null : {local:false, listed:[], wide:[], remote, at, where:""};
    if (!local.length && !country.length && !wide.length && !remote) return null;
    const area = Object.keys(regions).find(name=>at.areas.has(name));
    const where = at.world ? "worldwide" : here.length ? "for "+(here.find(c=>at.named.has(c)) || area || here[0]) : "";
    return {local:local.length > 0, listed:[...local, ...country], wide, remote, at, where};
  }
  const countryOf = place => cityCountry[place] || (Object.hasOwn(countries,place) ? place : "");
  const inEurope = country => regions.Europe.includes(country);
  // Let another reader of collected postings apply the same location rules.
  const fitsLocation = (p, location) => !!placeMatch(p, location);
  const iso = x => typeof x === "string" && Number.isFinite(Date.parse(x)) ? new Date(x).toISOString() : null;
  const managed = /manager|success|finance|marketing|operations|people|legal|compliance|administrator/i;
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
    if (!role || /\b(director|head of|vice president|vp|intern(ship)?)\b/i.test(title)) return null;
    if (/\bmanager\b/i.test(title) && !managed.test(role)) return null;
    if (role === "Recruiter" && !/\b(recruiter|talent acquisition (partner|specialist|consultant))\b/i.test(title)) return null;
    if (role === "Account executive" && !/\baccount executive\b/i.test(title)) return null;
    const location = row.location.name.trim();
    const fit = placeMatch(p, location);
    if (!fit) return null;
    const {remote, where} = fit;
    const reasons = ["Title matches "+(/^(AI|QA|People)/.test(role) ? role : role.toLowerCase())];
    if (fit.listed.length) reasons.push("Listed location: "+fit.listed.join(", "));
    else if (fit.wide.length) reasons.push("Listed location: "+fit.wide.join(", ")+", no city given");
    if (remote) reasons.push("Remote option listed"+(where ? " "+where : ""));
    const age = published ? Math.floor((now-Date.parse(published))/86400000) : Infinity;
    const freshness = age<=14 ? 3 : age<=30 ? 2 : age<=90 ? 1 : 0;
    const senior = /\b(staff|principal|distinguished)\b/i.test(title);
    const asked = p.skills.length ? matches(title,skills).filter(name=>technologies.includes(name)) : [];
    const missing = asked.some(name=>known(p,name)) ? [] : asked;
    const score = (fit.listed.length || where ? 4 : fit.wide.length ? 2 : 0) + (remote ? 3 : 0) + freshness - (senior ? 2 : 0) +
      (missing.length ? -2 : asked.length ? 1 : 0);
    const noRemote = fit.at.noRemote && !remote;
    const check = (age>365 && published ? "First posted in " + published.slice(0,4) + ". Ask whether it is still being filled. " : "") +
      (missing.length ? "The title names " + missing[0] + ", which is not in your search. " : "") +
      (senior ? "This is a staff or principal role. " : "") + (
      p.remote && noRemote ? "The listing rules out remote work here." :
      p.remote && !remote ? "Confirm whether you can work remotely from your location." :
      remote && !where ? "Confirm that remote work is allowed from your country." :
      fit.wide.length && !fit.listed.length && !remote ? "The listing names only the country. Confirm the city." :
      "Check seniority, work location and eligibility on the employer’s page.");
    const job = {id:board+"-"+id,company:boards[board],title,location,url:link.href,published,updated,reasons,check,score};
    return {job,recent:freshness>0,local:fit.local,noRemote};
  }
  // A recent edit cannot move an old posting into the first 90 days.
  const order = (a,b) => Number(b.recent)-Number(a.recent) || b.job.score-a.job.score ||
    (b.job.published||"").localeCompare(a.job.published||"") || a.job.id.localeCompare(b.job.id);
  function rank(p,entries) {
    // Honor an explicit city before remote fallbacks, both before the detail
    // request limit and after scoring the skills in the verified postings.
    const local = [], rest = [];
    for (const entry of entries) (entry.local && !p.remoteOnly ? local : rest).push(entry);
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
  // Every board shares one provider. A refusal rests that connection before
  // the next read, including those from a search already in progress.
  const refused = err => ["401","403","429"].includes(err.message);
  const pause = 10*60000;
  const resting = new WeakMap();
  async function read(fetcher, path) {
    const rest = resting.get(fetcher);
    if (rest?.until > Date.now()) throw rest.error;
    let response;
    try {
      response = await fetcher(api+path, {credentials:"omit",redirect:"error",cache:"no-store",
        referrerPolicy:"no-referrer",signal:AbortSignal.timeout(9000)});
      if (!response.ok) throw new Error(String(response.status));
    } catch (error) {
      if (refused(error)) resting.set(fetcher, {until:Date.now()+pause, error});
      throw error;
    }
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
  // Say what the posting asks for without inferring a candidate's total years
  // from unrelated CV entries or calling a preferred qualification mandatory.
  function experience(plain) {
    let preference = "";
    const number = "(?:[1-9]|[12]\\d|one|two|three|four|five|six|seven|eight|nine|ten)";
    const pattern = new RegExp("(?:\\b(?:at least|minimum(?: of)?|more than)\\s+)?\\b"+number+
      "(?:\\s*\\(\\d+\\))?\\s*\\+?(?:\\s*(?:-|–|—|to)\\s*\\d{1,2}\\s*\\+?)?\\s+years?\\b","gi");
    for (const found of plain.matchAll(pattern)) {
      if (/\d[.,]$/.test(plain.slice(0,found.index))) continue;
      const before = plain.slice(Math.max(0,found.index-50),found.index);
      const after = plain.slice(found.index+found[0].length).slice(0,60);
      if (/^\s*(?:of history|ago|old|in business|in a row)\b/i.test(after) ||
          /\b(?:our company|we(?:'ve| have)|the company has)\s+(?:over\s+)?$/i.test(before) ||
          /\b(?:founded|last|past|next|over the|history|since|age)\b[^.]{0,12}$/i.test(before)) continue;
      // An optional target can precede the actual minimum in the same sentence.
      if (/\b(?:ideally|preferred|(?:do not|don't|does not|doesn't) require)\s*:?\s*$/i.test(before) ||
          /^[^.,;:\d]*\b(?:preferred|optional|nice to have|not (?:required|necessary|mandatory))\b/i.test(after)) {
        preference ||= found[0].trim();
        continue;
      }
      if (/\+|at least|minimum/i.test(found[0]) || /^[^.]*\b(?:experience|required|building|working|managing|leading|designing|developing|selling)\b/i.test(after) ||
          /\b(?:experience|require[sd]?|minimum)\b[^.]*$/i.test(before)) return {years:found[0].trim(), optional:false};
    }
    return {years:preference, optional:true};
  }
  function postingText(row) {
    return typeof row.content === "string" ? row.content.replace(/&(?:amp;)?(?:nbsp|#160|#xa0);/gi," ")
      .replace(/&(?:amp;)?(?:[nm]dash|#821[12]);/gi,"-")
      .replace(/&lt;.*?&gt;|<[^>]*>/gi," ").replace(/\s+/g," ").trim() : "";
  }
  const closed = /\b(?:applications (?:are (?:now )?|have )?closed|(?:this (?:position|role|job)|the vacancy) (?:is (?:now )?closed|has been filled)|no longer accepting applications)\b/i;
  // A generic "Worldwide" board header can conflict with a more specific
  // location in the description. Use only an explicit job location clause.
  function remoteRegion(text) {
    const match = /\b(?:this (?:role|position|job) (?:will be|is) |location:\s*)based remotely in (?:the )?([a-z ]{2,30}?)(?: region)?(?=[.!?]|$)/im.exec(text);
    return match && Object.keys(regionNames).find(name=>name.toLowerCase()===match[1].trim().toLowerCase());
  }
  function incompatibleResidence(p, plain) {
    if (!p.places.length) return false;
    const rule = /\b(?:only (?:candidates|applicants) (?:currently )?(?:based|living|located|residing) in|(?:you|applicants|candidates) must (?:be (?:based|located)|live|reside) in) ([^.;:!?]{1,100})/gi;
    for (const [, clause] of plain.matchAll(rule)) {
      const area = clause.split(/\s+(?:are|will|to|for|and (?:have|be))\b/i)[0];
      if (matches(area,places).length && !fitsLocation({...p,remote:false,remoteOnly:false},area)) return true;
    }
    return false;
  }
  function reason(err) {
    if (err.message === "429") return "The board is limiting requests. Please try later.";
    if (["401","403"].includes(err.message)) return "The board declined this request. Visit the employer’s careers page.";
    if (err.message === "404") return "The posting or board is no longer available.";
    if (err.name === "TimeoutError") return "The board took too long to reply. Try later.";
    if (err instanceof SyntaxError || ["shape","size"].includes(err.message)) return "The board sent data Hireex could not read.";
    return "Could not reach this board. Check your connection or visit the employer directly.";
  }
  async function search(p,{onProgress=()=>{},fetch:fetcher=globalThis.fetch,years:stated=null}={}) {
    if (!validProfile(p)) throw new Error("Add a supported job title before searching.");
    const now = Date.now();
    const rest = resting.get(fetcher);
    if (rest?.until > now) {
      return {jobs:[],other:[],total:0,elsewhere:0,checkedAt:new Date().toISOString(),runId:crypto.randomUUID(),
        sources:Object.entries(boards).map(([board,name])=>({name,count:0,error:reason(rest.error),
          url:"https://job-boards.greenhouse.io/"+board}))};
    }
    const sources = [];
    const pool = new Map();
    let total = 0;
    // Same title, but another place or no listed remote option. Only a count.
    let elsewhere = 0;
    const anywhere = {...p, places:[], remote:false, remoteOnly:false};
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
          else if (candidate(board,row,anywhere,now)) elsewhere++;
        }
      } catch (e) {
        source.error = reason(e);
        if (refused(e)) {
          return {jobs:[],other:[],sources,checkedAt:new Date().toISOString(),runId:crypto.randomUUID(),total,elsewhere};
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
        const listed = candidate(board,row,p,now);
        if (!listed) continue;
        const plain = postingText(row);
        if (!plain || closed.test(plain) || incompatibleResidence(p, plain)) continue;
        const region = remoteRegion(plain);
        const entry = region && !listed.noRemote ? candidate(board,{...row,location:{name:"Remote - "+region}},p,now) : listed;
        if (!entry) continue;
        const {job} = entry;
        const {years, optional} = experience(plain);
        // Three years short or more moves a job down. It is never hidden.
        const below = stated && !optional && amount(years.replace(/^\D*?(?=\d|\b(?:one|two|three|four|five|six|seven|eight|nine|ten)\b)/i,"")) - stated >= 3;
        if (below) job.score -= 3;
        if (years) job.check = "Posting mentions " + years + "." + (below ? " Your text says " + stated + (stated === 1 ? " year. " : " years. ") : " Check which experience counts. ") + job.check;
        // Figma's own postings name Figma everywhere. Count it there only as a tool.
        const overlap = p.skills.filter(key=>skills[key].test(plain) && (key !== job.company ||
          new RegExp("\\b(?:using|use|proficien\\w+ (?:in|with)|experience (?:in|with)|knowledge of|skilled in|fluen\\w+ in)\\s+"+key+"\\b","i").test(plain)));
        if (overlap.length) job.reasons.push("Also in the posting: "+overlap.join(", "));
        job.score += Math.min(4,overlap.length);
        checked.push(entry);
      } catch (e) {
        source.error = reason(e);
        if (refused(e)) break;
      }
    }
    // Exclude failed detail checks. Additional titles never enter the shortlist.
    const jobs = rank(p,checked).map(entry=>entry.job);
    const other = [...jobs.slice(5), ...ranked.slice(6).map(entry=>entry.job)]
      .map(({id, title, company, location, url}) => ({id, title, company, location, url}));
    return {jobs:jobs.slice(0,5),other,sources,checkedAt:new Date().toISOString(),
      runId:crypto.randomUUID(),total,elsewhere};
  }
  // One read per saved job, only when asked. "unknown" is never reported as closed.
  async function stillOpen(id,{fetch:fetcher=globalThis.fetch}={}) {
    const [, board, number] = /^([a-z]+)-([1-9]\d*)$/.exec(id) || [];
    if (!board || !Object.hasOwn(boards,board)) return "unknown";
    try {
      const row = await read(fetcher,board+"/jobs/"+number);
      if (String(row?.id) !== number) return "unknown";
      const plain = postingText(row);
      if (closed.test(plain) || (row.application_deadline && Date.parse(row.application_deadline)<=Date.now())) return "closed";
      if (!plain || (row.application_deadline && !iso(row.application_deadline))) return "unknown";
      return "open";
    } catch (e) {
      return e.message === "404" ? "closed" : "unknown";
    }
  }
  globalThis.HireexSearch=Object.freeze({profile,validProfile,locationGap,refusedPlaces,statedYears,fitsLocation,remoteRegion,search,stillOpen,countryOf,inEurope,boards:Object.freeze({...boards}),
    roleNames:Object.keys(roles),placeNames:Object.keys(places),
    countryNames:Object.keys(countries),cityNames:Object.keys(cities),skillNames});
})();
