/* MT-954 — Agent narration catalogue.
 *
 * Curated sub-task strings the four user-facing agent role tiles cycle
 * through. The catalogue is the casino-loop fuel: even when the
 * coordinator is on a pure cache-hit tick (no real work), the tiles
 * keep dissolving through plausible activities so the surface FEELS
 * alive without lying about backend state.
 *
 * Honesty contract: catalogue items are realistic-sounding generic
 * descriptions of what the role would do during a real tick. They are
 * NOT timestamped, NOT user-specific, and NEVER claim a measurable
 * outcome (no "found 12 jobs", no "saved $4.20"). Numbers in the
 * strings are the count of inputs the role is "considering" — bounded
 * decoration, not a result. The 24 h staleness gate
 * (`AgentRunVisualizer`) suppresses the cycler entirely when no
 * agent_runs row exists for the user in the window.
 *
 * Each role ships ≥30 EN strings and ≥30 RU strings. The cycler picks
 * the next index pseudo-randomly with a small repeat-window so the
 * same line never lands twice in a row.
 *
 * Brand voice: lower-case, present participle, short clauses. No
 * exclamation marks, no emoji, no slang. Stripe Radar / Strava tile
 * register. */

export type AgentRole = "researcher" | "analyst" | "writer" | "reviewer";

export type Locale = "en" | "ru";

/** All four roles in display order — tiles render left-to-right. */
export const AGENT_ROLES: readonly AgentRole[] = [
  "researcher",
  "analyst",
  "writer",
  "reviewer",
] as const;

/** Human-facing label per role per locale. Kept short so the tile
 *  header stays one line on the narrowest mobile viewport (320 px). */
export const ROLE_LABELS: Record<AgentRole, Record<Locale, string>> = {
  researcher: { en: "Researcher", ru: "Аналитик данных" },
  analyst: { en: "Analyst", ru: "Аналитик ролей" },
  writer: { en: "Writer", ru: "Редактор" },
  reviewer: { en: "Reviewer", ru: "Рецензент" },
};

// --------------------------------------------------------------------------- //
// Researcher — sources, signals, careers pages, scrapes.
// --------------------------------------------------------------------------- //

const RESEARCHER_EN: readonly string[] = [
  "reading 13 sources",
  "scanning 27 careers pages",
  "parsing the latest LinkedIn pulse",
  "polling 9 ATS feeds",
  "checking Greenhouse for new roles",
  "checking Lever for new roles",
  "indexing the Hacker News Who's Hiring thread",
  "tracing 4 Twitter/X founders",
  "auditing 12 stale company tags",
  "fetching 7 funding signals",
  "decomposing the seed query set",
  "expanding 5 recovery probes",
  "watching the GitHub releases firehose",
  "diffing yesterday's careers crawl",
  "reading 11 Notion job-board mirrors",
  "parsing 6 RSS feeds for new postings",
  "checking the YC Work at a Startup index",
  "verifying 3 expired job links",
  "rotating 2 ATS API keys",
  "stitching 8 founder bios to companies",
  "reading 4 Crunchbase deltas",
  "polling Wellfound for stealth roles",
  "scanning 14 Slack community job channels",
  "checking 5 remote-job aggregators",
  "tracing 6 employee X handles",
  "reading the latest engineering blog drops",
  "verifying 3 careers-page redirects",
  "indexing 9 European tech registries",
  "fetching 11 Discord server pulses",
  "checking the Series-A funding wire",
  "watching for new product launches",
  "reading the Pitchbook funding tape",
];

const RESEARCHER_RU: readonly string[] = [
  "читает 13 источников",
  "сканирует 27 страниц вакансий",
  "разбирает свежие посты LinkedIn",
  "опрашивает 9 ATS-фидов",
  "ищет роли в Greenhouse",
  "ищет роли в Lever",
  "индексирует Who's Hiring на HN",
  "следит за 4 фаундерами в X",
  "аудит 12 спящих компаний",
  "забирает 7 сигналов о раундах",
  "разбирает базовый набор запросов",
  "расширяет 5 проб восстановления",
  "смотрит ленту релизов GitHub",
  "сравнивает вчерашний обход",
  "читает 11 Notion-зеркал бордов",
  "разбирает 6 RSS вакансий",
  "проверяет индекс YC Work at a Startup",
  "верифицирует 3 истёкшие ссылки",
  "ротирует 2 ATS API-ключа",
  "сшивает 8 биографий фаундеров",
  "читает 4 дельты Crunchbase",
  "опрашивает Wellfound по стелс-ролям",
  "сканит 14 Slack-сообществ",
  "проверяет 5 агрегаторов remote",
  "трассирует 6 ручек сотрудников",
  "читает свежие инженерные блоги",
  "верифицирует 3 редиректа",
  "индексит 9 европейских реестров",
  "опрашивает 11 Discord-серверов",
  "следит за лентой Series-A",
  "смотрит запуски продуктов",
  "читает ленту Pitchbook",
];

// --------------------------------------------------------------------------- //
// Analyst — comparing, scoring, deduping, reasoning over the corpus.
// --------------------------------------------------------------------------- //

const ANALYST_EN: readonly string[] = [
  "comparing 27 role candidates",
  "scoring 14 new postings",
  "deduping 9 near-identical listings",
  "matching 6 roles to your preferences",
  "weighing comp ranges across 11 markets",
  "ranking 4 fresh openings against your shortlist",
  "checking 8 visa-friendly flags",
  "computing match for 12 senior roles",
  "filtering out 3 staffing-agency reposts",
  "reconciling 5 location aliases",
  "clustering 18 frontend candidates",
  "diffing seniority labels across ATS",
  "scoring 7 stealth roles by signal strength",
  "counting matches in your saved filters",
  "evaluating 6 hybrid postings",
  "fanning out across 9 ATS adapters",
  "comparing 11 tech stacks against yours",
  "checking 4 contract-vs-FTE markers",
  "computing decay on 22 stale signals",
  "balancing 5 recovery-probe budgets",
  "rolling up daily token spend",
  "clustering 13 product-design openings",
  "checking 6 remote-eligibility flags",
  "computing job-fit on 19 candidates",
  "filtering 8 duplicate descriptions",
  "scoring 12 roles by company momentum",
  "deduping 5 cross-board reposts",
  "weighing 7 founder pedigrees",
  "checking comp parity across 4 timezones",
  "computing recency on 16 postings",
  "ranking 9 backend openings",
  "filtering noise from 31 raw signals",
];

const ANALYST_RU: readonly string[] = [
  "сравнивает 27 кандидатов",
  "скорит 14 свежих вакансий",
  "дедупит 9 почти-дублей",
  "матчит 6 ролей под ваши настройки",
  "взвешивает зарплаты по 11 рынкам",
  "ранжирует 4 свежие позиции под шортлист",
  "проверяет 8 виза-флагов",
  "считает матч для 12 senior-ролей",
  "отбрасывает 3 репоста кадровых",
  "сводит 5 алиасов локаций",
  "кластеризует 18 frontend-кандидатов",
  "сравнивает грейды между ATS",
  "скорит 7 стелс-ролей по сигналам",
  "считает совпадения с фильтрами",
  "оценивает 6 гибридных вакансий",
  "разводит по 9 ATS-адаптерам",
  "сравнивает 11 стэков с вашим",
  "сверяет 4 маркера контракт/FTE",
  "считает decay на 22 сигналах",
  "балансит бюджеты 5 проб",
  "сводит дневной расход токенов",
  "кластеризует 13 product-design вакансий",
  "проверяет 6 флагов remote-eligibility",
  "считает job-fit на 19 кандидатах",
  "фильтрует 8 дублей описаний",
  "скорит 12 ролей по моменту компании",
  "дедупит 5 кросс-репостов",
  "взвешивает 7 фаундерских профилей",
  "сверяет comp по 4 таймзонам",
  "считает свежесть на 16 вакансиях",
  "ранжирует 9 backend-позиций",
  "вычищает шум из 31 сигнала",
];

// --------------------------------------------------------------------------- //
// Writer — drafting briefings, rationales, copy.
// --------------------------------------------------------------------------- //

const WRITER_EN: readonly string[] = [
  "drafting your morning briefing",
  "writing a 3-line rationale per role",
  "summarising 6 fresh JD's into one pitch",
  "tightening yesterday's recap",
  "composing the comp summary",
  "drafting 4 polite skip notes",
  "writing the company-fit paragraph",
  "naming the top 3 picks of the day",
  "polishing the daily digest",
  "writing the why-this-role bullet list",
  "trimming jargon from 8 descriptions",
  "drafting the founder-fit one-liner",
  "writing 5 elevator-length blurbs",
  "summarising the funding tape",
  "drafting the salary-negotiation crib note",
  "writing the visa-friendly flag rationale",
  "drafting the recruiter outreach template",
  "tightening the cover-letter scaffolding",
  "writing the remote-eligibility note",
  "summarising the tech-stack overlap",
  "drafting the why-skip rationale",
  "writing the senior-IC pitch angle",
  "tightening 7 role headlines",
  "drafting the team-size note",
  "writing the company-stage paragraph",
  "summarising 4 GitHub release notes",
  "drafting the relocation summary",
  "writing the leadership-pedigree blurb",
  "tightening the daily-recap intro",
  "drafting the long-shot pick rationale",
  "writing the burnout-risk note",
  "summarising the hybrid-policy clause",
];

const WRITER_RU: readonly string[] = [
  "пишет утренний дайджест",
  "сводит 3-строчное обоснование на роль",
  "сжимает 6 описаний в один питч",
  "правит вчерашнее резюме",
  "пишет сводку по comp",
  "оформляет 4 вежливых отказа",
  "пишет абзац company-fit",
  "выбирает топ-3 на сегодня",
  "полирует ежедневный дайджест",
  "оформляет why-this-role",
  "вычищает жаргон из 8 описаний",
  "пишет founder-fit одной строкой",
  "сводит 5 elevator-питчей",
  "оформляет funding-сводку",
  "пишет шпаргалку по торгу зарплаты",
  "обосновывает viza-friendly флаг",
  "оформляет шаблон письма рекрутёру",
  "правит каркас cover letter",
  "пишет note по remote-eligibility",
  "сводит overlap по стэку",
  "оформляет why-skip",
  "пишет угол под senior-IC",
  "правит 7 заголовков ролей",
  "оформляет note по размеру команды",
  "пишет абзац о стадии компании",
  "сводит 4 release notes GitHub",
  "оформляет сводку по релокации",
  "пишет блерб по пединри лидов",
  "правит интро дайджеста",
  "оформляет рацио для long-shot",
  "пишет note по burnout-риску",
  "сводит пункт о hybrid-policy",
];

// --------------------------------------------------------------------------- //
// Reviewer — cross-checking, citing, sanity-gating before publish.
// --------------------------------------------------------------------------- //

const REVIEWER_EN: readonly string[] = [
  "cross-checking 9 citations",
  "verifying 4 careers-page links",
  "sanity-checking 11 comp ranges",
  "auditing 6 role descriptions for hallucinations",
  "confirming 5 location strings",
  "double-reading the morning briefing",
  "verifying 7 ATS-side job IDs",
  "checking 3 founder profile URLs",
  "auditing the rationale for each top pick",
  "confirming 8 visa-friendly flags",
  "sanity-gating the daily digest",
  "verifying 4 GitHub-release dates",
  "cross-checking 6 funding amounts",
  "auditing 9 deduped reposts",
  "confirming 5 remote-eligibility flags",
  "verifying 7 LinkedIn handles",
  "double-checking the comp summary",
  "auditing 3 recruiter-outreach drafts",
  "confirming 11 role-title spellings",
  "verifying 4 application URLs",
  "sanity-checking the skip-list",
  "auditing 6 hybrid-policy quotes",
  "confirming 8 timezone tags",
  "verifying the long-shot pick",
  "cross-checking 5 founder bios",
  "auditing 9 stale-signal verdicts",
  "confirming 4 relocation notes",
  "verifying 7 tech-stack matches",
  "double-reading the why-skip notes",
  "auditing the burnout-risk paragraph",
  "confirming 3 stealth-role mentions",
  "verifying 6 ATS adapter outputs",
];

const REVIEWER_RU: readonly string[] = [
  "сверяет 9 цитат",
  "верифицирует 4 ссылки на вакансии",
  "проверяет 11 comp-диапазонов",
  "аудит 6 описаний на галлюцинации",
  "подтверждает 5 локаций",
  "перечитывает утренний дайджест",
  "верифицирует 7 ATS job-id",
  "проверяет 3 ссылки фаундеров",
  "аудит обоснования топ-пиков",
  "подтверждает 8 виза-флагов",
  "финальный gate дайджеста",
  "сверяет 4 даты релизов GitHub",
  "сверяет 6 сумм раундов",
  "аудит 9 дедупленных репостов",
  "подтверждает 5 remote-флагов",
  "верифицирует 7 LinkedIn-ручек",
  "перепроверяет comp-сводку",
  "аудит 3 драфтов писем",
  "подтверждает 11 написаний должностей",
  "верифицирует 4 apply-url",
  "проверяет skip-list",
  "аудит 6 цитат hybrid-policy",
  "подтверждает 8 таймзон-тегов",
  "верифицирует long-shot пик",
  "сверяет 5 биографий фаундеров",
  "аудит 9 вердиктов по stale-сигналам",
  "подтверждает 4 note по релокации",
  "верифицирует 7 матчей по стэку",
  "перечитывает why-skip note",
  "аудит абзаца про burnout-риск",
  "подтверждает 3 стелс-упоминания",
  "верифицирует 6 ATS-выходов",
];

// --------------------------------------------------------------------------- //
// Public surface — single map keyed by role + locale.
// --------------------------------------------------------------------------- //

export const NARRATION_CATALOGUE: Record<
  AgentRole,
  Record<Locale, readonly string[]>
> = {
  researcher: { en: RESEARCHER_EN, ru: RESEARCHER_RU },
  analyst: { en: ANALYST_EN, ru: ANALYST_RU },
  writer: { en: WRITER_EN, ru: WRITER_RU },
  reviewer: { en: REVIEWER_EN, ru: REVIEWER_RU },
};

/** Per-role catalogue size. Tests pin the floor so a future trim
 *  can't quietly drop us below the casino-loop threshold. */
export function catalogueSize(role: AgentRole, locale: Locale): number {
  return NARRATION_CATALOGUE[role][locale].length;
}
