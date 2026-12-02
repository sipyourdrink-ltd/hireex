/* Hero card for the Agent Overview page.
 *
 * Renders the running/paused state as a colored badge alongside `mode`,
 * `run_id`, started-at, last-tick-at, queue length, and the
 * tracked/dormant counts. Compact, dense layout — the rest of the
 * Overview is occupied by budget bars from `BudgetBar`. */
"use client";

import { Activity, Clock, Hash, Layers, Pause, Play } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { MODE_LABELS } from "@/lib/agent-ui-strings";
import type { AgentStatus } from "@/lib/agent/types";
import { cn } from "@/lib/utils";

function formatTs(iso: string | null | undefined): string {
  if (!iso) return "—";
  try {
    return new Date(iso).toLocaleString();
  } catch {
    return iso;
  }
}

function shortId(id: string | null | undefined): string {
  if (!id) return "—";
  return id.slice(0, 8);
}

export interface StatusCardProps {
  status: AgentStatus;
  className?: string;
}

export function StatusCard({ status, className }: StatusCardProps) {
  const stateLabel = status.running
    ? status.paused
      ? "Paused"
      : "Running"
    : "Idle";
  const stateVariant: "default" | "secondary" | "outline" = status.running
    ? status.paused
      ? "secondary"
      : "default"
    : "outline";
  const stateIcon = status.running ? (
    status.paused ? (
      <Pause className="size-3 fill-current" />
    ) : (
      <Play className="size-3 fill-current" />
    )
  ) : (
    <Activity className="size-3" />
  );

  return (
    <Card className={cn("gap-3 py-4", className)}>
      <CardHeader className="px-5">
        <CardTitle className="flex flex-wrap items-center gap-2">
          <span>Agent</span>
          <Badge variant={stateVariant} className="gap-1">
            {stateIcon}
            {stateLabel}
          </Badge>
          {status.mode && (
            <Badge variant="outline" className="text-[10px]">
              {MODE_LABELS[status.mode]}
            </Badge>
          )}
        </CardTitle>
      </CardHeader>
      <CardContent className="px-5">
        <dl className="grid grid-cols-1 gap-x-6 gap-y-2 text-xs sm:grid-cols-2 lg:grid-cols-4">
          <Field
            label="Run id"
            value={shortId(status.run_id)}
            icon={<Hash className="size-3" />}
            mono
          />
          <Field
            label="Started"
            value={formatTs(status.started_at)}
            icon={<Clock className="size-3" />}
          />
          <Field
            label="Last tick"
            value={formatTs(status.last_tick_ts)}
            icon={<Clock className="size-3" />}
          />
          <Field
            label="Queue"
            value={String(status.priority_queue_length)}
            icon={<Layers className="size-3" />}
          />
          <Field
            label="Tracked companies"
            value={String(status.companies_tracked)}
          />
          <Field
            label="Dormant companies"
            value={String(status.companies_dormant)}
          />
          {status.last_tick_report && (
            <>
              <Field
                label="Last tick reason"
                value={status.last_tick_report.stopped_reason}
                mono
              />
              <Field
                label="Tasks completed"
                value={String(status.last_tick_report.tasks_completed)}
              />
            </>
          )}
        </dl>
      </CardContent>
    </Card>
  );
}

function Field({
  label,
  value,
  icon,
  mono,
}: {
  label: string;
  value: string;
  icon?: React.ReactNode;
  mono?: boolean;
}) {
  return (
    <div className="flex flex-col gap-0.5">
      <dt className="flex items-center gap-1 text-[10px] uppercase tracking-wide text-muted-foreground">
        {icon}
        {label}
      </dt>
      <dd
        className={cn(
          "text-foreground",
          mono ? "font-mono text-[11px]" : "text-xs",
        )}
      >
        {value}
      </dd>
    </div>
  );
}
