import type { JobPostingDTO, PublicJobCard } from "../../lib/jobs-api";
import type { EvidenceLink, Requirement } from "../../lib/job-evidence";

export const ownerId = "00000000-0000-4000-8000-000000000001";
export const runId = "00000000-0000-4000-8000-000000000009";
export const date = "2026-12-01T09:00:00Z";
export const posting: JobPostingDTO = {
  id: "sample-platform", title: "Platform Engineer / מהנדסת תשתיות", company: "Демо · Example",
  source: "greenhouse", attribution: "Synthetic hiring team", source_job_id: null,
  url: "https://example.test/jobs/platform", location: "חיפה / Haifa", work_type: "hybrid",
  salary_min: 40000, salary_max: 49000, salary_currency: "ILS", salary_period: "month",
  keywords: ["Python","Postgres"], description: "Требуется Python. פיתוח API. Contact hiring@example.test.",
  posted_at: date, collected_at: date, first_seen_at: date, last_seen_at: date,
  score: 97, action: "applied", archived: false, duplicate: null,
};
export const requirement: Requirement = { id: "python", version: "v1", label: "Python / פייתון", evidence_ids: ["proof"] };
export const evidence: EvidenceLink = {
  id: "proof", revision: 1, requirement_id: requirement.id, requirement_version: requirement.version,
  requirement_label: requirement.label, profile_version: 2, source_type: "work_sample", attribution: "self_report",
  source_label: "Portfolio / תיק עבודות", excerpt: "Проверка Python — תיעוד — audit@example.test",
  source_date: "2026-12-01", verification_status: "unverified", gap: "External evaluation pending", next_action: "Review sample",
  review_reasons: ["source_edited"],
};

export const conflictingRegion: PublicJobCard = {
  status: "open", last_checked: date, fields: { hiring_region: "US only" },
  conflicts: { hiring_region: ["Remote worldwide", "US only"] },
  sources: [
    { field: "hiring_region", quote: "US only", source: posting.url, observed_at: date, kind: "employer", fresh: true },
    { field: "hiring_region", quote: "Remote worldwide", source: "https://mirror.example.test/jobs/platform", observed_at: date, kind: "syndicated", fresh: true },
  ],
};

export const employerRegion: PublicJobCard = {
  ...conflictingRegion,
  conflicts: {},
  sources: conflictingRegion.sources.filter((source) => source.kind === "employer"),
};
