"use client";

import React from "react";
import { Pause, Play, Radio, Square, Trash2 } from "lucide-react";

import { StatusPill } from "@/components/operator/status-pill";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import {
  pauseDiscoveryRuns,
  removeQueuedDiscoveryRun,
  resumeDiscoveryRuns,
  type DiscoveryMonitorData,
} from "@/lib/operator-client";
import type { DiscoveryAttempt } from "@/lib/types";

interface DiscoveryMonitorSectionProps {
  monitor: DiscoveryMonitorData;
  attempts: DiscoveryAttempt[];
  onMonitorUpdated: (next: DiscoveryMonitorData) => void;
  onRefresh: () => Promise<void>;
  onStopAttempt: (attempt: DiscoveryAttempt) => Promise<void>;
  onMessage: (msg: string) => void;
}

export function DiscoveryMonitorSection({
  monitor,
  attempts,
  onMonitorUpdated,
  onRefresh,
  onStopAttempt,
  onMessage,
}: DiscoveryMonitorSectionProps) {
  const handleTogglePause = async () => {
    const res = monitor.paused
      ? await resumeDiscoveryRuns()
      : await pauseDiscoveryRuns();
    if (res.ok && res.monitor) {
      onMonitorUpdated(res.monitor);
      onMessage(
        res.monitor.paused
          ? "Paused starting new discovery runs; active runs continue unless stopped."
          : "Resumed starting waiting discovery runs in order.",
      );
    } else {
      onMessage(res.detail || "Could not update discovery pause state.");
    }
  };

  const handleRemoveQueued = async (attemptId: string) => {
    const res = await removeQueuedDiscoveryRun(attemptId);
    if (res.ok) {
      onMessage(`Removed waiting run ${attemptId} from the queue.`);
      await onRefresh();
    } else {
      onMessage(res.detail || "Could not remove waiting run.");
    }
  };

  return (
    <div className="space-y-6">
      {/* Section 5: Queue, service-wide pause/resume, and source-grouped failures */}
      <Card>
        <CardHeader className="flex flex-wrap flex-row items-center justify-between gap-3">
          <CardTitle className="flex items-center gap-2 text-base">
            <Radio className="h-4 w-4 text-primary" aria-hidden={true} />
            Discovery monitor
          </CardTitle>
          <div className="flex items-center gap-2">
            <StatusPill
              label={monitor.paused ? "Paused" : "Accepting runs"}
              tone="neutral"
            />
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={() => void handleTogglePause()}
            >
              {monitor.paused ? (
                <>
                  <Play className="mr-1.5 h-3.5 w-3.5" aria-hidden={true} />
                  Resume new runs
                </>
              ) : (
                <>
                  <Pause className="mr-1.5 h-3.5 w-3.5" aria-hidden={true} />
                  Pause new runs
                </>
              )}
            </Button>
          </div>
        </CardHeader>
        <CardContent className="space-y-5 text-sm">
          <p className="text-muted-foreground">{monitor.status_explanation}</p>

          {/* Waiting queue in order */}
          <div className="space-y-2">
            <h3 className="text-sm font-medium text-foreground">
              Waiting queue ({monitor.queue.length})
            </h3>
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>User</TableHead>
                  <TableHead>Why it waits</TableHead>
                  <TableHead>Queued since</TableHead>
                  <TableHead className="text-right">Action</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {monitor.queue.length === 0 ? (
                  <TableRow>
                    <TableCell
                      colSpan={4}
                      className="text-center text-sm text-muted-foreground"
                    >
                      No discovery runs are waiting in the queue.
                    </TableCell>
                  </TableRow>
                ) : (
                  monitor.queue.map((item) => (
                    <TableRow key={item.attempt_id}>
                      <TableCell className="font-medium">
                        {item.user_email}
                      </TableCell>
                      <TableCell className="text-xs text-muted-foreground">
                        {item.waiting_reason}
                      </TableCell>
                      <TableCell className="text-xs text-muted-foreground">
                        {item.queued_at ?? "—"}
                      </TableCell>
                      <TableCell className="text-right">
                        <Button
                          type="button"
                          variant="ghost"
                          size="sm"
                          onClick={() =>
                            void handleRemoveQueued(item.attempt_id)
                          }
                        >
                          <Trash2 className="mr-1 h-3.5 w-3.5" aria-hidden={true} />
                          Remove
                        </Button>
                      </TableCell>
                    </TableRow>
                  ))
                )}
              </TableBody>
            </Table>
          </div>

          {/* Recent failures grouped by source across users */}
          <div className="space-y-2">
            <h3 className="text-sm font-medium text-foreground">
              Recent source failures across users ({monitor.source_failures.length})
            </h3>
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Source</TableHead>
                  <TableHead>Affected users</TableHead>
                  <TableHead>Failures</TableHead>
                  <TableHead>Latest issue</TableHead>
                  <TableHead>Last seen</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {monitor.source_failures.length === 0 ? (
                  <TableRow>
                    <TableCell
                      colSpan={5}
                      className="text-center text-sm text-muted-foreground"
                    >
                      No source-wide failures recorded in the last 7 days.
                    </TableCell>
                  </TableRow>
                ) : (
                  monitor.source_failures.map((group) => (
                    <TableRow key={group.source_name}>
                      <TableCell className="font-medium">
                        {group.source_label}
                      </TableCell>
                      <TableCell>{group.affected_users_count}</TableCell>
                      <TableCell>{group.failure_count}</TableCell>
                      <TableCell className="text-xs">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <StatusPill
                            label={group.latest_error_category}
                            tone="warning"
                          />
                          <span className="text-muted-foreground">
                            {group.latest_message}
                          </span>
                        </div>
                      </TableCell>
                      <TableCell className="text-xs text-muted-foreground">
                        {group.last_failed_at ?? "—"}
                      </TableCell>
                    </TableRow>
                  ))
                )}
              </TableBody>
            </Table>
          </div>
        </CardContent>
      </Card>

      {/* Existing cross-user read-only attempts view + stop (agent-runs item 8) */}
      <Card>
        <CardHeader>
          <CardTitle className="text-base">
            Recent discovery attempts (all users)
          </CardTitle>
        </CardHeader>
        <CardContent>
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>User</TableHead>
                <TableHead>Phase</TableHead>
                <TableHead>Counts</TableHead>
                <TableHead className="text-right">Action</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {attempts.length === 0 ? (
                <TableRow>
                  <TableCell
                    colSpan={4}
                    className="text-center text-sm text-muted-foreground"
                  >
                    No discovery attempts recorded yet.
                  </TableCell>
                </TableRow>
              ) : (
                attempts.map((a) => (
                  <TableRow key={a.id}>
                    <TableCell className="font-medium">
                      {a.user_email ?? a.user_id}
                    </TableCell>
                    <TableCell>
                      <StatusPill
                        label={a.phase}
                        tone={a.phase === "failed" ? "warning" : "neutral"}
                      />
                    </TableCell>
                    <TableCell className="text-xs text-muted-foreground">
                      {a.sources_checked} sources · {a.postings_found} found ·{" "}
                      {a.postings_new} new
                    </TableCell>
                    <TableCell className="text-right">
                      {a.phase === "active" || a.phase === "queued" ? (
                        <Button
                          type="button"
                          variant="outline"
                          size="sm"
                          onClick={() => void onStopAttempt(a)}
                        >
                          <Square className="mr-1 h-3.5 w-3.5" aria-hidden={true} />
                          Stop
                        </Button>
                      ) : (
                        <span className="text-xs text-muted-foreground">—</span>
                      )}
                    </TableCell>
                  </TableRow>
                ))
              )}
            </TableBody>
          </Table>
        </CardContent>
      </Card>
    </div>
  );
}
