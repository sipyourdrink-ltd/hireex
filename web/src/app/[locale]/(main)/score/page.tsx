/* Score page — multi-tenant aware (MT-42).
 *
 * Admins get the global `ProcPage` (process-level singleton, SIGTERM
 * controls). Regular users get a per-user "Today's scoring run" panel
 * sourced from `GET /agent/runs` — the RQ-backed surface that is
 * correctly scoped to the caller's `user_id`. */
"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { toast } from "sonner";

import { ProcPage } from "@/app/[locale]/(main)/_components/proc-page";
// MT-954: WOW-fishka — four agent role tiles cycling micro-narration
// above the scoring run panel; replaces the legacy "Pipeline paused"
// banner. Honesty-gated to a "last activity" line when agent_runs has
// been stale ≥24h. Per-user feature-flag rollback via localStorage.
import { AgentStrip } from "@/app/[locale]/(main)/score/_components/agent-strip";
// MT-567: surface the rolling 30d cost-subsidy delta as a once-per-day
// toast on the score surface — gated client-side via localStorage.
import { CostReceiptToast } from "@/components/billing/cost-receipt-toast";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { type AgentRunRow, listRuns, stopAgent } from "@/lib/agent/api";
import { getMyPreferences } from "@/lib/api";
import { useCurrentUser } from "@/lib/auth";

import { ActiveFiltersStrip } from "./_components/active-filters-strip";

// -------------------------------------------------------------------------- //
// Per-user scoring run panel (non-admin users).
// -------------------------------------------------------------------------- //

const STATUS_VARIANT: Record<
  AgentRunRow["status"],
  "default" | "secondary" | "destructive" | "outline"
> = {
  queued: "outline",
  running: "default",
  done: "secondary",
  failed: "destructive",
  cancelled: "outline",
};

function formatTs(iso: string | null): string {
  if (!iso) return "—";
  return new Date(iso).toLocaleTimeString();
}

function UserScoringPanel() {
  const qc = useQueryClient();
  const [stopping, setStopping] = useState<string | null>(null);

  const { data, isPending } = useQuery({
    queryKey: ["agent", "runs", "score"],
    queryFn: () => listRuns(10),
    refetchInterval: 3_000,
  });

  // Batch W: surface the persisted score knobs above the run list so the
  // user knows what's filtering their feed without bouncing to /settings.
  const { data: preferences } = useQuery({
    queryKey: ["me", "preferences"],
    queryFn: getMyPreferences,
    staleTime: 30_000,
  });

  const stopMutation = useMutation({
    mutationFn: stopAgent,
    onMutate: (runId: string) => setStopping(runId),
    onSettled: () => {
      setStopping(null);
      void qc.invalidateQueries({ queryKey: ["agent", "runs", "score"] });
    },
    onError: (err: unknown) =>
      toast.error(err instanceof Error ? err.message : "Stop failed"),
  });

  if (isPending) {
    return (
      <p className="text-xs text-muted-foreground">Loading scoring runs…</p>
    );
  }

  const runs = data?.items ?? [];
  const active = runs.find(
    (r) => r.status === "queued" || r.status === "running",
  );

  return (
    <div className="grid gap-4">
      <ActiveFiltersStrip preferences={preferences} />
      <header className="flex flex-wrap items-center gap-x-3 gap-y-2">
        <h1 className="text-lg font-semibold">Today&#39;s scoring run</h1>
        {active ? (
          <>
            <Badge variant={STATUS_VARIANT[active.status]}>
              {active.status}
            </Badge>
            <span className="text-xs text-muted-foreground">
              run {active.id.slice(0, 8)} · started{" "}
              {formatTs(active.started_at ?? active.created_at)}
            </span>
            <Button
              size="sm"
              variant="outline"
              disabled={stopping === active.id || stopMutation.isPending}
              onClick={() => stopMutation.mutate(active.id)}
            >
              {stopping === active.id ? "Stopping…" : "Stop"}
            </Button>
          </>
        ) : (
          <span className="text-sm text-muted-foreground">
            No active scoring run
          </span>
        )}
      </header>

      {runs.length > 0 && (
        <table className="w-full text-xs">
          <thead>
            <tr className="text-left text-muted-foreground">
              <th className="pb-1 pr-3 font-medium">Run ID</th>
              <th className="pb-1 pr-3 font-medium">Status</th>
              <th className="pb-1 pr-3 font-medium">Started</th>
              <th className="pb-1 font-medium">Finished</th>
            </tr>
          </thead>
          <tbody>
            {runs.map((r) => (
              <tr key={r.id} className="border-t">
                <td className="py-1 pr-3 font-mono">{r.id.slice(0, 8)}</td>
                <td className="py-1 pr-3">
                  <Badge variant={STATUS_VARIANT[r.status]}>{r.status}</Badge>
                </td>
                <td className="py-1 pr-3">
                  {formatTs(r.started_at ?? r.created_at)}
                </td>
                <td className="py-1">{formatTs(r.finished_at)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}

// -------------------------------------------------------------------------- //
// Page root — gate on is_admin.
// -------------------------------------------------------------------------- //

export default function ScorePage() {
  const { user, isLoading } = useCurrentUser();

  if (isLoading) return null;

  // Admins retain full access to the global ProcPage (SIGTERM surface).
  if (user?.is_admin) return <ProcPage name="score" />;

  // Regular Pro/Plus users see only their own scoring runs.
  return (
    <div className="grid gap-5">
      <AgentStrip />
      <UserScoringPanel />
      <CostReceiptToast />
    </div>
  );
}
