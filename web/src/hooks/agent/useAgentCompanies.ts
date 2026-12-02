/* `GET /agent/companies` + `GET /agent/companies/{id}/jobs` hooks.
 *  The list query honours an optional `status` filter; the per-company
 *  jobs query is keyed by id so React Query caches each expanded row
 *  independently. */
"use client";

import { useQuery } from "@tanstack/react-query";

import { listCompanies, listCompanyJobs } from "@/lib/agent/api";
import type {
  CompanyListResponse,
  CompanyStatus,
  JobPostingListResponse,
} from "@/lib/agent/types";

export interface UseAgentCompaniesOptions {
  status?: CompanyStatus | null;
  limit?: number;
}

export function useAgentCompanies(opts: UseAgentCompaniesOptions = {}) {
  const status = opts.status ?? null;
  const limit = opts.limit ?? 100;
  return useQuery<CompanyListResponse>({
    queryKey: ["agent", "companies", { status, limit }] as const,
    queryFn: () => listCompanies({ status, limit }),
  });
}

export function useAgentCompanyJobs(companyId: number | null) {
  return useQuery<JobPostingListResponse>({
    queryKey: ["agent", "company", companyId, "jobs"] as const,
    queryFn: () => listCompanyJobs(companyId as number),
    enabled: companyId != null,
  });
}
