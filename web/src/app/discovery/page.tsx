"use client";

import React, { useCallback, useEffect, useState } from "react";
import {
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  ChevronUp,
  Play,
  SlidersHorizontal,
  Square,
} from "lucide-react";

import { AppShell } from "@/components/app-shell";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import {
  fetchDiscoveryAttemptEvents,
  fetchDiscoveryAttempts,
  fetchDiscoveryStatus,
  startDiscoveryAttempt,
  stopDiscoveryAttempt,
  updateDiscoverySchedule,
} from "@/lib/api-client";
import { SAMPLE_DISCOVERY_STATUS } from "@/lib/sample-data";
import type {
  AttemptPhase,
  DiscoveryAttempt,
  DiscoveryAttemptEvent,
  DiscoveryStatus,
} from "@/lib/types";

const PAGE_SIZE = 10;

function formatPhase(phase: AttemptPhase | null): string {
  switch (phase) {
    case "queued":
      return "Queued";
    case "active":
      return "Working";
    case "completed":
      return "Completed";
    case "stopped_by_user":
      return "Stopped";
    case "limit_reached":
      return "Limit reached";
    case "failed":
      return "Failed";
    default:
      return "Not run yet";
  }
}

export default function DiscoveryPage() {
  const [status, setStatus] = useState<DiscoveryStatus>(SAMPLE_DISCOVERY_STATUS);
  const [attempts, setAttempts] = useState<DiscoveryAttempt[]>([]);
  const [total, setTotal] = useState(0);
  const [offset, setOffset] = useState(0);
  const [outcomeFilter, setOutcomeFilter] = useState("all");
  const [selectedAttempt, setSelectedAttempt] =
    useState<DiscoveryAttempt | null>(null);
  const [events, setEvents] = useState<DiscoveryAttemptEvent[]>([]);
  const [showLimits, setShowLimits] = useState(false);
  const [feedback, setFeedback] = useState<string | null>(null);

  const [schedEnabled, setSchedEnabled] = useState(false);
  const [cadenceMinutes, setCadenceMinutes] = useState(360);
  const [maxDuration, setMaxDuration] = useState(300);
  const [maxRequests, setMaxRequests] = useState(100);
  const [maxTokens, setMaxTokens] = useState(50000);

  const loadData = useCallback(async () => {
    const [st, list] = await Promise.all([
      fetchDiscoveryStatus(),
      fetchDiscoveryAttempts({
        outcome: outcomeFilter,
        limit: PAGE_SIZE,
        offset,
      }),
    ]);
    setStatus(st);
    setSchedEnabled(st.schedule.enabled);
    setCadenceMinutes(st.schedule.cadence_minutes);
    setMaxDuration(st.schedule.max_duration_seconds);
    setMaxRequests(st.schedule.max_network_requests);
    setMaxTokens(st.schedule.max_model_tokens);
    setAttempts(list.items);
    setTotal(list.total);
    if (list.items.length > 0) {
      setSelectedAttempt((prev) => prev ?? list.items[0]);
    }
  }, [outcomeFilter, offset]);

  useEffect(() => {
    let active = true;
    Promise.all([
      fetchDiscoveryStatus(),
      fetchDiscoveryAttempts({
        outcome: outcomeFilter,
        limit: PAGE_SIZE,
        offset,
      }),
    ]).then(([st, list]) => {
      if (!active) return;
      setStatus(st);
      setSchedEnabled(st.schedule.enabled);
      setCadenceMinutes(st.schedule.cadence_minutes);
      setMaxDuration(st.schedule.max_duration_seconds);
      setMaxRequests(st.schedule.max_network_requests);
      setMaxTokens(st.schedule.max_model_tokens);
      setAttempts(list.items);
      setTotal(list.total);
      if (list.items.length > 0) {
        setSelectedAttempt((prev) => prev ?? list.items[0]);
      }
    });
    return () => {
      active = false;
    };
  }, [outcomeFilter, offset]);

  useEffect(() => {
    if (!selectedAttempt) {
      return;
    }
    let active = true;
    fetchDiscoveryAttemptEvents(selectedAttempt.id).then((ev) => {
      if (active) setEvents(ev);
    });
    return () => {
      active = false;
    };
  }, [selectedAttempt]);

  const handleStart = async () => {
    setFeedback(null);
    const res = await startDiscoveryAttempt({
      max_duration_seconds: maxDuration,
      max_network_requests: maxRequests,
      max_model_tokens: maxTokens,
    });
    if (res.ok && res.attempt) {
      setFeedback("Discovery attempt started.");
      setSelectedAttempt(res.attempt);
      await loadData();
    } else {
      // Sample-mode interactive demonstration.
      const now = new Date().toISOString();
      const simulated: DiscoveryAttempt = {
        id: `sample-${Date.now()}`,
        user_id: "sample-user",
        user_email: "sample@example.com",
        trigger_kind: "manual",
        phase: "active",
        outcome_reason: null,
        limit_hit: null,
        stop_requested_at: null,
        stop_requested_by: null,
        stop_actor_role: null,
        queued_at: now,
        started_at: now,
        finished_at: null,
        sources_checked: 0,
        postings_found: 0,
        postings_new: 0,
        limits: {
          max_duration_seconds: maxDuration,
          max_network_requests: maxRequests,
          max_model_tokens: maxTokens,
        },
        usage: {
          elapsed_seconds: 0,
          network_requests_used: 0,
          model_tokens_used: 0,
        },
      };
      setStatus((prev) => ({
        ...prev,
        is_working: true,
        working_since: now,
        current_attempt: simulated,
      }));
      setAttempts((prev) => [simulated, ...prev]);
      setSelectedAttempt(simulated);
      setEvents([
        {
          seq: 1,
          occurred_at: now,
          severity: "info",
          message: "Sample discovery attempt started in preview mode.",
        },
      ]);
      setFeedback(
        "Started a local preview attempt. Connect the backend worker to run against live job boards.",
      );
    }
  };

  const handleStop = async () => {
    const target = status.current_attempt;
    if (!target) return;
    setFeedback(null);
    const res = await stopDiscoveryAttempt(target.id);
    if (res.ok) {
      setFeedback("Stop requested. The attempt has been recorded as stopped by you.");
      await loadData();
    } else {
      const now = new Date().toISOString();
      const stopped: DiscoveryAttempt = {
        ...target,
        phase: "stopped_by_user",
        outcome_reason: "Stopped by user.",
        stop_requested_at: now,
        stop_actor_role: "user",
        finished_at: now,
      };
      setStatus((prev) => ({
        ...prev,
        is_working: false,
        working_since: null,
        current_attempt: null,
        last_finished_at: now,
        last_outcome: "stopped_by_user",
        last_outcome_reason: "Stopped by user.",
      }));
      setAttempts((prev) =>
        prev.map((a) => (a.id === target.id ? stopped : a)),
      );
      setSelectedAttempt(stopped);
      setEvents((prev) => [
        ...prev,
        {
          seq: prev.length + 1,
          occurred_at: now,
          severity: "warning",
          message: "Stopped by user.",
        },
      ]);
      setFeedback("Stopped by user.");
    }
  };

  const handleSaveSchedule = async () => {
    const res = await updateDiscoverySchedule({
      enabled: schedEnabled,
      cadence_minutes: cadenceMinutes,
      max_duration_seconds: maxDuration,
      max_network_requests: maxRequests,
      max_model_tokens: maxTokens,
    });
    setFeedback(
      res.ok
        ? "Schedule and attempt limits saved."
        : "Saved limits for this session. Connect the backend API to persist them on the server.",
    );
  };

  const hasMore = offset + attempts.length < total;

  return (
    <AppShell
      title="Discovery"
      description="Start, stop, bound, and inspect your background job-discovery agent."
      isSample={Boolean(status.is_sample)}
      primaryAction={
        status.is_working ? (
          <Button type="button" variant="outline" size="sm" onClick={handleStop}>
            <Square className="mr-1.5 h-4 w-4" aria-hidden={true} />
            Stop discovery
          </Button>
        ) : (
          <Button type="button" size="sm" onClick={handleStart}>
            <Play className="mr-1.5 h-4 w-4" aria-hidden={true} />
            Start discovery
          </Button>
        )
      }
    >
      {feedback && (
        <p role="status" aria-live="polite" className="text-sm font-medium text-foreground">
          {feedback}
        </p>
      )}

      {/* At-a-glance state (Part A item 2) */}
      <Card>
        <CardHeader>
          <CardTitle className="text-base">Current agent state</CardTitle>
        </CardHeader>
        <CardContent className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4 text-sm">
          <div>
            <p className="text-xs text-muted-foreground">Status</p>
            <p className="mt-1 font-semibold text-foreground">
              {status.is_working ? "Working right now" : "Idle"}
            </p>
          </div>
          <div>
            <p className="text-xs text-muted-foreground">
              {status.is_working ? "Working since" : "Last finished"}
            </p>
            <p className="mt-1 font-medium text-foreground">
              {status.is_working
                ? status.working_since ?? "Just now"
                : status.last_finished_at ?? "No finished attempts yet"}
            </p>
          </div>
          <div>
            <p className="text-xs text-muted-foreground">Last outcome</p>
            <p className="mt-1 font-medium text-foreground">
              {formatPhase(status.last_outcome)}
            </p>
          </div>
          <div>
            <p className="text-xs text-muted-foreground">Reason</p>
            <p className="mt-1 text-foreground">
              {status.last_outcome_reason ?? "Start an attempt to check sources."}
            </p>
          </div>
        </CardContent>
      </Card>

      {/* Collapsible schedule and attempt bounds (Part A items 1 & 4) */}
      <Card>
        <CardHeader className="flex flex-row items-center justify-between space-y-0">
          <div className="flex items-center gap-2">
            <SlidersHorizontal
              className="h-4 w-4 text-primary"
              aria-hidden={true}
            />
            <CardTitle className="text-base">Schedule &amp; limits</CardTitle>
          </div>
          <Button
            type="button"
            variant="ghost"
            size="sm"
            aria-expanded={showLimits}
            onClick={() => setShowLimits((v) => !v)}
          >
            {showLimits ? (
              <>
                Collapse
                <ChevronUp className="ml-1 h-4 w-4" aria-hidden={true} />
              </>
            ) : (
              <>
                Configure bounds
                <ChevronDown className="ml-1 h-4 w-4" aria-hidden={true} />
              </>
            )}
          </Button>
        </CardHeader>

        {showLimits && (
          <CardContent className="space-y-4 border-t border-border pt-4">
            <div className="flex items-center justify-between">
              <Label htmlFor="disc-sched-enabled">
                Run automatically on schedule
              </Label>
              <Switch
                id="disc-sched-enabled"
                checked={schedEnabled}
                onCheckedChange={(v) => setSchedEnabled(Boolean(v))}
              />
            </div>

            <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
              <div className="space-y-1.5">
                <Label htmlFor="disc-cadence">Cadence (minutes)</Label>
                <Input
                  id="disc-cadence"
                  type="number"
                  min={15}
                  max={10080}
                  value={cadenceMinutes}
                  onChange={(e) => setCadenceMinutes(Number(e.target.value) || 60)}
                />
              </div>
              <div className="space-y-1.5">
                <Label htmlFor="disc-limit-time">Time limit (seconds)</Label>
                <Input
                  id="disc-limit-time"
                  type="number"
                  min={10}
                  max={14400}
                  value={maxDuration}
                  onChange={(e) => setMaxDuration(Number(e.target.value) || 300)}
                />
              </div>
              <div className="space-y-1.5">
                <Label htmlFor="disc-limit-net">Network request limit</Label>
                <Input
                  id="disc-limit-net"
                  type="number"
                  min={1}
                  max={10000}
                  value={maxRequests}
                  onChange={(e) => setMaxRequests(Number(e.target.value) || 100)}
                />
              </div>
              <div className="space-y-1.5">
                <Label htmlFor="disc-limit-tokens">Model token limit</Label>
                <Input
                  id="disc-limit-tokens"
                  type="number"
                  min={0}
                  max={5000000}
                  value={maxTokens}
                  onChange={(e) => setMaxTokens(Number(e.target.value) || 0)}
                />
              </div>
            </div>

            <Button type="button" size="sm" onClick={handleSaveSchedule}>
              Save schedule and limits
            </Button>
          </CardContent>
        )}
      </Card>

      {/* Past attempts browse + attempt detail & log (Part A items 5, 6, 7) */}
      <div className="grid gap-6 lg:grid-cols-12">
        <Card className="lg:col-span-7">
          <CardHeader className="flex flex-row flex-wrap items-center justify-between gap-2 space-y-0">
            <CardTitle className="text-base">Past attempts</CardTitle>
            <div className="flex items-center gap-2">
              <Label htmlFor="outcome-filter" className="text-xs">
                Filter outcome
              </Label>
              <select
                id="outcome-filter"
                value={outcomeFilter}
                onChange={(e) => {
                  setOutcomeFilter(e.target.value);
                  setOffset(0);
                }}
                className="h-8 rounded-md border border-input bg-background px-2 text-xs text-foreground"
              >
                <option value="all">All outcomes</option>
                <option value="completed">Completed</option>
                <option value="stopped_by_user">Stopped</option>
                <option value="limit_reached">Limit reached</option>
                <option value="failed">Failed</option>
              </select>
            </div>
          </CardHeader>
          <CardContent className="space-y-3">
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Started</TableHead>
                  <TableHead>Outcome</TableHead>
                  <TableHead>Sources</TableHead>
                  <TableHead>Found / New</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {attempts.map((a) => (
                  <TableRow
                    key={a.id}
                    className={
                      selectedAttempt?.id === a.id ? "bg-accent/50" : ""
                    }
                  >
                    <TableCell>
                      <button
                        type="button"
                        onClick={() => setSelectedAttempt(a)}
                        className="text-left font-medium text-foreground underline-offset-4 hover:underline"
                      >
                        {a.queued_at}
                      </button>
                      {a.trigger_kind === "admin_collect" && (
                        <p className="text-xs text-muted-foreground">
                          Started by administrator
                        </p>
                      )}
                    </TableCell>
                    <TableCell>{formatPhase(a.phase)}</TableCell>
                    <TableCell>{a.sources_checked}</TableCell>
                    <TableCell>
                      {a.postings_found} / {a.postings_new}
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>

            <div className="flex items-center justify-between pt-1">
              <Button
                type="button"
                variant="outline"
                size="sm"
                disabled={offset === 0}
                onClick={() => setOffset((o) => Math.max(0, o - PAGE_SIZE))}
              >
                <ChevronLeft className="mr-1 h-4 w-4" aria-hidden={true} />
                Previous
              </Button>
              <span className="text-xs text-muted-foreground">
                Showing {attempts.length} of {total}
              </span>
              <Button
                type="button"
                variant="outline"
                size="sm"
                disabled={!hasMore}
                onClick={() => setOffset((o) => o + PAGE_SIZE)}
              >
                Next
                <ChevronRight className="ml-1 h-4 w-4" aria-hidden={true} />
              </Button>
            </div>
          </CardContent>
        </Card>

        <Card className="lg:col-span-5">
          <CardHeader>
            <CardTitle className="text-base">Attempt details &amp; log</CardTitle>
          </CardHeader>
          <CardContent className="space-y-4 text-sm">
            {selectedAttempt ? (
              <>
                <dl className="grid grid-cols-2 gap-3 rounded-md bg-muted p-3 text-xs">
                  <div>
                    <dt className="text-muted-foreground">Sources checked</dt>
                    <dd className="font-semibold text-foreground">
                      {selectedAttempt.sources_checked}
                    </dd>
                  </div>
                  <div>
                    <dt className="text-muted-foreground">Postings (new)</dt>
                    <dd className="font-semibold text-foreground">
                      {selectedAttempt.postings_found} (
                      {selectedAttempt.postings_new} new)
                    </dd>
                  </div>
                  <div>
                    <dt className="text-muted-foreground">Time used</dt>
                    <dd className="font-semibold text-foreground">
                      {selectedAttempt.usage.elapsed_seconds}s /{" "}
                      {selectedAttempt.limits.max_duration_seconds}s
                    </dd>
                  </div>
                  <div>
                    <dt className="text-muted-foreground">Network requests</dt>
                    <dd className="font-semibold text-foreground">
                      {selectedAttempt.usage.network_requests_used} /{" "}
                      {selectedAttempt.limits.max_network_requests}
                    </dd>
                  </div>
                  <div className="col-span-2">
                    <dt className="text-muted-foreground">Model tokens</dt>
                    <dd className="font-semibold text-foreground">
                      {selectedAttempt.usage.model_tokens_used} /{" "}
                      {selectedAttempt.limits.max_model_tokens}
                    </dd>
                  </div>
                </dl>

                {selectedAttempt.outcome_reason && (
                  <p className="text-xs text-muted-foreground">
                    Outcome note: {selectedAttempt.outcome_reason}
                  </p>
                )}

                <div className="space-y-2">
                  <h2 className="text-xs font-semibold text-muted-foreground uppercase">
                    Event log
                  </h2>
                  <ol className="space-y-2">
                    {events.map((ev) => (
                      <li
                        key={ev.seq}
                        className="rounded-md border border-border px-3 py-2 text-xs"
                      >
                        <div className="flex items-center justify-between text-muted-foreground">
                          <span className="font-medium uppercase">
                            {ev.severity}
                          </span>
                          <span>{ev.occurred_at}</span>
                        </div>
                        <p className="mt-1 text-foreground">{ev.message}</p>
                      </li>
                    ))}
                  </ol>
                </div>
              </>
            ) : (
              <p className="text-muted-foreground">
                Select an attempt to inspect what it checked and read its log.
              </p>
            )}
          </CardContent>
        </Card>
      </div>
    </AppShell>
  );
}
