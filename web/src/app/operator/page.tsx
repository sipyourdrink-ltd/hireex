"use client";

import React, { useCallback, useEffect, useState } from "react";
import { Activity, Mail, Terminal } from "lucide-react";

import { AppShell } from "@/components/app-shell";
import { BackgroundJobsSection } from "@/components/operator/background-jobs-section";
import { DiscoveryMonitorSection } from "@/components/operator/discovery-monitor-section";
import { ModelCheckSection } from "@/components/operator/model-check-section";
import { UsersAndPipelineSection } from "@/components/operator/users-and-pipeline-section";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import {
  fetchAdminOverview,
  fetchDiscoveryAttempts,
  fetchOperatorMailHealth,
  stopDiscoveryAttempt,
} from "@/lib/api-client";
import {
  SAMPLE_BACKGROUND_JOBS,
  SAMPLE_DISCOVERY_MONITOR,
  SAMPLE_OPERATOR_CONTEXT,
  SAMPLE_OPERATOR_INVITES,
  SAMPLE_OPERATOR_MODEL_STATUS,
  SAMPLE_OPERATOR_USERS,
  fetchBackgroundJobs,
  fetchDiscoveryMonitor,
  fetchOperatorContext,
  fetchOperatorModelStatus,
  fetchOperatorUsers,
  type BackgroundJobItem,
  type DiscoveryMonitorData,
  type OperatorContext,
  type OperatorInviteRow,
  type OperatorModelStatus,
  type OperatorUserRow,
} from "@/lib/operator-client";
import {
  SAMPLE_MAIL_HEALTH,
  SAMPLE_OPERATOR_OVERVIEW,
} from "@/lib/sample-data";
import type {
  AdminDiscoveryOverview,
  DiscoveryAttempt,
  OperatorMailHealth,
} from "@/lib/types";

export default function OperatorPage() {
  const [context, setContext] = useState<OperatorContext>(
    SAMPLE_OPERATOR_CONTEXT,
  );
  const [modelStatus, setModelStatus] = useState<OperatorModelStatus>(
    SAMPLE_OPERATOR_MODEL_STATUS,
  );
  const [jobs, setJobs] = useState<BackgroundJobItem[]>(SAMPLE_BACKGROUND_JOBS);
  const [users, setUsers] = useState<OperatorUserRow[]>(SAMPLE_OPERATOR_USERS);
  const [invites, setInvites] = useState<OperatorInviteRow[]>(
    SAMPLE_OPERATOR_INVITES,
  );
  const [monitor, setMonitor] = useState<DiscoveryMonitorData>(
    SAMPLE_DISCOVERY_MONITOR,
  );
  const [overview, setOverview] = useState<AdminDiscoveryOverview>(
    SAMPLE_OPERATOR_OVERVIEW,
  );
  const [mailHealth, setMailHealth] =
    useState<OperatorMailHealth>(SAMPLE_MAIL_HEALTH);
  const [attempts, setAttempts] = useState<DiscoveryAttempt[]>([]);
  const [isSample, setIsSample] = useState(true);
  const [message, setMessage] = useState<string | null>(null);

  const loadAll = useCallback(async () => {
    const ctx = await fetchOperatorContext();
    setContext(ctx);

    const [mc, jobRes] = await Promise.all([
      fetchOperatorModelStatus(),
      fetchBackgroundJobs(),
    ]);
    setModelStatus(mc);
    setJobs(jobRes.items);

    if (ctx.lite_mode) {
      setIsSample(Boolean(ctx.is_sample || mc.is_sample || jobRes.is_sample));
      return;
    }

    const [ov, mh, att, usrRes, mon] = await Promise.all([
      fetchAdminOverview(),
      fetchOperatorMailHealth(),
      fetchDiscoveryAttempts({ admin: true, limit: 20, offset: 0 }),
      fetchOperatorUsers(),
      fetchDiscoveryMonitor(),
    ]);
    setOverview(ov);
    setMailHealth(mh);
    setAttempts(att.items);
    setUsers(usrRes.users);
    setInvites(usrRes.invites);
    setMonitor(mon);
    setIsSample(
      Boolean(ctx.is_sample || ov.is_sample || usrRes.is_sample || mon.is_sample),
    );
  }, []);

  useEffect(() => {
    let active = true;
    void (async () => {
      const ctx = await fetchOperatorContext();
      if (!active) return;
      setContext(ctx);

      const [mc, jobRes] = await Promise.all([
        fetchOperatorModelStatus(),
        fetchBackgroundJobs(),
      ]);
      if (!active) return;
      setModelStatus(mc);
      setJobs(jobRes.items);

      if (ctx.lite_mode) {
        setIsSample(Boolean(ctx.is_sample || mc.is_sample || jobRes.is_sample));
        return;
      }

      const [ov, mh, att, usrRes, mon] = await Promise.all([
        fetchAdminOverview(),
        fetchOperatorMailHealth(),
        fetchDiscoveryAttempts({ admin: true, limit: 20, offset: 0 }),
        fetchOperatorUsers(),
        fetchDiscoveryMonitor(),
      ]);
      if (!active) return;
      setOverview(ov);
      setMailHealth(mh);
      setAttempts(att.items);
      setUsers(usrRes.users);
      setInvites(usrRes.invites);
      setMonitor(mon);
      setIsSample(
        Boolean(
          ctx.is_sample || ov.is_sample || usrRes.is_sample || mon.is_sample,
        ),
      );
    })();
    return () => {
      active = false;
    };
  }, []);

  const handleStopAttempt = async (attempt: DiscoveryAttempt) => {
    const res = await stopDiscoveryAttempt(attempt.id, true);
    if (res.ok) {
      setMessage(`Stop requested by administrator for attempt ${attempt.id}.`);
      await loadAll();
    } else {
      setAttempts((prev) =>
        prev.map((a) =>
          a.id === attempt.id
            ? {
                ...a,
                phase: "stopped_by_user",
                stop_actor_role: "admin",
                outcome_reason: "Stopped by administrator.",
              }
            : a,
        ),
      );
      setMessage("Recorded stop by administrator.");
    }
  };

  return (
    <AppShell
      title="Operator console"
      description={
        context.lite_mode
          ? "Check your operator model and manage scheduled background jobs in lite mode."
          : "Operate model checks, background jobs, user accounts, pipelines, and discovery queues."
      }
      isSample={isSample}
      primaryAction={
        <Button
          type="button"
          variant="outline"
          size="sm"
          onClick={() => void loadAll()}
        >
          Refresh status
        </Button>
      }
    >
      {message && (
        <p
          role="status"
          aria-live="polite"
          className="text-sm font-medium text-foreground"
        >
          {message}
        </p>
      )}

      {context.lite_mode && (
        <p className="rounded-md border border-border bg-muted px-3 py-2 text-sm text-muted-foreground">
          Running in lite mode: only the operator model check and background jobs
          apply here.
        </p>
      )}

      {/* Section 1: Operator model check (lite + multi-user) */}
      <ModelCheckSection
        status={modelStatus}
        onUpdated={setModelStatus}
        onMessage={setMessage}
      />

      {/* Section 2: Background jobs (lite + multi-user) */}
      <BackgroundJobsSection
        jobs={jobs}
        onRefresh={loadAll}
        onJobsChange={setJobs}
        onMessage={setMessage}
      />

      {/* Multi-user-only sections (3, 4, 5 + cross-user health) */}
      {!context.lite_mode && (
        <>
          <div className="grid gap-6 lg:grid-cols-2">
            {/* Background discovery health in one sentence + time + logs location */}
            <Card>
              <CardHeader>
                <CardTitle className="flex items-center gap-2 text-base">
                  <Activity className="h-4 w-4 text-primary" aria-hidden={true} />
                  Background discovery health
                </CardTitle>
              </CardHeader>
              <CardContent className="space-y-3 text-sm">
                <p className="font-medium text-foreground">
                  {overview.summary}
                  {overview.last_failure_at
                    ? ` Last failure at ${overview.last_failure_at}.`
                    : overview.last_completed_at
                      ? ` Last completed at ${overview.last_completed_at}.`
                      : ""}
                </p>
                <p className="flex items-center gap-2 text-xs text-muted-foreground">
                  <Terminal className="h-3.5 w-3.5 shrink-0" aria-hidden={true} />
                  <span>
                    Logs location:{" "}
                    <code className="rounded bg-muted px-1.5 py-0.5 text-foreground">
                      {overview.logs_hint}
                    </code>{" "}
                    · Active attempts: {overview.active_attempts}
                  </span>
                </p>
              </CardContent>
            </Card>

            {/* Outgoing mail health in one sentence + timestamp + logs location */}
            <Card>
              <CardHeader>
                <CardTitle className="flex items-center gap-2 text-base">
                  <Mail className="h-4 w-4 text-primary" aria-hidden={true} />
                  Outgoing mail health
                </CardTitle>
              </CardHeader>
              <CardContent className="space-y-3 text-sm">
                <p className="font-medium text-foreground">
                  {mailHealth.summary}
                  {mailHealth.last_attempt_at
                    ? ` Last attempt at ${mailHealth.last_attempt_at}.`
                    : ""}
                </p>
                <p className="flex items-center gap-2 text-xs text-muted-foreground">
                  <Terminal className="h-3.5 w-3.5 shrink-0" aria-hidden={true} />
                  <span>
                    Logs location:{" "}
                    <code className="rounded bg-muted px-1.5 py-0.5 text-foreground">
                      {mailHealth.logs_hint}
                    </code>
                  </span>
                </p>
              </CardContent>
            </Card>
          </div>

          {/* Sections 3 & 4: Users, invites, and per-user pipeline overview */}
          <UsersAndPipelineSection
            users={users}
            invites={invites}
            mailConfigured={context.mail_configured || mailHealth.configured}
            onRefresh={loadAll}
            onAddLocalInvite={(inv) => setInvites((prev) => [inv, ...prev])}
            onMessage={setMessage}
          />

          {/* Section 5: Discovery monitor (queue, pause/resume, source failures, attempts) */}
          <DiscoveryMonitorSection
            monitor={monitor}
            attempts={attempts}
            onMonitorUpdated={setMonitor}
            onRefresh={loadAll}
            onStopAttempt={handleStopAttempt}
            onMessage={setMessage}
          />
        </>
      )}
    </AppShell>
  );
}
