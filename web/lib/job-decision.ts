import type { JobDrawerDetails } from "@/components/job-drawer";
import type { EvidenceSnapshot } from "@/lib/job-evidence";
import type { JobPostingDTO, PublicJobCard } from "@/lib/jobs-api";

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

function changedHiringRegion(job: JobPostingDTO, details: JobDrawerDetails | null, card: PublicJobCard): string | null {
  const region = card.fields.hiring_region?.trim();
  if (!region || /^(?:remote[ ,:–—-]+worldwide|worldwide(?: remote)?)$/i.test(region)) return null;
  const employer = card.sources.find((row) => row.field === "hiring_region" && row.fresh && row.kind === "employer");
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
      const claims = publicCheck.conflicts[field] ?? [];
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
  if (!job.location?.trim() || /^(?:remote|удал[её]нно|מרחוק)$/iu.test(job.location.trim())) {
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

/** Compare against the selected posting and original search before offering adjacent roles. */
export function relevantRoles(job: JobPostingDTO, pool: JobPostingDTO[], query?: string | null, widen = false) {
  const original = terms(query || job.title);
  const skills = terms(job.keywords.join(" "));
  return pool.filter((row) => {
    if (row.id === job.id) return false;
    const candidate = terms(row.title);
    const aligned = [...original].some((word) => candidate.has(word));
    const shared = [...terms(row.keywords.join(" "))].filter((word) => skills.has(word));
    return aligned || (shared.length >= 2 && (widen || !query));
  }).slice(0, 5);
}
