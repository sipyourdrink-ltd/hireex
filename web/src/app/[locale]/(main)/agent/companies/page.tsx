/* Companies subsection — tree view with status filter chips. */
"use client";

import { useState } from "react";

import { CompanyTree } from "@/components/agent/CompanyTree";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { useAgentCompanies } from "@/hooks/agent/useAgentCompanies";
import { cn } from "@/lib/utils";
import type { CompanyStatus } from "@/lib/agent/types";

const STATUSES: ReadonlyArray<{ value: CompanyStatus | null; label: string }> =
  [
    { value: null, label: "All" },
    { value: "tracked", label: "Tracked" },
    { value: "dormant", label: "Dormant" },
    { value: "dead", label: "Dead" },
  ] as const;

export default function AgentCompaniesPage() {
  const [status, setStatus] = useState<CompanyStatus | null>(null);
  const { data, isPending, isError, refetch } = useAgentCompanies({ status });

  return (
    <div className="grid gap-3">
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-xs uppercase tracking-wide text-muted-foreground">
          Status
        </span>
        {STATUSES.map((s) => {
          const active = s.value === status;
          return (
            <button
              key={s.label}
              type="button"
              onClick={() => setStatus(s.value)}
              className={cn(
                "min-h-[44px] rounded-md border px-3 py-2 text-xs sm:min-h-0 sm:px-2.5 sm:py-1",
                active
                  ? "border-foreground bg-foreground text-background"
                  : "border-border text-muted-foreground hover:text-foreground",
              )}
            >
              {s.label}
            </button>
          );
        })}
        <span className="ml-auto flex items-center gap-2 text-xs text-muted-foreground">
          <Badge variant="outline">{data?.total ?? 0} total</Badge>
          <Button
            size="sm"
            variant="ghost"
            onClick={() => refetch()}
            className="min-h-[44px] sm:min-h-0"
          >
            Refresh
          </Button>
        </span>
      </div>

      {isPending ? (
        <p className="text-xs text-muted-foreground">Loading companies…</p>
      ) : isError ? (
        <p className="text-xs text-destructive">Failed to load companies.</p>
      ) : (
        <CompanyTree companies={data?.items ?? []} />
      )}
    </div>
  );
}
