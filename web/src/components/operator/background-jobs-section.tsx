"use client";

import React, { useState } from "react";
import { ChevronDown, ChevronUp, Clock, Play } from "lucide-react";

import { StatusPill } from "@/components/operator/status-pill";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import {
  runBackgroundJobNow,
  toggleBackgroundJob,
  type BackgroundJobItem,
} from "@/lib/operator-client";

interface BackgroundJobsSectionProps {
  jobs: BackgroundJobItem[];
  onRefresh: () => Promise<void>;
  onJobsChange: (updater: (prev: BackgroundJobItem[]) => BackgroundJobItem[]) => void;
  onMessage: (msg: string) => void;
}

export function BackgroundJobsSection({
  jobs,
  onRefresh,
  onJobsChange,
  onMessage,
}: BackgroundJobsSectionProps) {
  const [expandedTaskId, setExpandedTaskId] = useState<string | null>(null);
  const [busyTaskId, setBusyTaskId] = useState<string | null>(null);

  const handleToggle = async (job: BackgroundJobItem, nextEnabled: boolean) => {
    setBusyTaskId(job.task_id);
    try {
      const res = await toggleBackgroundJob(job.task_id, nextEnabled);
      if (res.ok && res.job) {
        const updated = res.job;
        onJobsChange((prev) =>
          prev.map((item) => (item.task_id === job.task_id ? updated : item)),
        );
        onMessage(
          nextEnabled
            ? `Enabled scheduled job ${job.task_id}.`
            : `Disabled scheduled job ${job.task_id}; next run is not scheduled.`,
        );
      } else {
        onJobsChange((prev) =>
          prev.map((item) =>
            item.task_id === job.task_id
              ? {
                  ...item,
                  enabled: nextEnabled,
                  status: nextEnabled ? "idle" : "disabled",
                  next_run_label: nextEnabled ? item.next_run_label : "not scheduled",
                  status_explanation: nextEnabled
                    ? "This job is enabled and waiting for its next scheduled run."
                    : "This job is disabled and will not run on schedule.",
                }
              : item,
          ),
        );
        onMessage(res.detail || `Updated ${job.task_id}.`);
      }
    } finally {
      setBusyTaskId(null);
    }
  };

  const handleRunNow = async (job: BackgroundJobItem) => {
    setBusyTaskId(job.task_id);
    try {
      const res = await runBackgroundJobNow(job.task_id);
      if (res.ok && res.result) {
        onMessage(`${job.task_id}: ${res.result.message}`);
        await onRefresh();
      } else {
        onMessage(res.detail || `Could not start ${job.task_id}.`);
      }
    } finally {
      setBusyTaskId(null);
    }
  };

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2 text-base">
          <Clock className="h-4 w-4 text-primary" aria-hidden={true} />
          Background jobs
        </CardTitle>
      </CardHeader>
      <CardContent className="space-y-3 text-sm">
        <p className="text-muted-foreground">
          Scheduled maintenance and discovery jobs. Disabled jobs remain neutral
          and do not start on schedule. Jobs that would use a user&apos;s key
          cannot be triggered by an operator.
        </p>

        <div className="space-y-3">
          {jobs.map((job) => {
            const expanded = expandedTaskId === job.task_id;
            const tone =
              job.status === "needs_action"
                ? "warning"
                : job.status === "running"
                  ? "positive"
                  : "neutral";
            const statusLabel =
              job.status === "needs_action"
                ? "Needs action"
                : job.status === "disabled"
                  ? "Disabled"
                  : job.status === "running"
                    ? "Running"
                    : "Idle";

            return (
              <div
                key={job.task_id}
                data-job-id={job.task_id}
                className="rounded-md border border-border p-3"
              >
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div className="min-w-60 flex-1 space-y-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-medium text-foreground">
                        {job.task_id}
                      </span>
                      <StatusPill label={statusLabel} tone={tone} />
                      <span className="text-xs text-muted-foreground">
                        {job.scope}
                      </span>
                    </div>
                    <p className="text-xs text-muted-foreground">{job.purpose}</p>
                    <p className="text-xs text-foreground">
                      {job.status_explanation}
                    </p>
                    <div className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground">
                      <span>Last run: {job.last_run_at ?? "Never"}</span>
                      <span>Result: {job.last_result}</span>
                      <span>
                        Duration:{" "}
                        {job.last_duration_ms !== null
                          ? `${job.last_duration_ms} ms`
                          : "—"}
                      </span>
                      <span>Next run: {job.next_run_label}</span>
                    </div>
                  </div>

                  <div className="flex flex-wrap items-center gap-3">
                    <div className="flex items-center gap-2">
                      <Switch
                        id={`job-toggle-${job.task_id}`}
                        checked={job.enabled}
                        disabled={busyTaskId === job.task_id}
                        onCheckedChange={(val) =>
                          void handleToggle(job, Boolean(val))
                        }
                      />
                      <Label
                        htmlFor={`job-toggle-${job.task_id}`}
                        className="text-xs text-muted-foreground"
                      >
                        {job.enabled ? "Enabled" : "Disabled"}
                      </Label>
                    </div>

                    {job.run_now_allowed ? (
                      <Button
                        type="button"
                        variant="outline"
                        size="sm"
                        disabled={busyTaskId === job.task_id}
                        onClick={() => void handleRunNow(job)}
                      >
                        <Play className="mr-1 h-3.5 w-3.5" aria-hidden={true} />
                        Run now
                      </Button>
                    ) : (
                      <span className="max-w-56 text-xs text-muted-foreground">
                        {job.run_now_blocked_reason}
                      </span>
                    )}

                    <Button
                      type="button"
                      variant="ghost"
                      size="sm"
                      aria-expanded={expanded}
                      onClick={() =>
                        setExpandedTaskId(expanded ? null : job.task_id)
                      }
                    >
                      {expanded ? (
                        <>
                          <ChevronUp className="mr-1 h-3.5 w-3.5" aria-hidden={true} />
                          Hide log
                        </>
                      ) : (
                        <>
                          <ChevronDown className="mr-1 h-3.5 w-3.5" aria-hidden={true} />
                          Recent log ({job.recent_runs.length})
                        </>
                      )}
                    </Button>
                  </div>
                </div>

                {expanded && (
                  <div className="mt-3 border-t border-border pt-2.5">
                    {job.recent_runs.length === 0 ? (
                      <p className="text-xs text-muted-foreground">
                        No runs recorded for this job yet.
                      </p>
                    ) : (
                      <ul className="space-y-1.5 text-xs">
                        {job.recent_runs.map((run, idx) => (
                          <li
                            key={`${job.task_id}-run-${idx}`}
                            className="flex flex-wrap items-center gap-2 text-muted-foreground"
                          >
                            <span>{run.started_at ?? "—"}</span>
                            <StatusPill
                              label={run.ok ? "ok" : "failed"}
                              tone={run.ok ? "neutral" : "warning"}
                            />
                            <span className="text-foreground">{run.message}</span>
                          </li>
                        ))}
                      </ul>
                    )}
                  </div>
                )}
              </div>
            );
          })}
        </div>
      </CardContent>
    </Card>
  );
}
