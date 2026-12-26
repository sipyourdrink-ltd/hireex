import type { JobDrawerDetails } from "@/components/job-drawer";
import type { EvidenceSnapshot } from "@/lib/job-evidence";
import type { JobFilter, JobPostingDTO, PublicJobCard } from "@/lib/jobs-api";

const sourceQuestions = [
  ["status", "availability"],
  ["work_authorization", "authorization"],
  ["hiring_region", "location"],
  ["work_mode", "workMode"],
  ["salary", "currentPay"],
] as const;

export type DecisionQuestion = "requirement" | "pay" | "evidence" | "preference" | "review" | "regionEligibility" | (typeof sourceQuestions)[number][1];
export type Decision = {
  question: DecisionQuestion;
  subject: string | null;
  sourceField?: (typeof sourceQuestions)[number][0];
};

export function isBareRemote(value?: string | null) {
  return /^(?:remote|удал[её]нно|מרחוק)$/iu.test(value?.trim() ?? "");
}

export function conflictClaims(card: PublicJobCard, field: string) {
  const claims = card.conflicts[field] ?? [];
  if (field !== "hiring_region") return claims;
  // Older cards can use "Remote" for both a bare label and a qualified quote.
  const rows = card.sources.filter((row) => row.fresh && row.field === field);
  return [...new Set(claims.flatMap((value) => {
    if (!isBareRemote(value)) return [value];
    const matches = rows.filter((row) => "value" in row
      ? row.value === value : row.quote.toLowerCase().includes(value.toLowerCase()));
    return matches.length ? matches.filter((row) => !isBareRemote(row.quote)).map((row) => row.quote) : [value];
  }))];
}

function changedHiringRegion(job: JobPostingDTO, details: JobDrawerDetails | null, card: PublicJobCard): string | null {
  const region = card.fields.hiring_region?.trim();
  if (!region || isBareRemote(region) || /^(?:remote[ ,:–—-]+worldwide|worldwide(?: remote)?)$/i.test(region)) return null;
  const employer = card.sources.find((row) =>
    row.field === "hiring_region" && row.fresh && row.kind === "employer" && !isBareRemote(row.quote));
  if (!employer) return null;

  const literal = region.toLowerCase();
  const sourceQuote = employer.quote.trim().toLowerCase();
  const cited = details?.evidence.some(({ source, quote }) => {
    const saved = quote.trim().toLowerCase();
    return source === "posting" && (saved === literal || saved === sourceQuote);
  });
  const newerThanScore = details?.evaluated_at && Date.parse(employer.observed_at) > Date.parse(details.evaluated_at);
  return !cited && (job.location?.trim().toLowerCase() !== literal || newerThanScore) ? region : null;
}

export function jobDecision(
  job: JobPostingDTO, details: JobDrawerDetails | null, waived: ReadonlySet<string> = new Set(),
  linked?: EvidenceSnapshot | null, publicCheck?: PublicJobCard | null,
): Decision {
  if (publicCheck) {
    for (const [field, question] of sourceQuestions) {
      const claims = conflictClaims(publicCheck, field);
      if (claims.length > 1 || (field === "status" && publicCheck.status === "closed")) {
        return { question, subject: claims.join(" / ") || null, sourceField: field };
      }
    }
    const region = changedHiringRegion(job, details, publicCheck);
    if (region) return { question: "regionEligibility", subject: region, sourceField: "hiring_region" };
  }
  const criteria = details?.criteria ?? [];
  const eligibility = /location|residen|work authori|visa|местополож|разрешени.*работ|мקום|מיקום|אישור עבודה/iu;
  const requires = criteria.find((c) => c.kind === "requirement" && c.met === false && eligibility.test(c.label))
    ?? criteria.find((c) => c.kind === "requirement" && c.met === false)
    ?? criteria.find((c) => c.kind === "requirement" && c.met === null);
  if (requires) return { question: "requirement", subject: requires.label };
  if (details?.missing_requirements?.[0]) return { question: "requirement", subject: details.missing_requirements[0] };
  if ((job.salary_min != null || job.salary_max != null) && (!job.salary_period || !job.salary_currency)) {
    return { question: "pay", subject: null };
  }
  if (!job.location?.trim() || isBareRemote(job.location)) {
    return { question: "location", subject: null };
  }
  const gap = linked?.requirements.find((req) => !linked.links.some((link) =>
    link.requirement_id === req.id && link.requirement_version === req.version && link.verification_status === "verified" &&
    link.review_reasons.length === 0 && !link.gap.trim()));
  if (gap) {
    const finding = linked?.links.find((link) => link.requirement_id === gap.id && link.next_action.trim());
    return { question: "evidence", subject: finding?.next_action ?? gap.label };
  }
  const preference = criteria.find((c) => c.kind === "preference" && c.met !== true && !waived.has(c.key));
  if (preference) return { question: "preference", subject: preference.label };
  const unknown = criteria.find((c) => c.met === null && !waived.has(c.key));
  if (unknown || (!details?.evidence?.some((entry) => entry.quote.trim()) && !linked?.links.some((entry) => entry.verification_status === "verified" && !entry.review_reasons.length))) {
    return { question: "evidence", subject: unknown?.label ?? null };
  }
  return { question: "review", subject: null };
}

const GENERIC = new Set(["senior", "junior", "lead", "staff", "engineer", "developer", "manager", "specialist", "the", "and"]);
function terms(value: string): Set<string> {
  return new Set(value.toLowerCase().split(/[^\p{L}\p{N}+#]+/u).filter((word) => word.length > 1 && !GENERIC.has(word)));
}

export const COMPARISON_POOL_SIZE = 50;
const COMPARISON_CARD_LIMIT = 5;

function roleMatcher(job: JobPostingDTO, query?: string | null, widen = false) {
  const original = terms(query?.trim() || job.title);
  const skills = terms(job.keywords.join(" "));
  return (row: JobPostingDTO) => {
    if (row.id === job.id || row.closed) return false;
    const candidate = terms(row.title);
    if ([...original].some((word) => candidate.has(word))) return true;
    return widen && [...terms(row.keywords.join(" "))].filter((word) => skills.has(word)).length >= 2;
  };
}

/** Compare against the selected posting and original search before offering adjacent roles. */
export function relevantRoles(job: JobPostingDTO, pool: JobPostingDTO[], query?: string | null, widen = false) {
  return pool.filter(roleMatcher(job, query, widen)).slice(0, COMPARISON_CARD_LIMIT);
}

const UNKNOWN_EMPLOYERS = new Set([
  "", "-", "—", "n/a", "unknown", "unknown employer", "confidential", "confidential company",
  "anonymous", "undisclosed", "not disclosed", "company not disclosed",
  "неизвестно", "работодатель неизвестен", "компания скрыта", "конфиденциально",
  "לא ידוע", "מעסיק לא ידוע", "חסוי", "חברה חסויה",
]);

function foldEmployerCase(character: string): string {
  // Match the default, language-independent folds used by domain.jobs.identity_text.
  if (character === "\u0131") return character; // Dotless i is a separate letter.
  if (/\p{Script=Cherokee}/u.test(character)) return character.toUpperCase();
  // Work per code point so that, for example, both forms of Greek sigma fold alike.
  return character.toLowerCase().toUpperCase().toLowerCase();
}

function employerLabel(job: JobPostingDTO) {
  const label = Array.from(job.company.normalize("NFKC"), foldEmployerCase).join("")
    .replace(/[\p{White_Space}\u001c-\u001f]+/gu, " ").trim();
  // Both Airtable import paths use this label when the employer field is blank.
  if (job.source === "airtable" && label === "airtable") return null;
  return UNKNOWN_EMPLOYERS.has(label) ? null : label;
}

function duplicateGroupLookup(postings: readonly JobPostingDTO[]) {
  const groups = new Map<string, Set<string>>();
  for (const row of postings) {
    const id = `id:${row.id}`;
    const keys = [id];
    if (row.duplicate?.duplicate_of) keys.push(`id:${row.duplicate.duplicate_of}`);
    if (row.url) keys.push(`url:${row.url}`);
    if (row.source_job_id) keys.push(`source:${JSON.stringify([row.source, row.source_job_id])}`);

    // Merge all connected keys even when this posting will be filtered out.
    const group = new Set(keys.flatMap((key) => [...(groups.get(key) ?? [key])]));
    for (const key of group) groups.set(key, group);
  }
  return (id: string) => groups.get(`id:${id}`);
}

function outsideDates(value: string | null, from?: string | null, to?: string | null) {
  const date = Date.parse(value ?? "");
  return Number.isFinite(date) && ((from != null && date < Date.parse(from)) || (to != null && date > Date.parse(to)));
}

function conflictsWithFilters(row: JobPostingDTO, filter: JobFilter) {
  const location = row.location?.trim().toLowerCase();
  const filterLocation = filter.location?.trim().toLowerCase();
  const genericLocation = isBareRemote(location);
  return (filter.action != null && row.action !== filter.action) ||
    (filter.archived != null && row.archived !== filter.archived) ||
    (filter.source != null && row.source !== filter.source) ||
    (filter.company != null && !row.company.toLowerCase().includes(filter.company.toLowerCase())) ||
    (filter.work_type != null && row.work_type != null && row.work_type !== filter.work_type) ||
    (filterLocation != null && location != null && location !== "" && !genericLocation && !location.includes(filterLocation)) ||
    (row.score != null && filter.min_score != null && row.score < filter.min_score) ||
    (row.score != null && filter.max_score != null && row.score > filter.max_score) ||
    outsideDates(row.posted_at, filter.posted_from, filter.posted_to) ||
    outsideDates(row.collected_at, filter.collected_from, filter.collected_to);
}

/** Compare the original result pool. Only role relevance can widen locally. */
export function similarJobsAtOtherEmployers(
  job: JobPostingDTO, pool: readonly JobPostingDTO[], filter: JobFilter = {}, widen = false,
) {
  const selectedEmployer = employerLabel(job);
  if (!selectedEmployer) return [];
  const candidates = pool.slice(0, COMPARISON_POOL_SIZE);
  const groupFor = duplicateGroupLookup([job, ...candidates]);
  const seen = new Set([groupFor(job.id)]);
  const matchesRole = roleMatcher(job, filter.q ?? filter.role, widen);
  const results: JobPostingDTO[] = [];
  for (const row of candidates) {
    const employer = employerLabel(row);
    if (!employer || employer === selectedEmployer || !matchesRole(row) || conflictsWithFilters(row, filter)) continue;
    const group = groupFor(row.id);
    if (seen.has(group)) continue;
    seen.add(group);
    results.push(row);
    if (results.length === COMPARISON_CARD_LIMIT) break;
  }
  return results;
}
