/* Agent Overview — landing page for `/agent`.
 *
 *  Upper band: StatusCard + three BudgetBars seeded from the last tick
 *  report (ceilings are session-level placeholders until the API
 *  exposes a live `BudgetCounters` snapshot).
 *  Lower band: `<DiscoveryDag />`, a live ReactFlow + framer-motion
 *  visualisation of the discovery pipeline. Particles on the edges
 *  map 1:1 to audit-log events; node dots pulse at 0.15 Hz idle,
 *  0.6 Hz running, monochrome when paused.
 *  Everything below the status/budget strip flex-grows so the DAG
 *  fills the viewport below the fold. */
"use client";

import { Bot } from "lucide-react";
import { useRouter } from "next/navigation";

import { BudgetBar } from "@/components/agent/BudgetBar";
import { StatusCard } from "@/components/agent/StatusCard";
import { ToolStatusBlock } from "@/components/agent/ToolStatusBlock";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { useAgentStatus } from "@/hooks/agent/useAgentStatus";
import { AgentApiError } from "@/lib/agent/api";
import { OVERVIEW_EXPLAINER } from "@/lib/agent-ui-strings";

import { DiscoveryDag } from "./_components/discovery-dag/discovery-dag";

const TOKENS_CEILING = 5_000;
const HTTP_CEILING = 500;
const WALL_CEILING = 600;

function AgentErrorBanner({ error }: { error: unknown }) {
  const router = useRouter();
  const apiErr = error instanceof AgentApiError ? error : null;
  const status = apiErr?.status ?? 0;

  if (status === 401 || status === 403) {
    // Session expired — bounce to login.
    router.replace("/login");
    return null;
  }

  const msg =
    status >= 500
      ? `Backend agent service is degraded — operations limited; admin-side has been notified. (${status})`
      : apiErr
        ? `${apiErr.detail} (HTTP ${status})`
        : "Failed to load agent status. Make sure the FastAPI backend is up.";

  return (
    <div className="rounded-md border border-destructive/40 bg-destructive/5 p-4 text-sm text-destructive">
      {msg}
    </div>
  );
}

export default function AgentOverviewPage() {
  const { data, isPending, isError, error } = useAgentStatus();

  if (isPending) {
    return (
      <div className="flex items-center gap-2 text-sm text-muted-foreground">
        <Bot className="size-4 animate-pulse" />
        Loading agent status…
      </div>
    );
  }

  if (isError) {
    return <AgentErrorBanner error={error} />;
  }

  // Valid zero-state: the agent has never run or the worker is idle.
  if (!data) {
    return (
      <div className="rounded-md border border-muted p-4 text-sm text-muted-foreground">
        No agent runs yet — Start to enqueue.
      </div>
    );
  }

  const tick = data.last_tick_report;
  const tickDurationSeconds = tick
    ? Math.max(
        0,
        Math.floor(
          (Date.parse(tick.ended_at) - Date.parse(tick.started_at)) / 1000,
        ),
      )
    : 0;

  return (
    <div className="flex min-h-[calc(100vh-12rem)] flex-col gap-4">
      <StatusCard status={data} />
      <Card className="gap-2 py-4">
        <CardHeader className="px-5 pb-0">
          <CardTitle className="text-sm font-semibold">
            {OVERVIEW_EXPLAINER.title}
          </CardTitle>
        </CardHeader>
        <CardContent className="px-5">
          <p className="text-xs leading-relaxed text-muted-foreground">
            {OVERVIEW_EXPLAINER.body}
          </p>
        </CardContent>
      </Card>
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
        <BudgetBar
          label="Tokens (last tick)"
          spent={tick?.tokens_spent ?? 0}
          ceiling={TOKENS_CEILING}
          unit="tok"
        />
        <BudgetBar
          label="HTTP calls (last tick)"
          spent={tick?.http_calls ?? 0}
          ceiling={HTTP_CEILING}
        />
        <BudgetBar
          label="Wall (last tick)"
          spent={tickDurationSeconds}
          ceiling={WALL_CEILING}
          unit="s"
        />
      </div>
      <ToolStatusBlock />
      <section className="flex flex-1 flex-col" aria-label="Discovery pipeline">
        <DiscoveryDag />
      </section>
    </div>
  );
}
