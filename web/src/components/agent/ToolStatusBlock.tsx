/* Tools-status block — at-a-glance operational health for each external
 *  tool the agent integrates (T-507).
 *
 *  Today renders one row per configured tool (Tavily). Layout mirrors
 *  the ticket's ASCII mockup:
 *
 *    ┌── Tools status ───────────────────────────────────┐
 *    │ Tavily     ✓ ready   21 calls today   0 errors    │
 *    │            $0.01 today   last call 14 min ago     │
 *    └────────────────────────────────────────────────────┘
 *
 *  Cost is derived client-side from calls × $0.005 (Tavily default-tier
 *  estimate) — a rough approximation kept in a single place so the UI
 *  can advertise "cost today" without a pricing table on the backend.
 *  `last call` is a relative "X min ago" string computed per render
 *  from `metrics.last_called_at`. */
"use client";

import { AlertCircle, Check, Loader2 } from "lucide-react";

import { Card, CardContent } from "@/components/ui/card";
import { useTavilyStatus } from "@/hooks/agent/useTavilyStatus";
import { cn } from "@/lib/utils";

const TAVILY_COST_PER_CALL_USD = 0.005;

function formatCost(calls: number): string {
  const cost = calls * TAVILY_COST_PER_CALL_USD;
  if (cost === 0) return "$0.00";
  if (cost < 0.01) return "<$0.01";
  return `$${cost.toFixed(2)}`;
}

function formatRelativeTs(iso: string | undefined): string {
  if (!iso) return "never";
  const then = Date.parse(iso);
  if (Number.isNaN(then)) return "never";
  const deltaMs = Date.now() - then;
  if (deltaMs < 60_000) return `${Math.floor(deltaMs / 1000)}s ago`;
  if (deltaMs < 3_600_000) return `${Math.floor(deltaMs / 60_000)} min ago`;
  if (deltaMs < 86_400_000) return `${Math.floor(deltaMs / 3_600_000)}h ago`;
  return `${Math.floor(deltaMs / 86_400_000)}d ago`;
}

export function ToolStatusBlock({ className }: { className?: string }) {
  const { data, isPending, isError } = useTavilyStatus();

  return (
    <Card className={cn("py-3", className)} aria-label="Tools status">
      <CardContent className="flex flex-col gap-3 px-4">
        <div className="text-xs font-medium text-foreground">Tools status</div>
        {isPending ? (
          <div className="flex items-center gap-2 text-sm text-muted-foreground">
            <Loader2 className="size-3 animate-spin" />
            Loading tool status…
          </div>
        ) : isError || !data ? (
          <div className="flex items-center gap-2 text-sm text-muted-foreground">
            <AlertCircle className="size-3" />
            Unable to read `/agent/tools/tavily/metrics`.
          </div>
        ) : (
          <TavilyRow data={data} />
        )}
      </CardContent>
    </Card>
  );
}

type TavilyRowProps = {
  data: NonNullable<ReturnType<typeof useTavilyStatus>["data"]>;
};

function TavilyRow({ data }: TavilyRowProps) {
  const calls = data.metrics.calls ?? 0;
  const errors = data.metrics.errors ?? 0;
  const latencyP50 = data.metrics.latency_ms_p50 ?? 0;
  const lastCall = formatRelativeTs(data.metrics.last_called_at);

  if (data.status === "not_configured") {
    return (
      <div className="flex items-center justify-between gap-3 text-sm">
        <div className="flex items-center gap-2">
          <AlertCircle className="size-3 text-muted-foreground" />
          <span className="font-mono text-xs">Tavily</span>
        </div>
        <span className="text-xs text-muted-foreground">not configured</span>
      </div>
    );
  }

  return (
    <div className="flex flex-col gap-1">
      <div className="flex items-center justify-between gap-3 text-sm">
        <div className="flex items-center gap-2">
          <Check className="size-3 text-emerald-500" aria-hidden />
          <span className="font-mono text-xs">Tavily</span>
          <span className="text-[11px] text-muted-foreground">
            via {data.source}
          </span>
        </div>
        <div className="flex items-center gap-3 font-mono text-[11px] text-muted-foreground">
          <span>{calls.toLocaleString()} calls</span>
          <span
            className={cn(
              errors > 0 ? "text-rose-500" : "text-muted-foreground",
            )}
          >
            {errors.toLocaleString()} errors
          </span>
          <span>{formatCost(calls)}</span>
        </div>
      </div>
      <div className="flex items-center justify-between gap-3 pl-5 font-mono text-[11px] text-muted-foreground">
        <span>last call {lastCall}</span>
        <span>
          p50 {latencyP50 ? `${latencyP50}ms` : "—"} · cap{" "}
          {data.flags.tick_call_cap}/tick
          {data.flags.boot_decomp ? " · boot-news ON" : ""}
          {data.flags.fire_query_augment ? " · fire-query-augment ON" : ""}
        </span>
      </div>
    </div>
  );
}
