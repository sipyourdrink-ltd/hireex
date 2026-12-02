/* Tree view of `agent_companies` rows, sorted by hiring_probability DESC.
 *
 *  Each row is collapsible: the body lazy-fetches `/agent/companies/
 *  {id}/jobs` via `useAgentCompanyJobs`. Status pills carry the four
 *  job-posting lifecycle colours so dormant companies don't camouflage
 *  inside the tracked majority. */
"use client";

import { ChevronDown, ChevronRight, ExternalLink } from "lucide-react";
import { useMemo, useState } from "react";

import { Badge } from "@/components/ui/badge";
import { useAgentCompanyJobs } from "@/hooks/agent/useAgentCompanies";
import { cn } from "@/lib/utils";
import type {
  CompanyDTO,
  CompanyStatus,
  JobPostingDTO,
  JobPostingStatus,
} from "@/lib/agent/types";

const STATUS_VARIANT: Record<
  CompanyStatus,
  "default" | "secondary" | "destructive" | "outline"
> = {
  tracked: "default",
  dormant: "secondary",
  dead: "destructive",
};

const POSTING_STATUS_CLASS: Record<JobPostingStatus, string> = {
  live: "bg-emerald-500/15 text-emerald-700 dark:text-emerald-400",
  stale: "bg-amber-500/15 text-amber-700 dark:text-amber-400",
  closed: "bg-muted text-muted-foreground",
  "404": "bg-rose-500/15 text-rose-700 dark:text-rose-400",
};

export interface CompanyTreeProps {
  companies: CompanyDTO[];
}

function pickCompanyId(c: CompanyDTO): number | null {
  if (typeof c.id === "number") return c.id;
  return null;
}

export function CompanyTree({ companies }: CompanyTreeProps) {
  const sorted = useMemo(
    () =>
      [...companies].sort(
        (a, b) => (b.hiring_probability ?? 0) - (a.hiring_probability ?? 0),
      ),
    [companies],
  );

  if (sorted.length === 0) {
    return (
      <div className="rounded-md border border-dashed border-border p-6 text-center text-sm text-muted-foreground">
        No companies yet. The agent will populate this list once it discovers
        at least one career page.
      </div>
    );
  }

  return (
    <ul className="grid gap-1">
      {sorted.map((c, idx) => (
        <CompanyRow key={c.uuid ?? c.id ?? `${c.domain}-${idx}`} company={c} />
      ))}
    </ul>
  );
}

function CompanyRow({ company }: { company: CompanyDTO }) {
  const [open, setOpen] = useState(false);
  const companyId = pickCompanyId(company);
  const { data, isPending, isError } = useAgentCompanyJobs(
    open ? companyId : null,
  );
  const probability = Math.round((company.hiring_probability ?? 0) * 100);

  return (
    <li className="rounded-md border border-border bg-card">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className="flex w-full min-h-[44px] flex-wrap items-center gap-2 px-3 py-2 text-left text-sm hover:bg-muted/40 sm:flex-nowrap sm:gap-3"
        aria-expanded={open}
      >
        {open ? (
          <ChevronDown className="size-4 shrink-0 text-muted-foreground" />
        ) : (
          <ChevronRight className="size-4 shrink-0 text-muted-foreground" />
        )}
        <span className="min-w-0 flex-1 truncate font-medium">
          {company.name_canonical}
        </span>
        <span className="hidden font-mono text-[11px] text-muted-foreground sm:inline">
          {company.domain}
        </span>
        <Badge variant={STATUS_VARIANT[company.status]} className="capitalize">
          {company.status}
        </Badge>
        <span
          title="Hiring probability"
          className="font-mono text-[11px] tabular-nums text-muted-foreground"
        >
          {probability}%
        </span>
      </button>
      {open && (
        <div className="border-t border-border px-3 py-2">
          {companyId == null ? (
            <p className="text-xs text-muted-foreground">
              No company id available — cannot fetch postings.
            </p>
          ) : isPending ? (
            <p className="text-xs text-muted-foreground">Loading postings…</p>
          ) : isError ? (
            <p className="text-xs text-destructive">
              Failed to load job postings.
            </p>
          ) : data && data.items.length > 0 ? (
            <ul className="grid gap-1">
              {data.items.map((j) => (
                <JobRow key={j.uuid ?? j.id ?? j.external_id} job={j} />
              ))}
            </ul>
          ) : (
            <p className="text-xs text-muted-foreground">
              No postings tracked yet.
            </p>
          )}
        </div>
      )}
    </li>
  );
}

function JobRow({ job }: { job: JobPostingDTO }) {
  const status: JobPostingStatus = job.status ?? "live";
  return (
    <li className="flex items-center gap-3 rounded-sm px-1 py-1 text-xs hover:bg-muted/40">
      <span
        className={cn(
          "rounded px-1.5 py-0.5 font-mono text-[10px] uppercase",
          POSTING_STATUS_CLASS[status],
        )}
      >
        {status}
      </span>
      <span className="flex-1 truncate">{job.role_title}</span>
      {job.role_location && (
        <span className="hidden text-muted-foreground sm:inline">
          {job.role_location}
        </span>
      )}
      {job.apply_url && (
        <a
          href={job.apply_url}
          target="_blank"
          rel="noreferrer noopener"
          className="inline-flex items-center gap-1 text-muted-foreground hover:text-foreground"
        >
          <ExternalLink className="size-3" />
        </a>
      )}
    </li>
  );
}
