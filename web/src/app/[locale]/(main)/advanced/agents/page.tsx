/* MT-10 / MT-42 — Advanced / Agents.
 *
 * Degradation-safe: when the api-worker is down (MT-34) the page still
 * renders the `agent_runs` table (read directly from Postgres through
 * FastAPI — no worker required). Only the live-control surface is gated
 * on a healthy agent status; data reads are always available.
 *
 * Error taxonomy (AgentApiError.status):
 *   401/403 → session expired → redirect to /login.
 *   5xx     → backend degraded → show degraded banner + available data.
 *   other   → show the upstream code + detail string.
 */
"use client";

import { useQuery } from "@tanstack/react-query";
import { useRouter } from "next/navigation";

import AgentOverviewPage from "@/app/[locale]/(main)/agent/overview/page";
import { AdvancedFence } from "@/app/[locale]/(main)/advanced/_components/advanced-fence";
import { Badge } from "@/components/ui/badge";
import { AgentApiError, type AgentRunRow, listRuns } from "@/lib/agent/api";
import { useAgentStatus } from "@/hooks/agent/useAgentStatus";

// -------------------------------------------------------------------------- //
// Runs table — sourced directly from /agent/runs (no worker dep).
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

function RunsTable() {
  const { data, isPending } = useQuery({
    queryKey: ["agent", "runs", "advanced"],
    queryFn: () => listRuns(20),
    refetchInterval: 5_000,
  });

  if (isPending) {
    return (
      <p className="text-xs text-muted-foreground">Loading agent runs…</p>
    );
  }

  const runs = data?.items ?? [];
  if (runs.length === 0) {
    return (
      <p className="text-sm text-muted-foreground">
        No agent runs yet — Start to enqueue.
      </p>
    );
  }

  return (
    <table className="w-full text-xs">
      <thead>
        <tr className="text-left text-muted-foreground">
          <th className="pb-1 pr-3 font-medium">Run ID</th>
          <th className="pb-1 pr-3 font-medium">Registry</th>
          <th className="pb-1 pr-3 font-medium">Status</th>
          <th className="pb-1 pr-3 font-medium">Started</th>
          <th className="pb-1 font-medium">Finished</th>
        </tr>
      </thead>
      <tbody>
        {runs.map((r) => (
          <tr key={r.id} className="border-t">
            <td className="py-1 pr-3 font-mono">{r.id.slice(0, 8)}</td>
            <td className="py-1 pr-3 text-muted-foreground">
              {r.registry_name}
            </td>
            <td className="py-1 pr-3">
              <Badge variant={STATUS_VARIANT[r.status]}>{r.status}</Badge>
            </td>
            <td className="py-1 pr-3">
              {r.started_at ? new Date(r.started_at).toLocaleTimeString() : "—"}
            </td>
            <td className="py-1">
              {r.finished_at
                ? new Date(r.finished_at).toLocaleTimeString()
                : "—"}
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

// -------------------------------------------------------------------------- //
// Status error banner — differentiates 401/403/5xx/other.
// -------------------------------------------------------------------------- //

function StatusErrorBanner({ error }: { error: unknown }) {
  const router = useRouter();
  const apiErr = error instanceof AgentApiError ? error : null;
  const status = apiErr?.status ?? 0;

  if (status === 401 || status === 403) {
    router.replace("/login");
    return null;
  }

  if (status >= 500) {
    return (
      <div className="mb-3 rounded-md border border-amber-400/40 bg-amber-400/5 p-3 text-sm text-amber-700 dark:text-amber-400">
        Backend agent service is degraded — operations limited; admin-side has
        been notified. (HTTP {status}) Showing available run history below.
      </div>
    );
  }

  return (
    <div className="mb-3 rounded-md border border-destructive/40 bg-destructive/5 p-3 text-sm text-destructive">
      {apiErr
        ? `Agent status unavailable: ${apiErr.detail} (HTTP ${status})`
        : "Failed to load agent status. Make sure the FastAPI backend is up."}
    </div>
  );
}

// -------------------------------------------------------------------------- //
// Page body — composes status panel + runs table with graceful degradation.
// -------------------------------------------------------------------------- //

function AgentsPageBody() {
  const { isError, error } = useAgentStatus();

  return (
    <div className="flex flex-col gap-6">
      {/* Status panel — may be unavailable when worker is down. */}
      {isError ? (
        <>
          <StatusErrorBanner error={error} />
          {/* Falls through to show the runs table even when status fails. */}
        </>
      ) : (
        <AgentOverviewPage />
      )}

      {/* Runs table always rendered — reads directly from Postgres. */}
      <section>
        <h2 className="mb-2 text-sm font-semibold">Agent run history</h2>
        <RunsTable />
      </section>
    </div>
  );
}

export default function AdvancedAgentsPage() {
  return (
    <AdvancedFence min="pro">
      <AgentsPageBody />
    </AdvancedFence>
  );
}
