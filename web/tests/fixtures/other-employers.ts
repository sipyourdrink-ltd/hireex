import type { JobFilter, JobPostingDTO } from "../../lib/jobs-api";
import { posting } from "./review-jobs";

export const comparisonAnchor: JobPostingDTO = {
  ...posting, id: "anchor", title: "Platform Engineer", company: "Synthetic Anchor",
  url: "https://example.test/jobs/anchor", location: "Haifa", work_type: "hybrid",
};

export const comparisonFilter = {
  q: "Platform", location: "Haifa", work_type: "hybrid", action: "applied", archived: false,
  min_score: 80, sort: "posted", direction: "asc",
} satisfies JobFilter;

export function comparisonJob(id: string, company: string, overrides: Partial<JobPostingDTO> = {}): JobPostingDTO {
  return {
    ...comparisonAnchor, id, company, url: `https://example.test/jobs/${id}`, source_job_id: id,
    ...overrides,
  };
}

export const sameEmployerJobs = Array.from({ length: 5 }, (_, index) =>
  comparisonJob(`same-${index + 1}`, "  SYNTHETIC   Anchor ", { title: `Platform Role ${index + 1}` }),
);
export const competitor = comparisonJob("competitor", "Synthetic Competitor", { title: "Platform SRE" });
export const adjacent = comparisonJob("adjacent", "Platform Neighbors", { title: "Analytics Engineer" });
export const comparisonPool = [
  ...sameEmployerJobs,
  competitor,
  comparisonJob("cross-board", "Cross-board Mirror", {
    source: "ashby", duplicate: { duplicate_of: competitor.id, similarity: 0.99 },
  }),
  comparisonJob("missing-employer", " ", { title: "Platform Without Employer" }),
  comparisonJob("confidential", "Confidential", { title: "Platform Confidential" }),
  comparisonJob("location-conflict", "Location Conflict", { location: "US only" }),
  comparisonJob("work-type-conflict", "Work Type Conflict", { work_type: "onsite" }),
  comparisonJob("status-conflict", "Status Conflict", { action: "saved" }),
  comparisonJob("score-conflict", "Score Conflict", { score: 60 }),
  comparisonJob("archive-conflict", "Archive Conflict", { archived: true }),
  comparisonJob("unconfirmed", "Synthetic Unconfirmed", { location: null, work_type: null }),
  adjacent,
];
